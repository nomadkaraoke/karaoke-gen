"""Second pass over the backing vocals: what counts as "removed something", and the step
that produces the reduced version."""
import logging
import os
from unittest.mock import patch

import pytest
from pydub import AudioSegment
from pydub.generators import Sine

from karaoke_gen.audio_processor import SECOND_PASS_MODEL, AudioProcessor
from karaoke_gen.instrumental_review.second_pass import MIN_REMOVED_SECONDS, compare_second_pass


def _tone(path, seconds, total=20, gain=-20, freq=440):
    """``seconds`` of tone at ``gain`` dB, then silence up to ``total`` seconds."""
    audio = AudioSegment.silent(duration=total * 1000, frame_rate=44100)
    if seconds:
        audio = audio.overlay(Sine(freq).to_audio_segment(duration=int(seconds * 1000)).apply_gain(gain))
    audio.export(str(path), format="flac")
    return str(path)


def test_removed_layer_audible_long_enough_counts(tmp_path):
    result = compare_second_pass(
        _tone(tmp_path / "b.flac", 15), _tone(tmp_path / "r.flac", MIN_REMOVED_SECONDS + 1), _tone(tmp_path / "k.flac", 9)
    )
    assert result.removed_something is True
    assert result.removed_audible_seconds == pytest.approx(MIN_REMOVED_SECONDS + 1, abs=0.2)
    assert result.kept_audible_seconds == pytest.approx(9, abs=0.2)
    assert result.to_dict()["removed_something"] is True


@pytest.mark.parametrize("seconds,gain", [(0, -20), (MIN_REMOVED_SECONDS - 1, -20), (15, -60)])
def test_silent_brief_or_inaudible_removal_does_not_count(tmp_path, seconds, gain):
    result = compare_second_pass(
        _tone(tmp_path / "b.flac", 15), _tone(tmp_path / "r.flac", seconds, gain=gain), _tone(tmp_path / "k.flac", 15)
    )
    assert result.removed_something is False


@pytest.mark.parametrize("backing,removed,needs_review", [
    (16, 13, True),    # 81% gone
    (16, 8, False),    # half gone: offered, but no forced review
    (4, 4, False),     # everything gone, but under MIN_REMOVED_SECONDS
])
def test_review_is_forced_only_when_most_of_the_backing_went(tmp_path, backing, removed, needs_review):
    result = compare_second_pass(
        _tone(tmp_path / "b.flac", backing), _tone(tmp_path / "r.flac", removed), _tone(tmp_path / "k.flac", 1)
    )
    assert result.needs_review is needs_review
    assert result.removed_something is (removed >= MIN_REMOVED_SECONDS)


def test_silent_backing_does_not_divide_by_zero(tmp_path):
    silent = _tone(tmp_path / "s.flac", 0)
    assert compare_second_pass(silent, silent, silent).needs_review is False


class FakeSeparator:
    """Writes the two stems the karaoke model would, without a model."""

    removed_seconds = 10
    loaded = []

    def __init__(self, **kwargs):
        self.out = kwargs["output_dir"]

    def load_model(self, name):
        FakeSeparator.loaded.append(name)

    def separate(self, path, names):
        _tone(os.path.join(self.out, f"{names['Vocals']}.flac"), self.removed_seconds)
        _tone(os.path.join(self.out, f"{names['Instrumental']}.flac"), 5)
        return list(names.values())


@pytest.fixture
def processor():
    FakeSeparator.loaded = []
    FakeSeparator.removed_seconds = 10
    return AudioProcessor(
        logger=logging.getLogger("test"), log_level=logging.DEBUG, log_formatter=None,
        model_file_dir="/models", lossless_output_format="FLAC", clean_instrumental_model="x",
        backing_vocals_models=[], other_stems_models=[],
        ffmpeg_base_command="ffmpeg -hide_banner -loglevel error -nostdin -y",
    )


