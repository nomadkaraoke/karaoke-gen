"""The backing-vocals level a reviewer chooses, and the instrumental mixed at that level.

See docs/BACKING-VOCALS-LEVEL.md. In short:

- ``state_data.backing_vocals_level``: gain on the backing vocals relative to the natural mix
  (1.0 = the separated "with backing" stem). Saved with every with-backing / reduced-backing
  selection; absent on jobs approved before levels existed (they render unchanged).
- ``state_data.backing_mix_ratios[source]``: the backing stem's natural level relative to the
  stored clean instrumental, fitted from the stems once and cached.
- Before the final encode, ``materialize_backing_level`` mixes the instrumental at the chosen
  level into ``stems/custom_instrumental.flac`` and switches the selection to ``custom``, which
  the encoder, storage retention and re-renders already handle.
"""
import logging
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional

from backend.utils.instrumental_stems import BACKING_VOCALS_KEY_BY_SELECTION, STEM_KEY_BY_SELECTION
from karaoke_gen.instrumental_review.backing_mix import (
    DEFAULT_BACKING_LEVEL,
    MAX_BACKING_LEVEL,
    clamp_backing_level,
    decode_mono,
    fit_many_from_chunks,
    iter_mono_chunks,
    ratio_from_coefficients,
)

logger = logging.getLogger(__name__)

LEVEL_KEY = "backing_vocals_level"
RATIOS_KEY = "backing_mix_ratios"
MIX_RECORD_KEY = "backing_vocals_mix"
CUSTOM_INSTRUMENTAL_PATH = "jobs/{job_id}/stems/custom_instrumental.flac"

# Levels this close to 1.0 keep the separated stem as it is.
_UNITY_TOLERANCE = 0.005

# One job's ratio fit at a time per instance. A fit runs up to five ffmpeg decodes, and several
# review pages opening at once used to stack them until the instance ran out of memory.
_fit_lock = threading.Lock()


def backing_level_for_selection(selection: Optional[str], requested: Optional[float]) -> Optional[float]:
    """The level to save with ``selection``: the requested one (clamped) or the default for a
    selection that includes backing vocals, None for any other selection."""
    if selection not in BACKING_VOCALS_KEY_BY_SELECTION:
        return None
    if requested is None:
        return DEFAULT_BACKING_LEVEL
    return clamp_backing_level(float(requested))


def save_selection_level(job_manager, job_id: str, selection: Optional[str], requested: Optional[float]) -> Optional[float]:
    """Store ``backing_vocals_level`` alongside a saved instrumental selection (None clears it)."""
    level = backing_level_for_selection(selection, requested)
    job_manager.update_state_data(job_id, LEVEL_KEY, level)
    return level


def sources_to_fit(job) -> list:
    """Backing sources whose natural level isn't cached yet and whose stems all exist."""
    cached = (job.state_data or {}).get(RATIOS_KEY) or {}
    stems = (job.file_urls or {}).get("stems", {})
    clean_path = stems.get(STEM_KEY_BY_SELECTION["clean"])
    return [
        source for source, backing_key in BACKING_VOCALS_KEY_BY_SELECTION.items()
        if source not in cached and clean_path
        and stems.get(STEM_KEY_BY_SELECTION[source]) and stems.get(backing_key)
    ]


