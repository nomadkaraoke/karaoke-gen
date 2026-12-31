"""Backing-vocals level maths: the natural-ratio fit and the float mix."""
import io
import shutil
import subprocess
import tracemalloc
import wave

import numpy as np
import pytest
from pydub import AudioSegment

from karaoke_gen.instrumental_review import backing_mix
from karaoke_gen.instrumental_review.backing_mix import (
    DEFAULT_BACKING_LEVEL,
    MAX_BACKING_LEVEL,
    MixFit,
    clamp_backing_level,
    decode_mono,
    fit_backing_ratio,
    fit_many_from_chunks,
    fit_mix_coefficients,
    fit_mix_coefficients_from_chunks,
    iter_mono_chunks,
    mix_backing,
)

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _signals(n=44100):
    rng = np.random.default_rng(0)
    return rng.normal(0, 0.2, n), rng.normal(0, 0.1, n)


def test_fit_recovers_the_ratio_of_a_normalized_mix():
    clean_raw, backing = _signals()
    mix = 0.5 * (clean_raw + backing)  # amix halves, then the mix is normalized
    mix /= np.max(np.abs(mix))
    clean = clean_raw * 1.8  # clean was normalized on its own
    assert fit_backing_ratio(mix, clean, backing) == pytest.approx(1.8, rel=1e-6)


def test_fit_is_none_without_backing_or_clean():
    clean, backing = _signals()
    assert fit_backing_ratio(clean, clean, np.zeros_like(backing)) is None
    assert fit_backing_ratio(backing, np.zeros_like(clean), backing) is None
    assert fit_backing_ratio(np.array([]), clean, backing) is None


def test_fit_uses_the_shortest_length():
    clean, backing = _signals()
    assert fit_backing_ratio(clean + 2 * backing, clean[:-100], backing) == pytest.approx(2.0, rel=1e-6)


# ---- the fit from running sums (constant memory) -------------------------------------

def _lstsq(mix, clean, backing):
    n = min(len(mix), len(clean), len(backing))
    m, c, b = (np.asarray(x[:n], dtype=np.float64) for x in (mix, clean, backing))
    return np.linalg.lstsq(np.column_stack([c, b]), m, rcond=None)[0]


@pytest.mark.parametrize("seed", range(5))
def test_fit_matches_lstsq_on_random_data(seed):
    rng = np.random.default_rng(seed)
    n = int(rng.integers(50_000, 200_000))
    clean = rng.normal(0, 0.2, n).astype(np.float32)
    # Backing that shares some of the clean signal, like real stems that bleed into each other.
    backing = (rng.normal(0, 0.1, n) + rng.uniform(0, 0.5) * clean).astype(np.float32)
    noise = rng.normal(0, 0.01, n)  # codec error: the mix is never an exact combination
    mix = (rng.uniform(0.2, 1) * clean + rng.uniform(0.2, 2) * backing + noise).astype(np.float32)
    assert fit_mix_coefficients(mix, clean, backing) == pytest.approx(tuple(_lstsq(mix, clean, backing)), rel=1e-9)


@pytest.mark.parametrize("n", [1, 999, 1000, 1001, 2000, 2007])
def test_fit_is_the_same_across_chunk_boundaries(monkeypatch, n):
    monkeypatch.setattr(backing_mix, "_FIT_CHUNK_SAMPLES", 1000)
    rng = np.random.default_rng(n)
    clean, backing = rng.normal(0, 0.2, n), rng.normal(0, 0.1, n)
    mix = 0.6 * clean + 0.9 * backing + rng.normal(0, 0.01, n)
    if n == 1:  # one sample can't tell two stems apart
        assert fit_mix_coefficients(mix, clean, backing) is None
        return
    assert fit_mix_coefficients(mix, clean, backing) == pytest.approx(tuple(_lstsq(mix, clean, backing)), rel=1e-9)


def test_fit_is_none_when_clean_and_backing_are_the_same_signal():
    clean, _ = _signals()
    assert fit_mix_coefficients(clean * 3, clean, clean * 0.5) is None
    assert fit_mix_coefficients(clean * 3, clean, -clean) is None
    assert fit_backing_ratio(clean * 3, clean, clean * 0.5) is None


def test_fit_still_works_for_strongly_correlated_stems():
    clean, other = _signals()
    backing = clean + 0.01 * other  # 99.99% the same signal, still two directions
    mix = 0.7 * clean + 0.4 * backing
    assert fit_mix_coefficients(mix, clean, backing) == pytest.approx((0.7, 0.4), rel=1e-6)


def test_fit_is_none_for_non_finite_audio():
    clean, backing = _signals(1000)
    broken = clean.copy()
    broken[10] = np.nan
    assert fit_mix_coefficients(clean + backing, broken, backing) is None


