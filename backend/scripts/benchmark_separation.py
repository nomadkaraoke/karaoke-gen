#!/usr/bin/env python3
"""
Benchmark gen's two-stage stem separation inside a GPU image.

Run it on the current and the candidate GPU image with the same song before bumping
AUDIO_SEPARATOR_VERSION in backend/Dockerfile.gpu-base, then compare the two reports.
It uses the same presets and settings as the audio worker, but touches no Firestore
or job state: it only reads the song and writes under the output prefix.

Self-contained, so it can run on images built before this file existed: upload it to
GCS and start a one-off Cloud Run job (L4) that downloads and runs it.

Usage: python benchmark_separation.py gs://bucket/song.flac gs://bucket/experiments/<run>/
"""
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time

INSTRUMENTAL_PRESET = "instrumental_clean"
KARAOKE_PRESET = "karaoke"


class DurationCapture(logging.Handler):
    """Collect the per-model "Separation duration" lines."""

    def __init__(self):
        super().__init__()
        self.durations = []

    def emit(self, record):
        match = re.search(r"Separation duration: (\d+):(\d+):(\d+)", record.getMessage())
        if match:
            hours, minutes, seconds = map(int, match.groups())
            self.durations.append(hours * 3600 + minutes * 60 + seconds)


def click_scores(path):
    """Jump at each whole second relative to the audio around it (chunks join on whole seconds)."""
    import numpy as np
    import soundfile as sf

    x, sr = sf.read(path, dtype="float32", always_2d=True)
    d = np.abs(np.diff(x.mean(1), 2))
    scores = []
    for c in range(sr, len(d) - 4000, sr):
        around = np.r_[d[c - 3000 : c - 100], d[c + 100 : c + 3000]]
        scores.append(float(d[c - 60 : c + 60].max() / (np.percentile(around, 99.5) + 2e-5)))
    return {
        "joins": len(scores),
        "over_2": {i + 1: round(v, 1) for i, v in enumerate(scores) if v > 2},
        "max": round(max(scores), 2) if scores else None,
        "rms_db": round(float(20 * np.log10(np.sqrt((x**2).mean()) + 1e-9)), 3),
        "peak": round(float(np.abs(x).max()), 4),
    }


def main(song_uri, output_uri):
    import torch
    from google.cloud import storage
    from importlib.metadata import version

    from karaoke_gen.audio_processor import AudioProcessor

    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    capture = DurationCapture()
    logging.getLogger("audio_separator.separator.separator").addHandler(capture)

    client = storage.Client()

    def blob(uri):
        bucket, _, path = uri[len("gs://") :].partition("/")
        return client.bucket(bucket).blob(path)

    output_uri = output_uri.rstrip("/")
    work = tempfile.mkdtemp(prefix="sepbench_")
    song = os.path.join(work, "song" + os.path.splitext(song_uri)[1])
    blob(song_uri).download_to_filename(song)
    model_dir = os.environ.get("MODEL_DIR", "/models")
    models_before = set(os.listdir(model_dir))

    processor = AudioProcessor(
        logger=logging.getLogger("separation_benchmark"),
        log_level=logging.INFO,
        log_formatter=None,
        model_file_dir=model_dir,
        lossless_output_format="FLAC",
        clean_instrumental_model=None,
        backing_vocals_models=[],
        other_stems_models=[],
        ffmpeg_base_command="ffmpeg -hide_banner -loglevel error -nostats -y",
    )
    processor.instrumental_preset = INSTRUMENTAL_PRESET
    processor.karaoke_preset = KARAOKE_PRESET

    started = time.time()
    result = processor.process_audio_separation(song, "Benchmark", work)
    total = time.time() - started

    stems = {
        "vocals": result["clean_instrumental"]["vocals"],
        "instrumental": result["clean_instrumental"]["instrumental"],
        "lead_vocals": result["backing_vocals"][KARAOKE_PRESET]["lead_vocals"],
        "backing_vocals": result["backing_vocals"][KARAOKE_PRESET]["backing_vocals"],
    }
    report = {
        "song": song_uri,
        "audio_separator": version("audio-separator"),
        "torch": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
        "total_seconds": round(total, 1),
        "model_seconds": capture.durations,
        # Anything here was missing from the image and had to be fetched at run time
        "files_added_to_model_dir": sorted(set(os.listdir(model_dir)) - models_before),
        "original": click_scores(song),
        "stems": {name: click_scores(path) for name, path in stems.items()},
    }
    freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True).stdout
    for name, path in stems.items():
        blob(f"{output_uri}/{name}.flac").upload_from_filename(path)
    blob(f"{output_uri}/pip-freeze.txt").upload_from_string(freeze)
    blob(f"{output_uri}/report.json").upload_from_string(json.dumps(report, indent=2))
    print("BENCHMARK_REPORT " + json.dumps(report))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
