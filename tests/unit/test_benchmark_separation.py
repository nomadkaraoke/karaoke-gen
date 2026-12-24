"""The GPU image benchmark must score clicks where RoFormer chunks actually join."""
import numpy as np
import soundfile as sf

from backend.scripts.benchmark_separation import chunk_layouts, click_scores, join_positions, model_files

SR = 44100


def _config(path, hop, dim_t):
    path.write_text(
        f"model:\n  stft_hop_length: {hop}\n  freqs: !!python/tuple [1, 2]\ninference:\n  dim_t: {dim_t}\n"
    )


def _tone(seconds=60):
    return (0.3 * np.sin(np.arange(SR * seconds) * 2 * np.pi * 220 / SR)).astype("float32")


def test_chunk_layouts_come_from_model_configs(tmp_path):
    _config(tmp_path / "a.yaml", 441, 1101)
    (tmp_path / "other.yaml").write_text("audio:\n  chunk_size: 1\n")
    (tmp_path / "a.ckpt").write_bytes(b"")
    assert chunk_layouts(str(tmp_path), 2) == [(485100, 242550)]


def test_join_positions_include_steps_ends_and_tail():
    assert join_positions(25, [(10, 5)]) == [0, 5, 10, 15, 20]
    assert join_positions(23, [(10, 5)]) == [0, 5, 10, 13, 15, 20]
    assert join_positions(6, [(10, 5)]) == [0]


def test_click_off_the_whole_second_is_found(tmp_path):
    layouts = [(749259, 374629)]  # joins every ~8.495 s
    clean, clicked = tmp_path / "clean.flac", tmp_path / "clicked.flac"
    audio = _tone()
    sf.write(clean, audio, SR)
    audio[374629:] += 0.02
    sf.write(clicked, audio, SR)
    assert click_scores(str(clean), layouts)["over_2"] == {}
    assert list(click_scores(str(clicked), layouts)["over_2"]) == [8.49]


def test_opposite_jumps_in_left_and_right_do_not_cancel(tmp_path):
    path = tmp_path / "stereo.flac"
    audio = np.stack([_tone(), _tone()], axis=1)
    audio[374629:] += [0.02, -0.02]
    sf.write(path, audio, SR)
    assert list(click_scores(str(path), [(749259, 374629)])["over_2"]) == [8.49]


def test_model_replaced_under_the_same_name_is_detected(tmp_path):
    model = tmp_path / "m.ckpt"
    model.write_bytes(b"old")
    before = model_files(str(tmp_path))
    model.write_bytes(b"new model")
    assert {f[0] for f in model_files(str(tmp_path)) - before} == {"m.ckpt"}