def test_fit_memory_does_not_grow_with_length():
    rng = np.random.default_rng(3)
    n = 3_000_000  # over two minutes at the fit's sample rate, 12 MB per float32 stem
    clean = rng.normal(0, 0.2, n).astype(np.float32)
    backing = rng.normal(0, 0.1, n).astype(np.float32)
    mix = clean + 1.5 * backing
    tracemalloc.start()
    try:
        coefficients = fit_mix_coefficients(mix, clean, backing)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert coefficients == pytest.approx((1.0, 1.5), rel=1e-5)
    # A few float64 chunks. The old lstsq fit copied everything several times (over 100 MB here).
    assert peak < 1_000_000


def test_mix_fit_accumulates_chunk_by_chunk():
    clean, backing = _signals(10_000)
    mix = 0.5 * clean + 0.8 * backing
    fit = MixFit()
    assert fit.coefficients() is None
    for start in range(0, 10_000, 3000):
        fit.add(mix[start:start + 3000], clean[start:start + 3000], backing[start:start + 3000])
    assert fit.samples == 10_000
    assert fit.coefficients() == pytest.approx((0.5, 0.8), rel=1e-9)


class _Stream:
    """Chunks of an array, like iter_mono_chunks, that records being closed."""

    def __init__(self, samples, size):
        self._chunks = iter([samples[i:i + size] for i in range(0, len(samples), size)])
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._chunks)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("lengths", [(5000, 5000, 5000), (5000, 4321, 5000), (3000, 5000, 4999), (5000, 5000, 1)])
def test_fit_from_chunks_stops_at_the_shortest_stream_and_closes_all(lengths):
    clean, backing = _signals(5000)
    mix = 0.5 * clean + 0.8 * backing + 0.01 * np.random.default_rng(9).normal(0, 1, 5000)
    arrays = [x[:n] for x, n in zip((mix, clean, backing), lengths)]
    streams = [_Stream(x, 1000) for x in arrays]
    got = fit_mix_coefficients_from_chunks(*streams)
    if min(lengths) == 1:  # one sample can't tell two stems apart
        assert got is None
    else:
        assert got == pytest.approx(tuple(_lstsq(*arrays)), rel=1e-9)
    assert all(stream.closed for stream in streams)


def test_several_fits_share_one_pass_over_the_clean_stem():
    rng = np.random.default_rng(11)
    clean, backing, reduced = (rng.normal(0, 0.1, 7300) for _ in range(3))
    arrays = {
        "clean": clean,
        "backing": backing,
        "mix": 0.5 * clean + 0.9 * backing + rng.normal(0, 0.01, 7300),
        "reduced": reduced[:4100],  # this version's stems are shorter: its fit stops early
        "reduced_mix": (0.5 * clean + 0.6 * reduced)[:4250],
    }
    streams = {key: _Stream(samples, 1000) for key, samples in arrays.items()}
    got = fit_many_from_chunks(streams, {
        "with_backing": ("mix", "clean", "backing"),
        "reduced_backing": ("reduced_mix", "clean", "reduced"),
    })
    assert got["with_backing"] == pytest.approx(
        tuple(_lstsq(arrays["mix"], clean, backing)), rel=1e-9)
    assert got["reduced_backing"] == pytest.approx(
        tuple(_lstsq(arrays["reduced_mix"], clean, arrays["reduced"])), rel=1e-9)
    assert all(stream.closed for stream in streams.values())


def test_a_fit_with_an_empty_stream_is_none_and_the_others_still_run():
    clean, backing = _signals(3000)
    streams = {"clean": _Stream(clean, 1000), "backing": _Stream(backing, 1000),
               "mix": _Stream(clean + 2 * backing, 1000), "empty": _Stream(np.array([]), 1000)}
    got = fit_many_from_chunks(streams, {"ok": ("mix", "clean", "backing"), "none": ("empty", "clean", "backing")})
    assert got["none"] is None
    assert got["ok"] == pytest.approx((1.0, 2.0), rel=1e-9)


def test_fit_from_chunks_closes_the_streams_when_one_fails():
    def failing():
        yield np.ones(10)
        raise RuntimeError("ffmpeg decode failed")

    others = [_Stream(np.ones(100), 10), _Stream(np.ones(100), 10)]
    with pytest.raises(RuntimeError):
        fit_mix_coefficients_from_chunks(failing(), *others)
    assert all(stream.closed for stream in others)


# ---- decoding in chunks -----------------------------------------------------------------

