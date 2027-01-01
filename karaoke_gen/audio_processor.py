import os
import sys
import json
import logging
import glob
import shutil
import subprocess
import tempfile
import time
import fcntl
import errno
import psutil
from datetime import datetime
from .utils import split_command

# audio_separator (and its torch/onnxruntime/librosa graph, ~3s) and pydub are
# imported lazily so that merely importing this module stays cheap — the backend
# imports it at startup via backend.workers.audio_worker (cold-start work,
# 2026-09-22). Module attributes `AudioSeparatorAPIClient`, `Separator`,
# `REMOTE_API_AVAILABLE` and `SEPARATOR_AVAILABLE` keep working (tests patch
# them) via PEP 562 __getattr__; intra-module code MUST use the _separator_cls /
# _remote_client_cls / _*_available helpers because LOAD_GLOBAL inside this
# module bypasses module __getattr__.

_UNSET = object()

# audio-separator >= 0.47 defaults RoFormer `overlap` to each model YAML's num_overlap,
# counted in windows. The karaoke models set 4-8, which is 4-6x the forward passes we ran
# on 0.44 (gabox_v2 ~26s -> 149s per track on an L4). Two windows keeps chunk seams smooth
# at ~1.5x the 0.44 cost; the instrumental models' YAMLs already use 2.
# Before 0.47 `overlap` meant a step in seconds (2 = 4x slower), so only pass it on >= 0.47.
SEPARATOR_MDXC_PARAMS = {
    "segment_size": 256,
    "override_model_segment_size": False,
    "batch_size": None,
    "overlap": 2,
    "pitch_shift": 0,
}
WINDOW_OVERLAP_MIN_VERSION = (0, 47)

# Model for the second pass over the backing vocals. One of the three models in the
# "karaoke" ensemble preset, so it is already baked into the GPU image.
SECOND_PASS_MODEL = "mel_band_roformer_karaoke_becruily.ckpt"


def _separator_kwargs():
    """Extra Separator kwargs for the installed audio-separator version."""
    try:
        from importlib.metadata import version

        installed = tuple(int(part) for part in version("audio-separator").split(".")[:2])
    except Exception:
        return {}
    if installed < WINDOW_OVERLAP_MIN_VERSION:
        return {}
    return {"mdxc_params": dict(SEPARATOR_MDXC_PARAMS)}


def _import_remote_client_cls():
    try:
        from audio_separator.remote import AudioSeparatorAPIClient as cls
        return cls
    except ImportError:
        return None


def _import_separator_cls():
    try:
        from audio_separator.separator import Separator as cls
        return cls
    except ImportError:
        return None


def _remote_client_cls():
    cls = globals().get("AudioSeparatorAPIClient", _UNSET)
    if cls is _UNSET:
        cls = _import_remote_client_cls()
        globals()["AudioSeparatorAPIClient"] = cls
    return cls


def _separator_cls():
    cls = globals().get("Separator", _UNSET)
    if cls is _UNSET:
        cls = _import_separator_cls()
        globals()["Separator"] = cls
    return cls


def _remote_api_available():
    available = globals().get("REMOTE_API_AVAILABLE", _UNSET)
    if available is _UNSET:
        available = _remote_client_cls() is not None
        globals()["REMOTE_API_AVAILABLE"] = available
    return available


def _separator_available():
    available = globals().get("SEPARATOR_AVAILABLE", _UNSET)
    if available is _UNSET:
        available = _separator_cls() is not None
        globals()["SEPARATOR_AVAILABLE"] = available
    return available


def __getattr__(name):
    if name == "AudioSeparatorAPIClient":
        return _remote_client_cls()
    if name == "Separator":
        return _separator_cls()
    if name == "REMOTE_API_AVAILABLE":
        return _remote_api_available()
    if name == "SEPARATOR_AVAILABLE":
        return _separator_available()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Placeholder class or functions for audio processing