def get_backing_ratios(job, storage=None, job_manager=None) -> Dict[str, float]:
    """Natural backing level for each backing source the job has, keyed by selection id.

    Cached values come from ``state_data``; missing ones are fitted from the review transcodes
    (small OGGs, usually already made) and cached when ``job_manager`` is given. Blocking.

    The fit streams the decoded audio through running sums, so its memory is a few ffmpeg
    processes plus the encoded OGGs, whatever the length of the song.
    """
    cached = dict((job.state_data or {}).get(RATIOS_KEY) or {})
    todo = sources_to_fit(job)
    if not todo:
        return cached

    from backend.services.audio_transcoding_service import AudioTranscodingService
    from backend.services.storage_service import StorageService

    stems = job.file_urls["stems"]
    clean_path = stems[STEM_KEY_BY_SELECTION["clean"]]
    transcoding = AudioTranscodingService(storage_service=storage or StorageService())
    paths = {clean_path}
    for source in todo:
        paths |= {stems[STEM_KEY_BY_SELECTION[source]], stems[BACKING_VOCALS_KEY_BY_SELECTION[source]]}

    def _fetch(path):
        return path, transcoding.get_review_audio_bytes(path)[0]

    # The lock covers the fetch too: for a job whose review OGGs aren't made yet, the fetch
    # transcodes them, which is the other heavy part of a cold fit.
    with _fit_lock:
        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            encoded = dict(pool.map(_fetch, paths))

        # One pass: every stem is decoded once, a chunk at a time, into the fits that use it.
        coefficients = fit_many_from_chunks(
            {path: iter_mono_chunks(data) for path, data in encoded.items()},
            {
                source: (stems[STEM_KEY_BY_SELECTION[source]], clean_path, stems[BACKING_VOCALS_KEY_BY_SELECTION[source]])
                for source in todo
            },
        )
        for source in todo:
            ratio = ratio_from_coefficients(coefficients[source])
            if ratio is None:
                logger.warning(f"Job {job.job_id}: could not fit the natural backing level for {source}")
                continue
            cached[source] = round(ratio, 5)
            logger.info(f"Job {job.job_id}: natural backing level for {source} = {ratio:.4f}")
            if job_manager is not None:
                job_manager.update_state_data(job.job_id, f"{RATIOS_KEY}.{source}", cached[source])
    return cached


def build_levelled_instrumental(
    job, source: str, level: float, mute_regions, storage, job_manager, allow_unity_fallback: bool = True,
) -> dict:
    """Mix clean + backing (``source``'s stem, ``mute_regions`` silenced) at ``level`` into
    ``stems/custom_instrumental.flac``. Returns ``{"gcs_path", "ratio", "result"}``. Blocking.

    Without a natural ratio it mixes 1:1 (a reviewer's mute edit must not fail), unless
    ``allow_unity_fallback`` is False, when it raises instead.
    """
    from karaoke_gen.instrumental_review import AudioEditor

    try:
        ratio = get_backing_ratios(job, storage, job_manager).get(source)
    except Exception as e:  # noqa: BLE001 - never block the reviewer's edit on the fit
        logger.warning(f"Job {job.job_id}: fitting the natural backing level failed: {e}")
        ratio = None
    if not ratio:
        if not allow_unity_fallback:
            raise RuntimeError(f"No natural backing level for {source}")
        # No fit (silent backing, or no mixed stem to fit against): mix 1:1, as before levels.
        logger.warning(f"Job {job.job_id}: no natural backing level for {source}, mixing 1:1")
        ratio = 1.0
    stems = job.file_urls.get("stems", {})
    output_path = CUSTOM_INSTRUMENTAL_PATH.format(job_id=job.job_id)
    with tempfile.TemporaryDirectory() as tmp:
        clean = os.path.join(tmp, "clean.flac")
        backing = os.path.join(tmp, "backing.flac")
        out = os.path.join(tmp, "custom_instrumental.flac")
        storage.download_file(stems[STEM_KEY_BY_SELECTION["clean"]], clean)
        storage.download_file(stems[BACKING_VOCALS_KEY_BY_SELECTION[source]], backing)
        result = AudioEditor(output_format="flac").create_custom_instrumental(
            clean_instrumental_path=clean,
            backing_vocals_path=backing,
            mute_regions=mute_regions,
            output_path=out,
            backing_gain=level * ratio,
        )
        storage.upload_file(out, output_path)
    job_manager.update_file_url(job.job_id, "stems", "custom_instrumental", output_path)
    from backend.services.audio_transcoding_service import AudioTranscodingService
    AudioTranscodingService(storage_service=storage).invalidate_cache(output_path)
    return {"gcs_path": output_path, "ratio": ratio, "result": result}


def materialize_backing_level(job_id: str, job_manager, storage) -> bool:
    """Before the final encode: if the job's selection has a level other than 100%, build the
    instrumental at that level and switch the selection to ``custom``. Returns True when it did.

    Idempotent (after it runs the selection is ``custom``). Blocking.
    """
    job = job_manager.get_job(job_id)
    state = (job.state_data or {}) if job else {}
    selection = state.get("instrumental_selection")
    level = state.get(LEVEL_KEY)
    if selection not in BACKING_VOCALS_KEY_BY_SELECTION or level is None:
        return False
    if abs(float(level) - 1.0) < _UNITY_TOLERANCE:
        return False

    built = build_levelled_instrumental(
        job, selection, float(level), [], storage, job_manager, allow_unity_fallback=False,
    )
    # "generated": made by the pipeline, not supplied or edited by a person, so it is never
    # mistaken for the user's own instrumental (has_custom_instrumental) and is dropped when
    # the stems change.
    job_manager.update_state_data(job_id, MIX_RECORD_KEY, {
        "source": selection, "level": float(level), "ratio": built["ratio"], "generated": True,
    })
    job_manager.update_state_data(job_id, "instrumental_selection", "custom")
    logger.info(f"Job {job_id}: built {selection} instrumental at backing level {float(level):.0%}")
    return True