def _stems(tmp_path, backing_seconds=15):
    return {
        "clean_instrumental": {"instrumental": _tone(tmp_path / "clean.flac", 20, freq=220, gain=-12)},
        "backing_vocals": {"karaoke": {"backing_vocals": _tone(tmp_path / "backing.flac", backing_seconds)}},
    }


class TestSecondPassStep:
    def test_adds_a_reduced_version_when_something_was_removed(self, processor, tmp_path):
        result = _stems(tmp_path)
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            processor._second_pass(result, "A - T", str(tmp_path))
        reduced = result["reduced_backing"]
        assert FakeSeparator.loaded == [SECOND_PASS_MODEL]
        assert reduced["comparison"]["removed_something"] is True
        assert os.path.exists(reduced["backing_vocals"]) and os.path.exists(reduced["instrumental"])
        # Distinct from the first-pass mix, so neither overwrites the other.
        assert "second pass" in os.path.basename(reduced["instrumental"])

    def test_no_reduced_version_when_nothing_was_removed(self, processor, tmp_path):
        FakeSeparator.removed_seconds = 0
        result = _stems(tmp_path)
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            processor._second_pass(result, "A - T", str(tmp_path))
        assert set(result["reduced_backing"]) == {"comparison"}

    def test_skips_the_model_when_there_is_almost_no_backing(self, processor, tmp_path):
        result = _stems(tmp_path, backing_seconds=1)
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            processor._second_pass(result, "A - T", str(tmp_path))
        assert FakeSeparator.loaded == [] and "reduced_backing" not in result

    def test_failure_keeps_the_separation(self, processor, tmp_path):
        result = _stems(tmp_path)
        before = dict(result)
        with patch("karaoke_gen.audio_processor._separator_cls", side_effect=RuntimeError("CUDA out of memory")):
            processor._second_pass(result, "A - T", str(tmp_path))
        assert result == before

    def test_reduced_mix_is_normalized_like_the_others(self, processor, tmp_path):
        result = _stems(tmp_path)
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            processor._second_pass(result, "A - T", str(tmp_path))
        processor._normalize_audio_files(result, "A - T", str(tmp_path))
        assert AudioSegment.from_file(result["reduced_backing"]["instrumental"]).max_dBFS == pytest.approx(0, abs=0.2)


class TestSecondPassRequired:
    """Re-creating purged stems for a video that uses the reduced version."""

    @pytest.mark.parametrize("removed,backing_seconds", [(0, 15), (10, 1)])
    def test_always_produces_the_reduced_version(self, processor, tmp_path, removed, backing_seconds):
        FakeSeparator.removed_seconds = removed
        processor.second_pass_required = True
        result = _stems(tmp_path, backing_seconds)
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            processor._second_pass(result, "A - T", str(tmp_path))
        assert os.path.exists(result["reduced_backing"]["instrumental"])

    def test_failed_mix_is_an_error_not_a_missing_file(self, processor, tmp_path):
        processor.second_pass_required = True
        processor.ffmpeg_base_command = "false"
        with patch("karaoke_gen.audio_processor._separator_cls", return_value=FakeSeparator):
            with pytest.raises(RuntimeError, match="Mixing"):
                processor._second_pass(_stems(tmp_path), "A - T", str(tmp_path))

    def test_failure_is_raised_so_the_restore_retries(self, processor, tmp_path):
        processor.second_pass_required = True
        with patch("karaoke_gen.audio_processor._separator_cls", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                processor._second_pass(_stems(tmp_path), "A - T", str(tmp_path))
        with pytest.raises(RuntimeError, match="missing"):
            processor._second_pass({"clean_instrumental": {}, "backing_vocals": {}}, "A - T", str(tmp_path))


def test_second_pass_model_is_in_the_baked_karaoke_preset():
    """The GPU image only contains the preset models; anything else would download per job."""
    import importlib.resources as resources
    import json

    with resources.files("audio_separator").joinpath("ensemble_presets.json").open() as f:
        assert SECOND_PASS_MODEL in json.load(f)["presets"]["karaoke"]["models"]
