"""Mixing the backing vocals back into the clean instrumental at a chosen level.

The level is relative to the natural mix: 1.0 sounds like the "Instrumental +BV" track that
separation produces, 0.7 is 30% quieter. The stored clean instrumental was peak-normalized after
that track was made and the backing stem wasn't, so the natural level is a per-song ratio
(``fit_backing_ratio``): ``mix = clean + level * ratio * backing``.
"""
import logging
import subprocess
import tempfile
import threading
from typing import Iterable, Iterator, Optional

import numpy as np
from pydub import AudioSegment

logger = logging.getLogger(__name__)

# What a job gets when nobody chose a level (auto-approval, clients without the control).
DEFAULT_BACKING_LEVEL = 0.7
MIN_BACKING_LEVEL = 0.0
MAX_BACKING_LEVEL = 1.5

# Sample rate the ratio fit decodes at: the fit is linear, so downmixing and resampling don't bias it.
_FIT_SAMPLE_RATE = 22050
# The fit reads audio this many samples at a time, so its memory doesn't grow with the length
# of the song. 32 KB of float32: it has to fit in a pipe buffer (64 KB on Linux), or stems
# decoded side by side take turns, each ffmpeg waiting on a full pipe, and the fit takes
# twice as long.
_FIT_CHUNK_SAMPLES = 1 << 13
_DECODE_TIMEOUT_SECONDS = 300
# Clean and backing count as collinear (nothing to tell them apart, no fit) when
# 1 - cos²(angle between them) is below this. Real stems are nowhere near it.
_COLLINEAR_TOLERANCE = 1e-9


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


def iter_mono_chunks(
    source, sample_rate: int = _FIT_SAMPLE_RATE, chunk_samples: int = _FIT_CHUNK_SAMPLES,
) -> Iterator[np.ndarray]:
    """Like ``decode_mono``, but yields the audio in float32 arrays of ``chunk_samples`` (the
    last one may be shorter), holding one chunk at a time. ffmpeg only decodes as fast as the
    chunks are consumed. Closing the generator early stops ffmpeg."""
    is_bytes = isinstance(source, (bytes, bytearray))
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", "pipe:0" if is_bytes else str(source),
        "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "pipe:1",
    ]
    chunk_bytes = chunk_samples * 4
    with tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if is_bytes else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=stderr,
        )

        def _feed():
            try:
                proc.stdin.write(source)
            except OSError:  # ffmpeg exited or was stopped before reading all its input
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=_feed, daemon=True) if is_bytes else None
        watchdog = threading.Timer(_DECODE_TIMEOUT_SECONDS, proc.kill)
        watchdog.daemon = True
        try:
            if feeder:
                feeder.start()
            watchdog.start()
            while True:
                data = proc.stdout.read(chunk_bytes)  # blocks until a full chunk or the end
                if not data:
                    break
                yield np.frombuffer(data[:len(data) - len(data) % 4], dtype=np.float32)
            returncode = proc.wait()
            if returncode != 0:  # negative: killed, by the watchdog when a decode takes too long
                stderr.seek(0)
                detail = stderr.read(2000).decode(errors="replace")[:500]
                raise RuntimeError(f"ffmpeg decode failed (exit {returncode}): {detail}")
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()
            if feeder and feeder.ident is not None:  # started
                feeder.join()


class MixFit:
    """Least squares for ``mix ≈ a*clean + b*backing`` from running sums.

    Two coefficients need only five dot products, so audio can be added a chunk at a time and
    the fit uses the same small amount of memory for any length of song.
    """

    def __init__(self):
        self.samples = 0
        self._cc = self._cb = self._bb = self._cm = self._bm = 0.0

    def add(self, mix: np.ndarray, clean: np.ndarray, backing: np.ndarray) -> None:
        """Add time-aligned samples (the shortest of the three decides how many are used)."""
        n = min(len(mix), len(clean), len(backing))
        if n == 0:
            return
        m, c, b = (np.asarray(x[:n], dtype=np.float64) for x in (mix, clean, backing))
        self.samples += n
        self._cc += float(np.dot(c, c))
        self._cb += float(np.dot(c, b))
        self._bb += float(np.dot(b, b))
        self._cm += float(np.dot(c, m))
        self._bm += float(np.dot(b, m))

    def coefficients(self) -> Optional[tuple]:
        """``(a, b)``, or None when there is nothing to fit: no audio, a silent clean or
        backing stem, or clean and backing that are the same signal up to a gain."""
        cc, cb, bb = self._cc, self._cb, self._bb
        if self.samples == 0 or not cc > 0 or not bb > 0:
            return None
        determinant = cc * bb - cb * cb
        if not np.isfinite(determinant) or determinant <= _COLLINEAR_TOLERANCE * cc * bb:
            return None
        a_coef = (self._cm * bb - self._bm * cb) / determinant
        b_coef = (self._bm * cc - self._cm * cb) / determinant
        if not (np.isfinite(a_coef) and np.isfinite(b_coef)):
            return None
        return float(a_coef), float(b_coef)


def fit_mix_coefficients(mix: np.ndarray, clean: np.ndarray, backing: np.ndarray) -> Optional[tuple]:
    """Least-squares ``(a, b)`` for ``mix ≈ a*clean + b*backing``, or None when there is nothing
    to fit (empty audio, silent clean or backing stem, clean and backing collinear)."""
    n = min(len(mix), len(clean), len(backing))
    fit = MixFit()
    for start in range(0, n, _FIT_CHUNK_SAMPLES):
        stop = min(n, start + _FIT_CHUNK_SAMPLES)
        fit.add(mix[start:stop], clean[start:stop], backing[start:stop])
    return fit.coefficients()


def fit_mix_coefficients_from_chunks(
    mix_chunks: Iterable[np.ndarray], clean_chunks: Iterable[np.ndarray], backing_chunks: Iterable[np.ndarray],
) -> Optional[tuple]:
    """``fit_mix_coefficients`` for audio that arrives in chunks (``iter_mono_chunks``).

    The three streams must be cut the same way: equal-sized chunks, apart from each one's last.
    Stops at the end of the shortest stream and closes all three.
    """
    streams = (mix_chunks, clean_chunks, backing_chunks)
    fit = MixFit()
    try:
        for mix, clean, backing in zip(*streams):
            fit.add(mix, clean, backing)
    finally:
        for stream in streams:
            close = getattr(stream, "close", None)
            if close:
                close()
    return fit.coefficients()


def ratio_from_coefficients(coefficients: Optional[tuple]) -> Optional[float]:
    """b/a: the backing level of the natural mix relative to the stored clean instrumental.
    None when the fit is meaningless (no fit, no clean component, or a non-positive
    coefficient)."""
    if not coefficients or coefficients[0] <= 0 or coefficients[1] <= 0:
        return None
    return coefficients[1] / coefficients[0]


def fit_backing_ratio(mix: np.ndarray, clean: np.ndarray, backing: np.ndarray) -> Optional[float]:
    """``ratio_from_coefficients`` of ``fit_mix_coefficients``."""
    return ratio_from_coefficients(fit_mix_coefficients(mix, clean, backing))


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
