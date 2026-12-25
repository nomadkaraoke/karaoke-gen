"""Mixing the backing vocals back into the clean instrumental at a chosen level.

The level is relative to the natural mix: 1.0 sounds like the "Instrumental +BV" track that
separation produces, 0.7 is 30% quieter. The stored clean instrumental was peak-normalized after
that track was made and the backing stem wasn't, so the natural level is a per-song ratio
(``fit_backing_ratio``): ``mix = clean + level * ratio * backing``.
"""
import logging
import subprocess
from typing import Optional

import numpy as np
from pydub import AudioSegment

logger = logging.getLogger(__name__)

# What a job gets when nobody chose a level (auto-approval, clients without the control).
DEFAULT_BACKING_LEVEL = 0.7
MIN_BACKING_LEVEL = 0.0
MAX_BACKING_LEVEL = 1.5

# Sample rate the ratio fit decodes at: the fit is linear, so downmixing and resampling don't bias it.
_FIT_SAMPLE_RATE = 22050


def clamp_backing_level(level: float) -> float:
    return float(min(MAX_BACKING_LEVEL, max(MIN_BACKING_LEVEL, level)))


def decode_mono(source, sample_rate: int = _FIT_SAMPLE_RATE) -> np.ndarray:
    """Decode a file path or encoded bytes to mono float32 at ``sample_rate`` with ffmpeg."""
    is_bytes = isinstance(source, (bytes, bytearray))
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0" if is_bytes else str(source),
        "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "pipe:1",
    ]
    result = subprocess.run(cmd, input=source if is_bytes else None, capture_output=True, timeout=300)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg decode failed: {result.stderr.decode(errors='replace')[:500]}")
    return np.frombuffer(result.stdout, dtype=np.float32)


def fit_mix_coefficients(mix: np.ndarray, clean: np.ndarray, backing: np.ndarray) -> Optional[tuple]:
    """Least-squares ``(a, b)`` for ``mix ≈ a*clean + b*backing``, or None when there is nothing
    to fit (empty audio, silent clean or backing stem)."""
    n = min(len(mix), len(clean), len(backing))
    if n == 0:
        return None
    m, c, b = (np.asarray(x[:n], dtype=np.float64) for x in (mix, clean, backing))
    if not np.any(b) or not np.any(c):
        return None
    (a_coef, b_coef), *_ = np.linalg.lstsq(np.column_stack([c, b]), m, rcond=None)
    return float(a_coef), float(b_coef)


def fit_backing_ratio(mix: np.ndarray, clean: np.ndarray, backing: np.ndarray) -> Optional[float]:
    """b/a from ``fit_mix_coefficients``: the backing level of the natural mix relative to the
    stored clean instrumental. None when the fit is meaningless (silent backing, no clean
    component, or a non-positive coefficient)."""
    coefficients = fit_mix_coefficients(mix, clean, backing)
    if not coefficients or coefficients[0] <= 0 or coefficients[1] <= 0:
        return None
    return coefficients[1] / coefficients[0]


def _to_float(seg: AudioSegment) -> np.ndarray:
    samples = np.array(seg.get_array_of_samples(), dtype=np.float32)
    return samples.reshape(-1, seg.channels) / float(1 << (8 * seg.sample_width - 1))


def mix_backing(clean: AudioSegment, backing: AudioSegment, gain: float) -> AudioSegment:
    """``clean + gain * backing`` in float (no clipping), peak-normalized to 0 dBFS like every
    other separated instrumental. Output has the clean track's format and the shorter length."""
    if clean.sample_width == 3:  # 24-bit: numpy has no 3-byte int
        clean = clean.set_sample_width(4)
    backing = backing.set_frame_rate(clean.frame_rate).set_channels(clean.channels)
    backing = backing.set_sample_width(clean.sample_width)
    c, b = _to_float(clean), _to_float(backing)
    n = min(len(c), len(b))
    mixed = c[:n] + np.float32(gain) * b[:n]
    peak = float(np.max(np.abs(mixed))) if n else 0.0
    if peak > 0:
        mixed *= np.float32(0.999 / peak)
    full_scale = (1 << (8 * clean.sample_width - 1)) - 1
    dtype = {1: np.int8, 2: np.int16, 4: np.int32}[clean.sample_width]
    ints = np.round(mixed * full_scale).astype(dtype)
    return clean._spawn(ints.reshape(-1).tobytes())
