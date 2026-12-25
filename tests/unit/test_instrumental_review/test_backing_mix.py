"""Backing-vocals level maths: the natural-ratio fit and the float mix."""
import numpy as np
import pytest
from pydub import AudioSegment

from karaoke_gen.instrumental_review.backing_mix import (
    DEFAULT_BACKING_LEVEL,
    MAX_BACKING_LEVEL,
    clamp_backing_level,
    fit_backing_ratio,
    mix_backing,
)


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