def is_generated_mix(state_data: Optional[dict]) -> bool:
    """True when ``stems/custom_instrumental`` is a level mix the pipeline made (not the user's)."""
    return bool(((state_data or {}).get(MIX_RECORD_KEY) or {}).get("generated"))


def backing_source_of(state_data: Optional[dict]) -> Optional[str]:
    """Which version of the backing vocals the chosen instrumental uses: the selection itself,
    or for a custom instrumental mixed from a backing version, that version. None otherwise."""
    state = state_data or {}
    selection = state.get("instrumental_selection")
    if selection in BACKING_VOCALS_KEY_BY_SELECTION:
        return selection
    if selection == "custom":
        source = (state.get(MIX_RECORD_KEY) or {}).get("source")
        return source if source in BACKING_VOCALS_KEY_BY_SELECTION else None
    return None


def forget_mix_for_new_stems(job, job_manager) -> None:
    """The stems were (re)separated: cached ratios no longer apply, and a generated level mix
    was made from the old stems, so drop both. A selection that pointed at the generated mix
    goes back to its backing version (the level is kept), so the next render mixes the new
    stems. A person's own custom instrumental stays."""
    state = job.state_data or {}
    stale = [RATIOS_KEY] if state.get(RATIOS_KEY) else []
    if is_generated_mix(state):
        from google.cloud.firestore_v1 import DELETE_FIELD

        job_manager.update_job(job.job_id, {"file_urls.stems.custom_instrumental": DELETE_FIELD})
        stale.append(MIX_RECORD_KEY)
        if state.get("instrumental_selection") == "custom":
            job_manager.update_state_data(job.job_id, "instrumental_selection", state[MIX_RECORD_KEY]["source"])
    if stale:
        job_manager.delete_state_data_keys(job.job_id, stale)


def measure_backing_level(job, storage=None) -> dict:
    """Check the backing level actually in the job's final instrumental (ops and E2E).

    Only for a job whose selection is ``custom`` with a backing mix record (a level mix or a
    mute-region edit): fits ``stems/custom_instrumental`` against the clean and backing stems
    and divides by the natural ratio. ``measured_level`` is the level really in the audio
    (mute regions bias it low); None with ``fit_failed`` when the mix doesn't follow the clean
    stem. Reads the stored FLACs, not the review transcodes, which can be stale. Blocking.
    """
    from karaoke_gen.instrumental_review.backing_mix import fit_mix_coefficients

    state = job.state_data or {}
    record = state.get(MIX_RECORD_KEY) or {}
    source = backing_source_of(state)
    result = {
        "instrumental_selection": state.get("instrumental_selection"),
        "source": source,
        "saved_level": state.get(LEVEL_KEY),
        "mix": record or None,
        "natural_ratio": None,
        "measured_level": None,
        "fit_failed": False,
    }
    stems = (job.file_urls or {}).get("stems", {})
    mixed_path = stems.get("custom_instrumental")
    # A record can outlive its mix being used (e.g. a reviewer went back to the plain stem):
    # only a custom selection actually plays the mixed file.
    if state.get("instrumental_selection") != "custom" or not (source and record and mixed_path):
        return result

    from backend.services.storage_service import StorageService

    storage = storage or StorageService()
    natural = get_backing_ratios(job, storage).get(source)
    result["natural_ratio"] = natural
    if not natural:
        return result
    paths = [mixed_path, stems[STEM_KEY_BY_SELECTION["clean"]], stems[BACKING_VOCALS_KEY_BY_SELECTION[source]]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        mixed, clean, backing = pool.map(lambda p: decode_mono(storage.download_bytes(p)), paths)
    coefficients = fit_mix_coefficients(mixed, clean, backing)
    if not coefficients or coefficients[0] <= 0:
        result["fit_failed"] = True  # the mix doesn't contain the clean stem
        return result
    a_coef, b_coef = coefficients
    result["measured_level"] = round(max(b_coef, 0.0) / a_coef / natural, 4)
    return result