def _wav_bytes(samples, rate=22050):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(np.round(np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
    return out.getvalue()


def _tone(seconds=2.0, rate=22050):
    t = np.arange(int(seconds * rate)) / rate
    return 0.4 * np.sin(2 * np.pi * 330 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.7 * t))


@needs_ffmpeg
def test_chunked_decode_matches_the_whole_decode(tmp_path):
    data = _wav_bytes(_tone())
    whole = decode_mono(data)
    chunks = list(iter_mono_chunks(data, chunk_samples=5000))
    assert [len(c) for c in chunks[:-1]] == [5000] * (len(chunks) - 1) and 0 < len(chunks[-1]) <= 5000
    assert len(chunks) == -(-len(whole) // 5000)
    np.testing.assert_array_equal(np.concatenate(chunks), whole)
    # A file path decodes the same as its bytes.
    path = tmp_path / "tone.wav"
    path.write_bytes(data)
    np.testing.assert_array_equal(np.concatenate(list(iter_mono_chunks(path, chunk_samples=5000))), whole)


@needs_ffmpeg
def test_chunked_decode_feeds_the_fit():
    rng = np.random.default_rng(4)
    clean, backing = _tone(), 0.2 * rng.normal(0, 1, 44100).clip(-1, 1)
    mix = 0.5 * clean + 0.6 * backing
    coefficients = fit_mix_coefficients_from_chunks(
        *(iter_mono_chunks(_wav_bytes(x), chunk_samples=4096) for x in (mix, clean, backing)))
    assert coefficients == pytest.approx((0.5, 0.6), rel=1e-3)  # 16-bit rounding


@needs_ffmpeg
def test_chunked_decode_raises_on_undecodable_input():
    with pytest.raises(RuntimeError, match="ffmpeg decode failed"):
        list(iter_mono_chunks(b"this is not audio" * 100))


@pytest.fixture
def started(monkeypatch):
    """The ffmpeg processes the chunked decodes start."""
    processes = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        processes.append(real_popen(*args, **kwargs))
        return processes[-1]

    monkeypatch.setattr(backing_mix.subprocess, "Popen", popen)
    return processes


def _long_audio():
    # Far more audio than the pipe buffers hold, so ffmpeg can't finish until it is read.
    return _wav_bytes(np.tile(_tone(), 300))


@needs_ffmpeg
def test_closing_a_chunked_decode_early_stops_ffmpeg(started):
    stream = iter_mono_chunks(_long_audio(), chunk_samples=1000)
    assert len(next(stream)) == 1000
    assert started[0].poll() is None
    stream.close()
    assert started[0].poll() is not None
    assert list(stream) == []
    stream.close()  # closing twice is fine


@needs_ffmpeg
def test_chunked_decodes_start_together_and_stop_when_dropped(started):
    """Streams made together decode side by side; one that is never read doesn't leak ffmpeg."""
    import gc

    data = _long_audio()
    streams = [iter_mono_chunks(data, chunk_samples=1000) for _ in range(3)]
    assert len(started) == 3 and all(process.poll() is None for process in started)
    del streams
    gc.collect()
    assert all(process.poll() is not None for process in started)


def _segment(samples, width=2, rate=44100):
    scale = (1 << (8 * width - 1)) - 1
    dtype = {2: np.int16, 4: np.int32}[width]
    data = np.round(np.clip(samples, -1, 1) * scale).astype(dtype)
    return AudioSegment(data.tobytes(), frame_rate=rate, sample_width=width, channels=1)


@pytest.mark.parametrize("width", [2, 4])
def test_mix_applies_gain_and_peak_normalizes(width):
    t = np.arange(44100) / 44100
    clean = 0.4 * np.sin(2 * np.pi * 220 * t)
    backing = 0.4 * np.sin(2 * np.pi * 660 * t)
    out = mix_backing(_segment(clean, width), _segment(backing, width), 0.5)
    got = np.array(out.get_array_of_samples(), dtype=np.float64)
    expected = clean + 0.5 * backing
    assert out.sample_width == width and len(out) == 1000
    assert np.corrcoef(got, expected)[0, 1] > 0.9999
    assert out.max_dBFS == pytest.approx(0, abs=0.05)  # loud mixes don't clip, quiet ones are raised


def test_mix_never_clips_when_the_sum_exceeds_full_scale():
    t = np.arange(4410) / 44100
    loud = 0.9 * np.sin(2 * np.pi * 220 * t)
    out = mix_backing(_segment(loud), _segment(loud), 1.0)
    got = np.array(out.get_array_of_samples(), dtype=np.float64)
    assert np.corrcoef(got, loud)[0, 1] > 0.9999  # a clipped sum would distort the sine


def test_mix_matches_shorter_input_and_converts_format():
    clean = _segment(np.full(44100, 0.1))
    backing = AudioSegment.silent(duration=500, frame_rate=22050).set_channels(2)
    out = mix_backing(clean, backing, 1.0)
    assert len(out) == 500 and out.channels == 1 and out.frame_rate == 44100


def test_clamp():
    assert clamp_backing_level(-1) == 0.0
    assert clamp_backing_level(9) == MAX_BACKING_LEVEL
    assert clamp_backing_level(DEFAULT_BACKING_LEVEL) == DEFAULT_BACKING_LEVEL