class AudioProcessor:
    def __init__(
        self,
        logger,
        log_level,
        log_formatter,
        model_file_dir,
        lossless_output_format,
        clean_instrumental_model,
        backing_vocals_models,
        other_stems_models,
        ffmpeg_base_command,
    ):
        self.logger = logger
        self.log_level = log_level
        self.log_formatter = log_formatter
        self.model_file_dir = model_file_dir
        self.lossless_output_format = lossless_output_format
        self.clean_instrumental_model = clean_instrumental_model
        self.backing_vocals_models = backing_vocals_models
        self.other_stems_models = other_stems_models
        self.ffmpeg_base_command = ffmpeg_base_command  # Needed for combined instrumentals

    def _file_exists(self, file_path):
        """Check if a file exists and log the result."""
        exists = os.path.isfile(file_path)
        if exists:
            self.logger.info(f"File already exists, skipping creation: {file_path}")
        return exists

    def pad_audio_file(self, input_audio, output_audio, padding_seconds):
        """
        Add silence to the start of an audio file using ffmpeg.
        
        This ensures the instrumental tracks are synchronized with vocals when
        countdown padding has been applied by the LyricsTranscriber.
        
        Args:
            input_audio: Path to input audio file
            output_audio: Path for output padded audio file
            padding_seconds: Amount of silence to add in seconds (e.g., 3.0)
        
        Raises:
            Exception: If ffmpeg command fails
        """
        self.logger.info(f"Padding audio file with {padding_seconds}s of silence: {input_audio}")
        
        # Use ffmpeg to prepend silence to the audio file
        # This matches the approach used in LyricsTranscriber for vocal padding
        cmd = [
            "ffmpeg",
            "-y",  # Overwrite output file
            "-hide_banner",
            "-loglevel", "error",
            "-f", "lavfi",
            "-t", str(padding_seconds),
            "-i", f"anullsrc=channel_layout=stereo:sample_rate=44100",
            "-i", input_audio,
            "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[out]",
            "-map", "[out]",
            "-c:a", self.lossless_output_format.lower(),
            output_audio,
        ]
        
        try:
            import subprocess
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=300,  # 5 minute timeout
                check=True
            )
            self.logger.info(f"Successfully padded audio file: {output_audio}")
            
        except subprocess.CalledProcessError as e:
            error_msg = f"Failed to pad audio file {input_audio}: {e.stderr}"
            self.logger.error(error_msg)
            raise Exception(error_msg)
        except subprocess.TimeoutExpired:
            error_msg = f"Timeout while padding audio file {input_audio}"
            self.logger.error(error_msg)
            raise Exception(error_msg)

    def separate_audio(self, audio_file, model_name, artist_title, track_output_dir, instrumental_path, vocals_path):
        if audio_file is None or not os.path.isfile(audio_file):
            raise Exception("Error: Invalid audio source provided.")

        self.logger.debug(f"audio_file is valid file: {audio_file}")

        self.logger.info(
            f"instantiating Separator with model_file_dir: {self.model_file_dir}, model_filename: {model_name} output_format: {self.lossless_output_format}"
        )

        separator = _separator_cls()(
            log_level=self.log_level,
            log_formatter=self.log_formatter,
            model_file_dir=self.model_file_dir,
            output_format=self.lossless_output_format,
            **_separator_kwargs(),
        )

        separator.load_model(model_filename=model_name)
        output_files = separator.separate(audio_file)

        self.logger.debug(f"Separator output files: {output_files}")

        model_name_no_extension = os.path.splitext(model_name)[0]

        for file in output_files:
            if "(Vocals)" in file:
                self.logger.info(f"Moving Vocals file {file} to {vocals_path}")
                shutil.move(file, vocals_path)
            elif "(Instrumental)" in file:
                self.logger.info(f"Moving Instrumental file {file} to {instrumental_path}")
                shutil.move(file, instrumental_path)
            elif model_name in file:
                # Example filename 1: "Freddie Jackson - All I'll Ever Ask (feat. Najee) (Local)_(Piano)_htdemucs_6s.flac"
                # Example filename 2: "Freddie Jackson - All I'll Ever Ask (feat. Najee) (Local)_(Guitar)_htdemucs_6s.flac"
                # The stem name in these examples would be "Piano" or "Guitar"
                # Extract stem_name from the filename
                stem_name = file.split(f"_{model_name}")[0].split("_")[-1]
                stem_name = stem_name.strip("()")  # Remove parentheses if present

                other_stem_path = os.path.join(track_output_dir, f"{artist_title} ({stem_name} {model_name}).{self.lossless_output_format}")
                self.logger.info(f"Moving other stem file {file} to {other_stem_path}")
                shutil.move(file, other_stem_path)

            elif model_name_no_extension in file:
                # Example filename 1: "Freddie Jackson - All I'll Ever Ask (feat. Najee) (Local)_(Piano)_htdemucs_6s.flac"
                # Example filename 2: "Freddie Jackson - All I'll Ever Ask (feat. Najee) (Local)_(Guitar)_htdemucs_6s.flac"
                # The stem name in these examples would be "Piano" or "Guitar"
                # Extract stem_name from the filename
                stem_name = file.split(f"_{model_name_no_extension}")[0].split("_")[-1]
                stem_name = stem_name.strip("()")  # Remove parentheses if present

                other_stem_path = os.path.join(track_output_dir, f"{artist_title} ({stem_name} {model_name}).{self.lossless_output_format}")
                self.logger.info(f"Moving other stem file {file} to {other_stem_path}")
                shutil.move(file, other_stem_path)

        self.logger.info(f"Separation complete! Output file(s): {vocals_path} {instrumental_path}")

    def process_audio_separation(self, audio_file, artist_title, track_output_dir):
        # Check if we should use remote API
        remote_api_url = os.environ.get("AUDIO_SEPARATOR_API_URL")
        if remote_api_url:
            if not _remote_api_available():
                self.logger.warning("AUDIO_SEPARATOR_API_URL is set but remote API client is not available. "
                                  "Please ensure audio-separator is updated to a version that includes remote API support. "
                                  "Falling back to local processing.")
            else:
                self.logger.info(f"Using remote audio separator API at: {remote_api_url}")
                try:
                    return self._process_audio_separation_remote(audio_file, artist_title, track_output_dir, remote_api_url)
                except Exception as e:
                    error_str = str(e)
                    self.logger.error(f"Remote API processing failed: {error_str}")
                    self.logger.error(
                        "Note: Nomad Karaoke's hosted audio-separator API (Cloud Run, us-east4) "
                        "was shut down on 2026-10-01 to cut costs. Unset AUDIO_SEPARATOR_API_URL "
                        "to separate locally on this machine, or point it at your own deployment."
                    )
                    # Never fall back for API processing errors (download failures,
                    # missing files, etc.) — retrying locally won't help.
                    # Only fall back for transient network errors AND only when
                    # local processing is possible (model_file_dir is configured).
                    is_api_error = (
                        "no files were downloaded" in error_str
                        or "failed to produce essential" in error_str
                        or "missing" in error_str.lower()
                    )
                    if is_api_error or not self.model_file_dir:
                        if not self.model_file_dir:
                            self.logger.error("No local model directory configured — cannot fall back to local processing.")
                        raise
                    self.logger.info("Falling back to local audio separation")
        else:
            self.logger.info("AUDIO_SEPARATOR_API_URL not set, using local audio separation. "
                           "Set this environment variable to use remote GPU processing.")
        
        if not _separator_available():
            raise ImportError(
                "audio-separator package not installed. Install with: pip install audio-separator[gpu]"
            )

        self.logger.info(f"Starting local audio separation process for {artist_title}")

        # Define lock file path in system temp directory
        lock_file_path = os.path.join(tempfile.gettempdir(), "audio_separator.lock")

        # Try to acquire lock
        while True:
            try:
                # First check if there's a stale lock
                if os.path.exists(lock_file_path):
                    try:
                        with open(lock_file_path, "r") as f:
                            lock_data = json.load(f)
                            pid = lock_data.get("pid")
                            start_time = datetime.fromisoformat(lock_data.get("start_time"))
                            running_track = lock_data.get("track")

                            # Check if process is still running
                            if not psutil.pid_exists(pid):
                                self.logger.warning(f"Found stale lock from dead process {pid}, removing...")
                                os.remove(lock_file_path)
                            else:
                                # Calculate runtime
                                runtime = datetime.now() - start_time
                                runtime_mins = runtime.total_seconds() / 60

                                # Get process command line
                                try:
                                    proc = psutil.Process(pid)
                                    cmdline_args = proc.cmdline()
                                    # Handle potential bytes in cmdline args (cross-platform compatibility)
                                    cmd = " ".join(arg.decode('utf-8', errors='replace') if isinstance(arg, bytes) else arg for arg in cmdline_args)
                                except (psutil.AccessDenied, psutil.NoSuchProcess):
                                    cmd = "<command unavailable>"

                                self.logger.info(
                                    f"Waiting for other audio separation process to complete before starting separation for {artist_title}...\n"
                                    f"Currently running process details:\n"
                                    f"  Track: {running_track}\n"
                                    f"  PID: {pid}\n"
                                    f"  Running time: {runtime_mins:.1f} minutes\n"
                                    f"  Command: {cmd}\n"
                                    f"To force clear the lock and kill the process, run:\n"
                                    f"  kill {pid} && rm {lock_file_path}"
                                )
                    except (json.JSONDecodeError, KeyError, ValueError) as e:
                        self.logger.warning(f"Found invalid lock file, removing: {e}")
                        os.remove(lock_file_path)

                # Try to acquire lock
                lock_file = open(lock_file_path, "w")
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

                # Write metadata to lock file
                lock_data = {
                    "pid": os.getpid(),
                    "start_time": datetime.now().isoformat(),
                    "track": f"{artist_title}",
                }
                json.dump(lock_data, lock_file)
                lock_file.flush()
                break

            except IOError as e:
                if e.errno != errno.EAGAIN:
                    raise
                # Lock is held by another process
                time.sleep(30)  # Wait 30 seconds before trying again
                continue

        try:
            stems_dir = self._create_stems_directory(track_output_dir)
            result = {"clean_instrumental": {}, "other_stems": {}, "backing_vocals": {}, "combined_instrumentals": {}}

            if os.environ.get("KARAOKE_GEN_SKIP_AUDIO_SEPARATION"):
                return result

            # Check if we have ensemble presets configured
            instrumental_preset = getattr(self, 'instrumental_preset', None)
            karaoke_preset = getattr(self, 'karaoke_preset', None)

            if instrumental_preset:
                # Stage 1: Ensemble preset mode — higher quality, uses multiple models
                self.logger.info(f"Stage 1: Using ensemble preset '{instrumental_preset}'")
                separator = _separator_cls()(
                    log_level=self.log_level,
                    log_formatter=self.log_formatter,
                    model_file_dir=self.model_file_dir,
                    output_format=self.lossless_output_format,
                    **_separator_kwargs(),
                    output_dir=stems_dir,
                    ensemble_preset=instrumental_preset,
                )
                separator.load_model()
                output_files = separator.separate(audio_file)
                self.logger.info(f"Stage 1 ensemble produced {len(output_files)} files: {output_files}")

                # Find vocals and instrumental from ensemble output
                # Output filenames follow: {base}_(StemTag)_preset_{name}.flac
                # where StemTag is "Vocals", "Instrumental", or "No Vocal"
                # Must match the stem tag specifically, not the preset name
                # (e.g., preset "instrumental_clean" contains "instrumental")
                for f in output_files:
                    basename = os.path.basename(f).lower()
                    # Extract stem tag: text between _( and )_ in the filename
                    stem_tag = ""
                    tag_start = basename.rfind("_(")
                    tag_end = basename.find(")_", tag_start) if tag_start >= 0 else -1
                    if tag_start >= 0 and tag_end >= 0:
                        stem_tag = basename[tag_start + 2:tag_end]

                    if stem_tag in ("no vocal", "instrumental", "no_vocal"):
                        # Move instrumental to track_output_dir per convention
                        final_path = os.path.join(track_output_dir, os.path.basename(f))
                        if f != final_path:
                            shutil.move(f, final_path)
                        result["clean_instrumental"]["instrumental"] = final_path
                    elif stem_tag in ("vocals", "vocal"):
                        result["clean_instrumental"]["vocals"] = f
                    else:
                        self.logger.warning(f"Stage 1: Unrecognized stem tag '{stem_tag}' in {basename}")
            else:
                # Legacy mode — individual model calls (existing code)
                separator = _separator_cls()(
                    log_level=self.log_level,
                    log_formatter=self.log_formatter,
                    model_file_dir=self.model_file_dir,
                    output_format=self.lossless_output_format,
                    **_separator_kwargs(),
                )
                result["clean_instrumental"] = self._separate_clean_instrumental(
                    separator, audio_file, artist_title, track_output_dir, stems_dir
                )
                result["other_stems"] = self._separate_other_stems(separator, audio_file, artist_title, stems_dir)

            # Stage 2: Backing vocals separation
            vocals_path = result["clean_instrumental"].get("vocals")
            has_backing_config = karaoke_preset or self.backing_vocals_models

            if vocals_path and has_backing_config:
                if karaoke_preset:
                    self.logger.info(f"Stage 2: Using ensemble preset '{karaoke_preset}'")

                    # Rename vocals file to strip Stage 1 stem tags before passing
                    # to Stage 2. The ensemble code uses regex to find the FIRST
                    # _(Tag)_ in intermediate filenames to classify stems. If the
                    # input already has _(Vocals)_preset_instrumental_clean in its
                    # name, the regex matches that instead of the Stage 2 tag,
                    # causing all stems to be classified as "Vocals".
                    clean_vocals_name = f"{artist_title} (Vocals).{self.lossless_output_format.lower()}"
                    clean_vocals_path = os.path.join(stems_dir, clean_vocals_name)
                    shutil.copy2(vocals_path, clean_vocals_path)
                    self.logger.info(f"Stage 2: Renamed vocals input to avoid stem tag collision: {os.path.basename(clean_vocals_path)}")

                    bv_separator = _separator_cls()(
                        log_level=self.log_level,
                        log_formatter=self.log_formatter,
                        model_file_dir=self.model_file_dir,
                        output_format=self.lossless_output_format,
                        **_separator_kwargs(),
                        output_dir=stems_dir,
                        ensemble_preset=karaoke_preset,
                    )
                    bv_separator.load_model()
                    bv_output_files = bv_separator.separate(clean_vocals_path)
                    self.logger.info(f"Stage 2 ensemble produced {len(bv_output_files)} files: {bv_output_files}")

                    bv_key = karaoke_preset
                    result["backing_vocals"][bv_key] = {}
                    for f in bv_output_files:
                        basename = os.path.basename(f).lower()
                        # Extract stem tag: text between _( and )_ in the filename
                        stem_tag = ""
                        tag_start = basename.rfind("_(")
                        tag_end = basename.find(")_", tag_start) if tag_start >= 0 else -1
                        if tag_start >= 0 and tag_end >= 0:
                            stem_tag = basename[tag_start + 2:tag_end]

                        if stem_tag in ("no vocal", "instrumental", "no_vocal", "backing"):
                            result["backing_vocals"][bv_key]["backing_vocals"] = f
                        elif stem_tag in ("vocals", "vocal"):
                            result["backing_vocals"][bv_key]["lead_vocals"] = f
                        else:
                            self.logger.warning(f"Stage 2: Unrecognized stem tag '{stem_tag}' in {basename}")
                else:
                    # Legacy: individual model calls (existing code)
                    result["backing_vocals"] = self._separate_backing_vocals(
                        separator, vocals_path, artist_title, stems_dir
                    )

            # Combined instrumentals + normalization
            if result["clean_instrumental"].get("instrumental") and result["backing_vocals"]:
                result["combined_instrumentals"] = self._generate_combined_instrumentals(
                    result["clean_instrumental"]["instrumental"], result["backing_vocals"], artist_title, track_output_dir
                )
            if getattr(self, "second_pass_enabled", False):
                self._second_pass(result, artist_title, track_output_dir)
            self._normalize_audio_files(result, artist_title, track_output_dir)

            self.logger.info("Audio separation, combination, and normalization process completed")
            return result
        finally:
            # Release lock
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()
            try:
                os.remove(lock_file_path)
            except OSError:
                pass

    def _process_audio_separation_remote(self, audio_file, artist_title, track_output_dir, remote_api_url):
        """Process audio separation using remote API with proper two-stage workflow."""
        self.logger.info(f"Starting remote audio separation process for {artist_title}")
        
        # Initialize the API client
        api_client = _remote_client_cls()(remote_api_url, self.logger)
        
        stems_dir = self._create_stems_directory(track_output_dir)
        result = {"clean_instrumental": {}, "other_stems": {}, "backing_vocals": {}, "combined_instrumentals": {}}

        if os.environ.get("KARAOKE_GEN_SKIP_AUDIO_SEPARATION"):
            return result

        # Derive a safe file prefix — use job_id if available (avoids artist/title encoding issues)
        job_id = getattr(self, 'job_id', None)
        file_prefix = job_id if job_id else artist_title.replace("/", "_").replace("\\", "_")

        try:
            # Stage 1: Separate into mixed_instrumental + mixed_vocals
            instrumental_preset = getattr(self, 'instrumental_preset', None)

            stage1_kwargs = {
                "timeout": 1800,  # 30 minutes
                "poll_interval": 15,
                "download": True,
                "output_dir": stems_dir,
                "output_format": self.lossless_output_format.lower(),
                "custom_output_names": {"Vocals": f"{file_prefix}_mixed_vocals", "Instrumental": f"{file_prefix}_mixed_instrumental"},
            }

            if instrumental_preset:
                self.logger.info(f"Stage 1: Using ensemble preset '{instrumental_preset}'")
                stage1_kwargs["preset"] = instrumental_preset
            else:
                stage1_models = []
                if self.clean_instrumental_model:
                    stage1_models.append(self.clean_instrumental_model)
                stage1_models.extend(self.other_stems_models)
                self.logger.info(f"Stage 1: Using explicit models: {stage1_models}")
                stage1_kwargs["models"] = stage1_models

            # Use GCS URI for Stage 1 if available (avoids 413 for large files)
            input_gcs_uri = getattr(self, 'input_gcs_uri', None)
            if input_gcs_uri:
                self.logger.info(f"Stage 1: Using GCS URI: {input_gcs_uri}")
                stage1_kwargs["gcs_uri"] = input_gcs_uri
                stage1_result = api_client.separate_audio_and_wait(
                    **stage1_kwargs,
                )
            else:
                stage1_result = api_client.separate_audio_and_wait(
                    audio_file,
                    **stage1_kwargs,
                )

            if stage1_result["status"] != "completed":
                raise Exception(f"Stage 1 remote audio separation failed: {stage1_result.get('error', 'Unknown error')}")

            self.logger.info(f"Stage 1 completed. Downloaded {len(stage1_result.get('downloaded_files', []))} files")

            if len(stage1_result.get("downloaded_files", [])) == 0:
                raise Exception("Stage 1 completed but no files were downloaded.")

            # Organize Stage 1 results by known filenames
            fmt = self.lossless_output_format.lower()
            mixed_vocals_path = os.path.join(stems_dir, f"{file_prefix}_mixed_vocals.{fmt}")
            mixed_instrumental_path = os.path.join(stems_dir, f"{file_prefix}_mixed_instrumental.{fmt}")

            result = {"clean_instrumental": {}, "other_stems": {}, "backing_vocals": {}, "combined_instrumentals": {}}

            if os.path.exists(mixed_vocals_path):
                result["clean_instrumental"]["vocals"] = mixed_vocals_path
            if os.path.exists(mixed_instrumental_path):
                # Move instrumental to track_output_dir (not stems_dir) per existing convention
                final_instrumental_path = os.path.join(track_output_dir, f"{file_prefix}_mixed_instrumental.{fmt}")
                if mixed_instrumental_path != final_instrumental_path:
                    shutil.move(mixed_instrumental_path, final_instrumental_path)
                result["clean_instrumental"]["instrumental"] = final_instrumental_path

            # Validate essential outputs
            missing = []
            if not result["clean_instrumental"].get("vocals"):
                missing.append("mixed_vocals")
            if not result["clean_instrumental"].get("instrumental"):
                missing.append("mixed_instrumental")
            if missing:
                downloaded = [os.path.basename(f) for f in stage1_result.get("downloaded_files", [])]
                raise Exception(f"Stage 1 missing: {', '.join(missing)}. Downloaded: {downloaded}")

            # Stage 2: Separate vocals into lead_vocals + backing_vocals
            karaoke_preset = getattr(self, 'karaoke_preset', None)
            has_backing_config = karaoke_preset or self.backing_vocals_models

            if result["clean_instrumental"].get("vocals") and has_backing_config:
                self.logger.info(f"Stage 2: Processing mixed vocals for backing vocals separation...")
                vocals_path = result["clean_instrumental"]["vocals"]

                stage2_kwargs = {
                    "timeout": 900,  # 15 minutes
                    "poll_interval": 10,
                    "download": True,
                    "output_dir": stems_dir,
                    "output_format": self.lossless_output_format.lower(),
                    "custom_output_names": {"Vocals": f"{file_prefix}_lead_vocals", "Instrumental": f"{file_prefix}_backing_vocals"},
                }

                if karaoke_preset:
                    self.logger.info(f"Stage 2: Using ensemble preset '{karaoke_preset}'")
                    stage2_kwargs["preset"] = karaoke_preset
                else:
                    self.logger.info(f"Stage 2: Using explicit models: {self.backing_vocals_models}")
                    stage2_kwargs["models"] = self.backing_vocals_models

                stage2_result = api_client.separate_audio_and_wait(
                    vocals_path,
                    **stage2_kwargs,
                )

                if stage2_result["status"] != "completed":
                    raise Exception(f"Stage 2 failed: {stage2_result.get('error', 'Unknown error')}")

                self.logger.info(f"Stage 2 completed. Downloaded {len(stage2_result.get('downloaded_files', []))} files")

                if len(stage2_result.get("downloaded_files", [])) == 0:
                    raise Exception("Stage 2 completed but no files were downloaded.")

                # Organize Stage 2 results by known filenames
                lead_vocals_path = os.path.join(stems_dir, f"{file_prefix}_lead_vocals.{fmt}")
                backing_vocals_path = os.path.join(stems_dir, f"{file_prefix}_backing_vocals.{fmt}")

                # Use a generic key for the backing vocals model (preset name or first model)
                bv_key = karaoke_preset or (self.backing_vocals_models[0] if self.backing_vocals_models else "karaoke")
                result["backing_vocals"][bv_key] = {}

                if os.path.exists(lead_vocals_path):
                    result["backing_vocals"][bv_key]["lead_vocals"] = lead_vocals_path
                if os.path.exists(backing_vocals_path):
                    result["backing_vocals"][bv_key]["backing_vocals"] = backing_vocals_path

                # Validate
                missing = []
                if not result["backing_vocals"][bv_key].get("lead_vocals"):
                    missing.append("lead_vocals")
                if not result["backing_vocals"][bv_key].get("backing_vocals"):
                    missing.append("backing_vocals")
                if missing:
                    downloaded = [os.path.basename(f) for f in stage2_result.get("downloaded_files", [])]
                    raise Exception(f"Stage 2 missing: {', '.join(missing)}. Downloaded: {downloaded}")
            else:
                result["backing_vocals"] = {}
            
            # Generate combined instrumentals
            if result["clean_instrumental"].get("instrumental") and result["backing_vocals"]:
                result["combined_instrumentals"] = self._generate_combined_instrumentals(
                    result["clean_instrumental"]["instrumental"], result["backing_vocals"], artist_title, track_output_dir
                )
            else:
                result["combined_instrumentals"] = {}
            
            # Normalize audio files
            self._normalize_audio_files(result, artist_title, track_output_dir)

            self.logger.info("Remote audio separation, combination, and normalization process completed")
            return result
            
        except Exception as e:
            self.logger.error(f"Error during remote audio separation: {str(e)}", exc_info=True)
            raise e

    def _organize_stage1_remote_results(self, downloaded_files, artist_title, track_output_dir, stems_dir):
        """Organize stage 1 separation results (clean instrumental + other stems)."""
        result = {"clean_instrumental": {}, "other_stems": {}}
        
        for file_path in downloaded_files:
            filename = os.path.basename(file_path)
            self.logger.debug(f"Stage 1 - Processing downloaded file: {filename}")
            
            # Determine which model and stem type this file represents
            model_name = None
            stem_type = None
            
            # Extract model name and stem type from filename
            # Expected format: "audio_(StemType)_modelname.ext"
            if "_(Vocals)_" in filename:
                stem_type = "Vocals"
                model_name = filename.split("_(Vocals)_")[1].split(".")[0]
            elif "_(Instrumental)_" in filename:
                stem_type = "Instrumental"
                model_name = filename.split("_(Instrumental)_")[1].split(".")[0]
            elif "_(Drums)_" in filename:
                stem_type = "Drums"
                model_name = filename.split("_(Drums)_")[1].split(".")[0]
            elif "_(Bass)_" in filename:
                stem_type = "Bass"
                model_name = filename.split("_(Bass)_")[1].split(".")[0]
            elif "_(Other)_" in filename:
                stem_type = "Other"
                model_name = filename.split("_(Other)_")[1].split(".")[0]
            elif "_(Guitar)_" in filename:
                stem_type = "Guitar"
                model_name = filename.split("_(Guitar)_")[1].split(".")[0]
            elif "_(Piano)_" in filename:
                stem_type = "Piano"
                model_name = filename.split("_(Piano)_")[1].split(".")[0]
            else:
                # Try to extract stem type from parentheses
                import re
                match = re.search(r'_\(([^)]+)\)_([^.]+)', filename)
                if match:
                    stem_type = match.group(1)
                    model_name = match.group(2)
                else:
                    self.logger.warning(f"Could not parse stem type and model from filename: {filename}")
                    continue
            
            # Check if this model name matches the clean instrumental model
            is_clean_instrumental_model = (
                model_name == self.clean_instrumental_model or 
                self.clean_instrumental_model.startswith(model_name) or
                model_name.startswith(self.clean_instrumental_model.split('.')[0])
            )
            
            if is_clean_instrumental_model:
                if stem_type == "Vocals":
                    target_path = os.path.join(stems_dir, f"{artist_title} (Vocals {self.clean_instrumental_model}).{self.lossless_output_format}")
                    shutil.move(file_path, target_path)
                    result["clean_instrumental"]["vocals"] = target_path
                elif stem_type == "Instrumental":
                    target_path = os.path.join(track_output_dir, f"{artist_title} (Instrumental {self.clean_instrumental_model}).{self.lossless_output_format}")
                    shutil.move(file_path, target_path)
                    result["clean_instrumental"]["instrumental"] = target_path
            
            elif any(model_name == os_model or os_model.startswith(model_name) or model_name.startswith(os_model.split('.')[0]) for os_model in self.other_stems_models):
                # Find the matching other stems model
                matching_os_model = None
                for os_model in self.other_stems_models:
                    if model_name == os_model or os_model.startswith(model_name) or model_name.startswith(os_model.split('.')[0]):
                        matching_os_model = os_model
                        break
                
                if matching_os_model:
                    if matching_os_model not in result["other_stems"]:
                        result["other_stems"][matching_os_model] = {}
                    
                    target_path = os.path.join(stems_dir, f"{artist_title} ({stem_type} {matching_os_model}).{self.lossless_output_format}")
                    shutil.move(file_path, target_path)
                    result["other_stems"][matching_os_model][stem_type] = target_path
        
        return result

    def _organize_stage2_remote_results(self, downloaded_files, artist_title, stems_dir):
        """Organize stage 2 separation results (backing vocals)."""
        result = {}
        
        for file_path in downloaded_files:
            filename = os.path.basename(file_path)
            self.logger.debug(f"Stage 2 - Processing downloaded file: {filename}")
            
            # Determine which model and stem type this file represents
            model_name = None
            stem_type = None
            
            # Extract model name and stem type from filename
            if "_(Vocals)_" in filename:
                stem_type = "Vocals"
                model_name = filename.split("_(Vocals)_")[1].split(".")[0]
            elif "_(Instrumental)_" in filename:
                stem_type = "Instrumental"
                model_name = filename.split("_(Instrumental)_")[1].split(".")[0]
            else:
                # Try to extract stem type from parentheses
                import re
                match = re.search(r'_\(([^)]+)\)_([^.]+)', filename)
                if match:
                    stem_type = match.group(1)
                    model_name = match.group(2)
                else:
                    self.logger.warning(f"Could not parse stem type and model from filename: {filename}")
                    continue
            
            # Find the matching backing vocals model
            matching_bv_model = None
            for bv_model in self.backing_vocals_models:
                if model_name == bv_model or bv_model.startswith(model_name) or model_name.startswith(bv_model.split('.')[0]):
                    matching_bv_model = bv_model
                    break
            
            if matching_bv_model:
                if matching_bv_model not in result:
                    result[matching_bv_model] = {}
                
                if stem_type == "Vocals":
                    target_path = os.path.join(stems_dir, f"{artist_title} (Lead Vocals {matching_bv_model}).{self.lossless_output_format}")
                    shutil.move(file_path, target_path)
                    result[matching_bv_model]["lead_vocals"] = target_path
                elif stem_type == "Instrumental":
                    target_path = os.path.join(stems_dir, f"{artist_title} (Backing Vocals {matching_bv_model}).{self.lossless_output_format}")
                    shutil.move(file_path, target_path)
                    result[matching_bv_model]["backing_vocals"] = target_path
        
        return result

    def _create_stems_directory(self, track_output_dir):
        stems_dir = os.path.join(track_output_dir, "stems")
        os.makedirs(stems_dir, exist_ok=True)
        self.logger.info(f"Created stems directory: {stems_dir}")
        return stems_dir

    def _separate_clean_instrumental(self, separator, audio_file, artist_title, track_output_dir, stems_dir):
        self.logger.info(f"Separating using clean instrumental model: {self.clean_instrumental_model}")
        instrumental_path = os.path.join(
            track_output_dir, f"{artist_title} (Instrumental {self.clean_instrumental_model}).{self.lossless_output_format}"
        )
        vocals_path = os.path.join(stems_dir, f"{artist_title} (Vocals {self.clean_instrumental_model}).{self.lossless_output_format}")

        result = {}
        if not self._file_exists(instrumental_path) or not self._file_exists(vocals_path):
            separator.load_model(model_filename=self.clean_instrumental_model)
            clean_output_files = separator.separate(audio_file)

            for file in clean_output_files:
                if "(Vocals)" in file and not self._file_exists(vocals_path):
                    shutil.move(file, vocals_path)
                    result["vocals"] = vocals_path
                elif "(Instrumental)" in file and not self._file_exists(instrumental_path):
                    shutil.move(file, instrumental_path)
                    result["instrumental"] = instrumental_path
        else:
            result["vocals"] = vocals_path
            result["instrumental"] = instrumental_path

        return result

    def _separate_other_stems(self, separator, audio_file, artist_title, stems_dir):
        self.logger.info(f"Separating using other stems models: {self.other_stems_models}")
        result = {}
        for model in self.other_stems_models:
            self.logger.info(f"Processing with model: {model}")
            result[model] = {}

            # Check if any stem files for this model already exist
            existing_stems = glob.glob(os.path.join(stems_dir, f"{artist_title} (*{model}).{self.lossless_output_format}"))

            if existing_stems:
                self.logger.info(f"Found existing stem files for model {model}, skipping separation")
                for stem_file in existing_stems:
                    stem_name = os.path.basename(stem_file).split("(")[1].split(")")[0].strip()
                    result[model][stem_name] = stem_file
            else:
                separator.load_model(model_filename=model)
                other_stems_output = separator.separate(audio_file)

                for file in other_stems_output:
                    file_name = os.path.basename(file)
                    stem_name = file_name[file_name.rfind("_(") + 2 : file_name.rfind(")_")]
                    new_filename = f"{artist_title} ({stem_name} {model}).{self.lossless_output_format}"
                    other_stem_path = os.path.join(stems_dir, new_filename)
                    if not self._file_exists(other_stem_path):
                        shutil.move(file, other_stem_path)
                    result[model][stem_name] = other_stem_path

        return result

    def _separate_backing_vocals(self, separator, vocals_path, artist_title, stems_dir):
        self.logger.info(f"Separating clean vocals using backing vocals models: {self.backing_vocals_models}")
        result = {}
        for model in self.backing_vocals_models:
            self.logger.info(f"Processing with model: {model}")
            result[model] = {}
            lead_vocals_path = os.path.join(stems_dir, f"{artist_title} (Lead Vocals {model}).{self.lossless_output_format}")
            backing_vocals_path = os.path.join(stems_dir, f"{artist_title} (Backing Vocals {model}).{self.lossless_output_format}")

            if not self._file_exists(lead_vocals_path) or not self._file_exists(backing_vocals_path):
                separator.load_model(model_filename=model)
                backing_vocals_output = separator.separate(vocals_path)

                for file in backing_vocals_output:
                    if "(Vocals)" in file and not self._file_exists(lead_vocals_path):
                        shutil.move(file, lead_vocals_path)
                        result[model]["lead_vocals"] = lead_vocals_path
                    elif "(Instrumental)" in file and not self._file_exists(backing_vocals_path):
                        shutil.move(file, backing_vocals_path)
                        result[model]["backing_vocals"] = backing_vocals_path
            else:
                result[model]["lead_vocals"] = lead_vocals_path
                result[model]["backing_vocals"] = backing_vocals_path
        return result

    def _second_pass(self, separation_result, artist_title, track_output_dir):
        """``_separate_reduced_backing`` as an optional extra: a failure is logged, not raised.

        Unless ``second_pass_required`` is set: a finished video already uses the reduced
        version, so re-creating purged stems has to produce it again, however little was removed.
        """
        started = time.time()
        required = getattr(self, "second_pass_required", False)
        try:
            reduced = self._separate_reduced_backing(separation_result, artist_title, track_output_dir, required)
        except Exception as e:
            if required:
                raise
            self.logger.warning(f"Second backing-vocals pass failed (non-fatal): {e}", exc_info=True)
            return
        if reduced:
            separation_result["reduced_backing"] = reduced
            self.logger.info(f"Second pass took {time.time() - started:.0f}s")

    def _separate_reduced_backing(self, separation_result, artist_title, track_output_dir, required=False):
        """Run the karaoke model again on the backing-vocals stem ("second pass").

        On songs with several voices the first pass can leave a singer in the backing
        stem; a second pass sometimes takes that voice out. When it removes something
        audible, returns ``{"backing_vocals", "instrumental", "comparison"}`` (the reduced
        backing stem, the clean instrumental mixed with it, and what changed). When it
        doesn't, returns ``{"comparison"}`` only. Returns None when there is nothing to run on.

        Must run before the clean instrumental is normalized, so the backing vocals sit at
        the same level against the music as in the first-pass mix.
        """
        from karaoke_gen.instrumental_review.second_pass import MIN_REMOVED_SECONDS, compare_second_pass
        from karaoke_gen.instrumental_review.stem_comparison import _rms_db_envelope

        backing = next(iter((separation_result.get("backing_vocals") or {}).values()), {}).get("backing_vocals")
        clean = (separation_result.get("clean_instrumental") or {}).get("instrumental")
        if not (backing and clean and self._file_exists(backing) and self._file_exists(clean)):
            if required:
                raise RuntimeError("Second pass is required but the backing or instrumental stem is missing")
            return None

        # Too little audible backing for the pass to find anything: skip the GPU time.
        audible_seconds = sum(db > -40.0 for db in _rms_db_envelope(backing, 100)) / 10
        if audible_seconds < MIN_REMOVED_SECONDS and not required:
            self.logger.info(f"Second pass skipped: only {audible_seconds:.1f}s of audible backing vocals")
            return None

        out_dir = os.path.join(track_output_dir, "second_pass")
        os.makedirs(out_dir, exist_ok=True)
        separator = _separator_cls()(
            log_level=self.log_level,
            log_formatter=self.log_formatter,
            model_file_dir=self.model_file_dir,
            output_format=self.lossless_output_format,
            **_separator_kwargs(),
            output_dir=out_dir,
        )
        separator.load_model(SECOND_PASS_MODEL)
        separator.separate(backing, {"Vocals": "removed", "Instrumental": "kept"})
        ext = self.lossless_output_format.lower()
        removed, kept = (os.path.join(out_dir, f"{name}.{ext}") for name in ("removed", "kept"))

        comparison = compare_second_pass(backing, removed, kept)
        self.logger.info(
            f"Second pass removed {comparison.removed_audible_seconds}s of audible vocals "
            f"(from {comparison.backing_audible_seconds}s)"
        )
        result = {"comparison": comparison.to_dict()}
        if comparison.removed_something or required:
            mixed = self._generate_combined_instrumentals(
                clean, {"second pass": {"backing_vocals": kept}}, artist_title, track_output_dir
            )["second pass"]
            if not (self._file_exists(mixed) and os.path.getsize(mixed) > 0):  # ffmpeg errors aren't raised
                raise RuntimeError("Mixing the reduced backing vocals failed")
            result.update(backing_vocals=kept, instrumental=mixed)
        return result

    def _generate_combined_instrumentals(self, instrumental_path, backing_vocals_result, artist_title, track_output_dir):
        self.logger.info("Generating combined instrumental tracks with backing vocals")
        result = {}
        for model, paths in backing_vocals_result.items():
            backing_vocals_path = paths.get("backing_vocals")
            if not backing_vocals_path:
                self.logger.error(f"Skipping combined instrumental for model {model}: backing_vocals path is missing")
                continue
            combined_path = os.path.join(track_output_dir, f"{artist_title} (Instrumental +BV {model}).{self.lossless_output_format}")

            if not self._file_exists(combined_path):
                ffmpeg_command = split_command(self.ffmpeg_base_command) + [
                    "-i", instrumental_path,
                    "-i", backing_vocals_path,
                    "-filter_complex", "[0:a][1:a]amix=inputs=2:duration=longest:weights=1 1",
                    "-c:a", self.lossless_output_format.lower(),
                    combined_path,
                ]

                self.logger.debug(f"Running command: {ffmpeg_command}")
                subprocess.run(ffmpeg_command)

            result[model] = combined_path
        return result

    def _normalize_audio_files(self, separation_result, artist_title, track_output_dir):
        self.logger.info("Normalizing clean instrumental and combined instrumentals")

        clean_instrumental_path = separation_result.get("clean_instrumental", {}).get("instrumental")
        if not clean_instrumental_path:
            raise ValueError(
                "Cannot normalize audio: clean instrumental path is missing. "
                "This indicates the audio separation did not produce the expected instrumental stem."
            )

        files_to_normalize = [
            ("clean_instrumental", clean_instrumental_path),
        ] + [("combined_instrumentals", path) for path in separation_result.get("combined_instrumentals", {}).values()]
        reduced_instrumental = separation_result.get("reduced_backing", {}).get("instrumental")
        if reduced_instrumental:
            files_to_normalize.append(("reduced_backing", reduced_instrumental))

        for key, file_path in files_to_normalize:
            if self._file_exists(file_path):
                try:
                    self._normalize_audio(file_path, file_path)  # Normalize in-place

                    # Verify the normalized file
                    if os.path.getsize(file_path) > 0:
                        self.logger.info(f"Successfully normalized: {file_path}")
                    else:
                        raise Exception("Normalized file is empty")

                except Exception as e:
                    self.logger.error(f"Error during normalization of {file_path}: {e}")
                    self.logger.warning(f"Normalization failed for {file_path}. Original file remains unchanged.")
            else:
                self.logger.warning(f"File not found for normalization: {file_path}")

        self.logger.info("Audio normalization process completed")

    def _normalize_audio(self, input_path, output_path, target_level=0.0):
        self.logger.info(f"Normalizing audio file: {input_path}")

        # Load audio file
        from pydub import AudioSegment

        audio = AudioSegment.from_file(input_path, format=self.lossless_output_format.lower())

        # Calculate the peak amplitude
        peak_amplitude = float(audio.max_dBFS)

        # Calculate the necessary gain
        gain_db = target_level - peak_amplitude

        # Apply gain
        normalized_audio = audio.apply_gain(gain_db)

        # Ensure the audio is not completely silent
        if normalized_audio.rms == 0:
            self.logger.warning(f"Normalized audio is silent for {input_path}. Using original audio.")
            normalized_audio = audio

        # Export normalized audio, overwriting the original file
        normalized_audio.export(output_path, format=self.lossless_output_format.lower())

        self.logger.info(f"Normalized audio saved, replacing: {output_path}")
        self.logger.debug(f"Original peak: {peak_amplitude} dB, Applied gain: {gain_db} dB")

    def apply_countdown_padding_to_instrumentals(self, separation_result, padding_seconds, artist_title, track_output_dir):
        """
        Apply countdown padding to all instrumental audio files.
        
        When LyricsTranscriber adds countdown padding to vocals, this method ensures
        all instrumental tracks are padded by the same amount to maintain synchronization.
        
        Args:
            separation_result: Dictionary containing paths to separated audio files
            padding_seconds: Amount of padding to apply (e.g., 3.0)
            artist_title: Artist and title string for naming padded files
            track_output_dir: Output directory for padded files
            
        Returns:
            Dictionary with updated paths to padded instrumental files
        """
        self.logger.info(
            f"Applying {padding_seconds}s countdown padding to all instrumental files to match vocal padding"
        )
        
        padded_result = {
            "clean_instrumental": {},
            "other_stems": {},
            "backing_vocals": {},
            "combined_instrumentals": {},
        }
        
        # Pad clean instrumental
        if "clean_instrumental" in separation_result and separation_result["clean_instrumental"].get("instrumental"):
            original_instrumental = separation_result["clean_instrumental"]["instrumental"]
            
            # Insert "Padded" before the file extension
            base, ext = os.path.splitext(original_instrumental)
            padded_instrumental = f"{base} (Padded){ext}"
            
            if not self._file_exists(padded_instrumental):
                self.logger.info(f"Padding clean instrumental: {original_instrumental}")
                self.pad_audio_file(original_instrumental, padded_instrumental, padding_seconds)
            
            padded_result["clean_instrumental"]["instrumental"] = padded_instrumental
            padded_result["clean_instrumental"]["vocals"] = separation_result["clean_instrumental"].get("vocals")
        
        # Pad combined instrumentals (instrumental + backing vocals)
        if "combined_instrumentals" in separation_result:
            for model, combined_path in separation_result["combined_instrumentals"].items():
                base, ext = os.path.splitext(combined_path)
                padded_combined = f"{base} (Padded){ext}"
                
                if not self._file_exists(padded_combined):
                    self.logger.info(f"Padding combined instrumental ({model}): {combined_path}")
                    self.pad_audio_file(combined_path, padded_combined, padding_seconds)
                
                padded_result["combined_instrumentals"][model] = padded_combined
        
        # Copy over other stems and backing vocals without padding
        # (these are typically not used in final output, but preserve the structure)
        padded_result["other_stems"] = separation_result.get("other_stems", {})
        padded_result["backing_vocals"] = separation_result.get("backing_vocals", {})
        
        # Preserve Custom instrumental if present (already padded in karaoke_gen.py)
        if "Custom" in separation_result:
            padded_result["Custom"] = separation_result["Custom"]
        
        # Count actual padded files (don't assume clean instrumental was padded)
        padded_count = (1 if padded_result["clean_instrumental"].get("instrumental") else 0) + len(padded_result["combined_instrumentals"])
        
        if padded_count > 0:
            self.logger.info(
                f"✓ Countdown padding applied to {padded_count} instrumental file(s)"
            )
        else:
            self.logger.warning(
                "No instrumental files found to pad. Check that audio separation completed successfully."
            )
        
        return padded_result
