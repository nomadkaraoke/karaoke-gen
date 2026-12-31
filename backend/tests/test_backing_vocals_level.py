"""The reviewer-chosen backing vocals level: saving it, the natural ratio, and the final mix."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi import HTTPException

from backend.services import backing_mix_service as svc

STEMS = {
    "instrumental_clean": "jobs/j/stems/instrumental_clean.flac",
    "instrumental_with_backing": "jobs/j/stems/instrumental_with_backing.flac",
    "backing_vocals": "jobs/j/stems/backing_vocals.flac",
}
REDUCED = {
    "instrumental_reduced_backing": "jobs/j/stems/instrumental_reduced_backing.flac",
    "backing_vocals_reduced": "jobs/j/stems/backing_vocals_reduced.flac",
}


def _job(stems=STEMS, **state):
    from backend.models.job import JobStatus

    return SimpleNamespace(
        job_id="j", status=JobStatus.IN_REVIEW, file_urls={"stems": dict(stems)}, state_data=dict(state),
        existing_instrumental_gcs_path=None, input_media_gcs_path=None,
    )


# ---- which level gets saved ---------------------------------------------------

@pytest.mark.parametrize("selection,requested,expected", [
    ("with_backing", None, 0.7),
    ("reduced_backing", None, 0.7),
    ("with_backing", 1.2, 1.2),
    ("with_backing", 4, 1.5),
    ("with_backing", 0, 0.0),
    ("clean", 0.5, None),
    ("custom", None, None),
    (None, None, None),
])
def test_level_for_selection(selection, requested, expected):
    assert svc.backing_level_for_selection(selection, requested) == expected


def test_save_selection_level_clears_it_for_other_selections():
    jm = MagicMock()
    svc.save_selection_level(jm, "j", "clean", 0.9)
    jm.update_state_data.assert_called_once_with("j", "backing_vocals_level", None)


# ---- natural ratio --------------------------------------------------------------

def _fake_audio(ratios):
    """Decoded review audio where each mix = clean + ratio * backing."""
    rng = np.random.default_rng(1)
    clean, backing, reduced = (rng.normal(0, 0.1, 22050) for _ in range(3))
    return {
        STEMS["instrumental_clean"]: clean,
        STEMS["backing_vocals"]: backing,
        STEMS["instrumental_with_backing"]: 0.4 * (clean + ratios["with_backing"] * backing),
        REDUCED["backing_vocals_reduced"]: reduced,
        REDUCED["instrumental_reduced_backing"]: 0.4 * (clean + ratios["reduced_backing"] * reduced),
    }


def _patch_decoding(audio):
    transcoding = MagicMock()
    transcoding.get_review_audio_bytes.side_effect = lambda path: (path, "audio/ogg")
    return (
        patch("backend.services.audio_transcoding_service.AudioTranscodingService", return_value=transcoding),
        patch.object(svc, "iter_mono_chunks", side_effect=lambda path: _chunks(audio[path])),
    )


def _chunks(samples, size=5000):
    for start in range(0, len(samples), size):
        yield samples[start:start + size]


def test_ratios_are_fitted_per_version_and_cached():
    job, jm = _job({**STEMS, **REDUCED}), MagicMock()
    a, b = _patch_decoding(_fake_audio({"with_backing": 1.6, "reduced_backing": 1.3}))
    with a, b:
        ratios = svc.get_backing_ratios(job, MagicMock(), jm)
    assert ratios == pytest.approx({"with_backing": 1.6, "reduced_backing": 1.3})
    jm.update_state_data.assert_any_call("j", "backing_mix_ratios.with_backing", pytest.approx(1.6))
    jm.update_state_data.assert_any_call("j", "backing_mix_ratios.reduced_backing", pytest.approx(1.3))


def test_cached_ratios_are_not_refitted():
    job = _job(backing_mix_ratios={"with_backing": 1.1})
    with patch.object(svc, "iter_mono_chunks") as decode:
        assert svc.get_backing_ratios(job) == {"with_backing": 1.1}
    decode.assert_not_called()
    assert svc.sources_to_fit(job) == []
    assert svc.sources_to_fit(_job({**STEMS, **REDUCED})) == ["with_backing", "reduced_backing"]


def test_fit_decodes_in_chunks_and_never_whole_files():
    """The whole-file decode of up to five stems at once is what ran instances out of memory."""
    job = _job({**STEMS, **REDUCED})
    a, b = _patch_decoding(_fake_audio({"with_backing": 1.6, "reduced_backing": 1.3}))
    with a, b as chunked, patch.object(svc, "decode_mono") as whole:
        svc.get_backing_ratios(job, MagicMock(), None)
    whole.assert_not_called()
    assert chunked.call_count == 5  # each stem once: clean, and a mix and a backing stem per version


def test_one_job_is_fitted_at_a_time():
    """Review pages opening together must not stack their decodes on one instance."""
    import threading
    import time

    from itertools import groupby

    audio = _fake_audio({"with_backing": 1.6, "reduced_backing": 1.3})
    fetched, results = [], []  # list.append is atomic

    def fetch(path):  # paths are jobs/<job id>/stems/...
        fetched.append(path.split("/")[1])
        time.sleep(0.02)
        return path, "audio/ogg"

    def run(job_id):
        job = _job({key: path.replace("jobs/j/", f"jobs/{job_id}/") for key, path in {**STEMS, **REDUCED}.items()})
        job.job_id = job_id
        results.append(svc.get_backing_ratios(job, MagicMock(), None))

    transcoding = MagicMock()
    transcoding.get_review_audio_bytes.side_effect = fetch
    decode = lambda path: _chunks(audio["jobs/j/" + path.split("/", 2)[2]])  # noqa: E731
    with patch("backend.services.audio_transcoding_service.AudioTranscodingService", return_value=transcoding), \
            patch.object(svc, "iter_mono_chunks", side_effect=decode):
        threads = [threading.Thread(target=run, args=(f"j{i}",)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    assert len(results) == 4
    assert all(r == pytest.approx({"with_backing": 1.6, "reduced_backing": 1.3}) for r in results)
    # Each job's five stems are fetched in one unbroken run: no other job started in between.
    assert len(fetched) == 20 and len([job_id for job_id, _ in groupby(fetched)]) == 4


def test_no_ratio_without_the_mixed_stem():
    stems = {k: v for k, v in STEMS.items() if k != "instrumental_with_backing"}
    assert svc.get_backing_ratios(_job(stems)) == {}


# ---- building the levelled instrumental --------------------------------------------

def _build(job, ratios, level=0.7, source="with_backing"):
    editor, storage, jm = MagicMock(), MagicMock(), MagicMock()
    with patch.object(svc, "get_backing_ratios", **ratios), \
            patch("karaoke_gen.instrumental_review.AudioEditor", return_value=editor), \
            patch("backend.services.audio_transcoding_service.AudioTranscodingService"):
        built = svc.build_levelled_instrumental(job, source, level, [], storage, jm)
    return built, editor, storage, jm


def test_build_mixes_at_level_times_ratio_and_stores_the_custom_stem():
    built, editor, storage, jm = _build(_job(), {"return_value": {"with_backing": 1.5}})
    assert editor.create_custom_instrumental.call_args.kwargs["backing_gain"] == pytest.approx(1.05)
    assert [c.args[0] for c in storage.download_file.call_args_list] == [
        STEMS["instrumental_clean"], STEMS["backing_vocals"]]
    storage.upload_file.assert_called_once()
    assert storage.upload_file.call_args.args[1] == "jobs/j/stems/custom_instrumental.flac"
    jm.update_file_url.assert_called_once_with("j", "stems", "custom_instrumental", built["gcs_path"])


@pytest.mark.parametrize("ratios", [{"return_value": {}}, {"side_effect": RuntimeError("decode")}])
def test_build_falls_back_to_one_to_one_when_there_is_no_ratio(ratios):
    built, editor, _, _ = _build(_job(), ratios, level=0.5)
    assert built["ratio"] == 1.0
    assert editor.create_custom_instrumental.call_args.kwargs["backing_gain"] == pytest.approx(0.5)


# ---- before the final encode -------------------------------------------------------

@pytest.mark.parametrize("state,builds", [
    ({"instrumental_selection": "with_backing", "backing_vocals_level": 0.7}, True),
    ({"instrumental_selection": "reduced_backing", "backing_vocals_level": 1.3}, True),
    ({"instrumental_selection": "with_backing", "backing_vocals_level": 1.0}, False),  # the stem as is
    ({"instrumental_selection": "with_backing"}, False),  # approved before levels existed
    ({"instrumental_selection": "clean", "backing_vocals_level": 0.7}, False),
    ({"instrumental_selection": "custom", "backing_vocals_level": 0.7}, False),  # already mixed
])
def test_materialize(state, builds):
    jm = MagicMock()
    jm.get_job.return_value = _job(**state)
    with patch.object(svc, "build_levelled_instrumental", return_value={"ratio": 1.4, "gcs_path": "p"}) as build:
        assert svc.materialize_backing_level("j", jm, MagicMock()) is builds
    assert build.called is builds
    if builds:
        source, level = state["instrumental_selection"], state["backing_vocals_level"]
        assert build.call_args.args[1:4] == (source, level, [])
        jm.update_state_data.assert_any_call(
            "j", "backing_vocals_mix", {"source": source, "level": level, "ratio": 1.4, "generated": True})
        jm.update_state_data.assert_called_with("j", "instrumental_selection", "custom")


def test_video_worker_keeps_going_when_the_mix_fails():
    from backend.workers.video_worker import _apply_backing_level

    job, jm, log = _job(), MagicMock(), MagicMock()
    with patch("backend.services.backing_mix_service.materialize_backing_level", side_effect=RuntimeError("boom")):
        assert _apply_backing_level("j", job, jm, MagicMock(), log) is job
    log.warning.assert_called_once()


def test_video_worker_uses_the_refreshed_job_after_mixing():
    from backend.workers.video_worker import _apply_backing_level

    jm, fresh = MagicMock(), _job(instrumental_selection="custom")
    jm.get_job.return_value = fresh
    with patch("backend.services.backing_mix_service.materialize_backing_level", return_value=True):
        assert _apply_backing_level("j", _job(), jm, MagicMock(), MagicMock()) is fresh


# ---- review completion -----------------------------------------------------------------

def _complete(body):
    from backend.api.routes.review import _save_review_completion

    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"):
        jm.return_value.get_job.return_value = _job()
        _save_review_completion("j", body)
    return jm.return_value


def test_complete_saves_the_chosen_level():
    jm = _complete({"instrumental_selection": "with_backing", "backing_vocals_level": 0.45})
    jm.update_state_data.assert_any_call("j", "backing_vocals_level", 0.45)


def test_complete_without_a_level_saves_the_default():
    jm = _complete({"instrumental_selection": "with_backing"})
    jm.update_state_data.assert_any_call("j", "backing_vocals_level", 0.7)


@pytest.mark.parametrize("bad", ["loud", True, -0.1, 1.6])
def test_complete_rejects_a_bad_level(bad):
    with pytest.raises(HTTPException) as err:
        _complete({"instrumental_selection": "with_backing", "backing_vocals_level": bad})
    assert err.value.status_code == 400


def test_complete_does_not_store_the_level_with_the_corrections():
    from backend.api.routes.review import _save_review_completion

    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService") as st:
        jm.return_value.get_job.return_value = _job()
        _save_review_completion("j", {"instrumental_selection": "with_backing", "backing_vocals_level": 0.5,
                                      "corrections": [], "corrected_segments": []})
    saved = st.return_value.upload_json.call_args.args[1]
    assert "backing_vocals_level" not in saved


# ---- review API ----------------------------------------------------------------------

def test_backing_mix_endpoint():
    from backend.api.routes.review import get_backing_mix

    job = _job({**STEMS, **REDUCED}, backing_vocals_level=0.55)
    request = MagicMock(base_url="http://test/")
    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"), \
            patch("backend.api.routes.review._dev_audio_proxy_enabled", return_value=False), \
            patch.object(svc, "get_backing_ratios", return_value={"with_backing": 1.2, "reduced_backing": 1.1}):
        jm.return_value.get_job.return_value = job
        body = asyncio.run(get_backing_mix("j", request, ("t", "u")))
    assert body["default_level"] == 0.7 and body["max_level"] == 1.5 and body["saved_level"] == 0.55
    assert body["sources"] == {
        "with_backing": {"ratio": 1.2, "backing_audio_url": "/api/review/j/instrumental-audio/backing_vocals"},
        "reduced_backing": {"ratio": 1.1, "backing_audio_url": "/api/review/j/instrumental-audio/backing_vocals_reduced"},
    }


def test_backing_mix_endpoint_fits_one_job_at_a_time():
    """Cold requests queue on the event loop; each re-reads the job once it's its turn."""
    import time

    from backend.api.routes import review

    running, most = [0], []

    def slow_fit(job, storage, job_manager):
        running[0] += 1
        most.append(running[0])
        time.sleep(0.05)
        running[0] -= 1
        return {"with_backing": 1.2}

    async def burst():
        with patch.object(review, "_backing_fit_semaphore", asyncio.Semaphore(1)):
            return await asyncio.gather(*(
                review.get_backing_mix("j", MagicMock(base_url="http://test/"), ("t", "u")) for _ in range(4)))

    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"), \
            patch("backend.api.routes.review._dev_audio_proxy_enabled", return_value=False), \
            patch.object(svc, "get_backing_ratios", side_effect=slow_fit):
        jm.return_value.get_job.return_value = _job({**STEMS, **REDUCED})
        bodies = asyncio.run(burst())
    assert max(most) == 1 and len(most) == 4
    assert all(body["sources"]["with_backing"]["ratio"] == 1.2 for body in bodies)
    assert jm.return_value.get_job.call_count == 8  # once to look, once more after waiting


def test_backing_mix_endpoint_skips_the_queue_when_ratios_are_cached():
    from backend.api.routes import review

    job = _job({**STEMS}, backing_mix_ratios={"with_backing": 1.4})
    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"), \
            patch("backend.api.routes.review._dev_audio_proxy_enabled", return_value=False), \
            patch.object(review, "_backing_fit_semaphore") as semaphore:
        jm.return_value.get_job.return_value = job
        body = asyncio.run(review.get_backing_mix("j", MagicMock(base_url="http://test/"), ("t", "u")))
    assert body["sources"]["with_backing"]["ratio"] == 1.4
    semaphore.__aenter__.assert_not_called()
    assert jm.return_value.get_job.call_count == 1


def test_backing_mix_endpoint_survives_a_failed_fit():
    from backend.api.routes.review import get_backing_mix

    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"), \
            patch.object(svc, "get_backing_ratios", side_effect=RuntimeError("no ffmpeg")):
        jm.return_value.get_job.return_value = _job()
        body = asyncio.run(get_backing_mix("j", MagicMock(), ("t", "u")))
    assert body["sources"] == {} and body["saved_level"] is None


def test_audio_proxy_serves_backing_only_stems():
    from backend.api.routes.review import _PROXY_AUDIO_STEMS

    assert _PROXY_AUDIO_STEMS["backing_vocals"] == "backing_vocals"
    assert _PROXY_AUDIO_STEMS["backing_vocals_reduced"] == "backing_vocals_reduced"
    assert _PROXY_AUDIO_STEMS["with_backing"] == "instrumental_with_backing"


# ---- review fixes: generated mixes, stale ratios, no 1:1 at render -------------------

def test_render_never_mixes_one_to_one_without_a_ratio():
    jm = MagicMock()
    jm.get_job.return_value = _job(instrumental_selection="with_backing", backing_vocals_level=0.7)
    with patch.object(svc, "get_backing_ratios", return_value={}), \
            patch("karaoke_gen.instrumental_review.AudioEditor") as editor:
        with pytest.raises(RuntimeError):
            svc.materialize_backing_level("j", jm, MagicMock())
    editor.assert_not_called()
    assert not any(c.args[1] == "instrumental_selection" for c in jm.update_state_data.call_args_list)


def test_materialized_mix_is_marked_generated():
    jm = MagicMock()
    jm.get_job.return_value = _job(instrumental_selection="with_backing", backing_vocals_level=0.7)
    with patch.object(svc, "build_levelled_instrumental", return_value={"ratio": 1.1, "gcs_path": "p"}):
        svc.materialize_backing_level("j", jm, MagicMock())
    record = next(c.args[2] for c in jm.update_state_data.call_args_list if c.args[1] == "backing_vocals_mix")
    assert record["generated"] is True


@pytest.mark.parametrize("state,expected", [
    ({"backing_vocals_mix": {"source": "with_backing", "generated": True}}, False),  # pipeline's own mix
    ({"backing_vocals_mix": {"source": "with_backing", "mute_regions": 2}}, True),  # reviewer's edit
    ({}, True),  # uploaded
])
def test_has_custom_instrumental_ignores_generated_mixes(state, expected):
    from backend.services.auto_approval.instrumental import has_custom_instrumental

    job = _job({**STEMS, "custom_instrumental": "jobs/j/stems/custom_instrumental.flac"}, **state)
    assert has_custom_instrumental(job) is expected


def test_user_supplied_instrumental_always_counts():
    from backend.services.auto_approval.instrumental import has_custom_instrumental

    job = _job(backing_vocals_mix={"generated": True})
    job.existing_instrumental_gcs_path = "uploads/j/audio/existing_instrumental.flac"
    assert has_custom_instrumental(job)


@pytest.mark.parametrize("state,expected", [
    ({"instrumental_selection": "reduced_backing"}, "reduced_backing"),
    ({"instrumental_selection": "custom", "backing_vocals_mix": {"source": "reduced_backing"}}, "reduced_backing"),
    ({"instrumental_selection": "custom"}, None),
    ({"instrumental_selection": "clean", "backing_vocals_mix": {"source": "with_backing"}}, None),
    (None, None),
])
def test_backing_source_of(state, expected):
    assert svc.backing_source_of(state) == expected


def test_new_stems_drop_a_generated_mix_and_restore_the_selection():
    jm = MagicMock()
    job = _job(
        {**STEMS, "custom_instrumental": "c"}, instrumental_selection="custom", backing_vocals_level=0.6,
        backing_mix_ratios={"with_backing": 1.1}, backing_vocals_mix={"source": "reduced_backing", "generated": True},
    )
    svc.forget_mix_for_new_stems(job, jm)
    _, update = jm.update_job.call_args.args
    assert list(update) == ["file_urls.stems.custom_instrumental"]
    jm.delete_state_data_keys.assert_called_once_with("j", ["backing_mix_ratios", "backing_vocals_mix"])
    jm.update_state_data.assert_called_once_with("j", "instrumental_selection", "reduced_backing")


def test_new_stems_keep_a_persons_custom_instrumental():
    jm = MagicMock()
    job = _job({**STEMS, "custom_instrumental": "c"}, instrumental_selection="custom",
               backing_mix_ratios={"with_backing": 1.1}, backing_vocals_mix={"source": "with_backing", "mute_regions": 1})
    svc.forget_mix_for_new_stems(job, jm)
    jm.update_job.assert_not_called()
    jm.update_state_data.assert_not_called()
    jm.delete_state_data_keys.assert_called_once_with("j", ["backing_mix_ratios"])


def test_new_stems_with_nothing_cached_write_nothing():
    jm = MagicMock()
    svc.forget_mix_for_new_stems(_job(), jm)
    assert not jm.method_calls


def test_audio_worker_forgets_the_mix_before_uploading_new_stems():
    from backend.workers.audio_worker import upload_separation_results

    jm = MagicMock()
    jm.get_job.return_value = _job(backing_mix_ratios={"with_backing": 1.1})
    asyncio.run(upload_separation_results("j", {}, MagicMock(), jm))
    jm.delete_state_data_keys.assert_any_call("j", ["backing_mix_ratios"])


def test_encoder_prefers_the_stored_custom_instrumental(tmp_path):
    from backend.services.gce_encoding.main import resolve_instrumental

    (tmp_path / "uploads").mkdir()
    (tmp_path / "stems").mkdir()
    (tmp_path / "uploads" / "custom_instrumental_source.flac").write_bytes(b"u")
    (tmp_path / "stems" / "custom_instrumental.flac").write_bytes(b"m")
    found = resolve_instrumental(tmp_path, {"instrumental_selection": "custom"})
    assert found == tmp_path / "stems" / "custom_instrumental.flac"


# ---- measuring the level in the final mix (ops + E2E) ----------------------------------

def _measure(state, stems, audio, ratios):
    job = _job(stems, **state)
    storage = MagicMock()
    storage.download_bytes.side_effect = lambda path: path  # decode_mono is patched to look the path up
    with patch.object(svc, "decode_mono", side_effect=lambda path: audio[path]), \
            patch.object(svc, "get_backing_ratios", return_value=ratios):
        return svc.measure_backing_level(job, storage), storage


CUSTOM = "jobs/j/stems/custom_instrumental.flac"
MIXED_STATE = {"instrumental_selection": "custom", "backing_vocals_level": 0.5,
               "backing_vocals_mix": {"source": "with_backing", "level": 0.5, "generated": True}}


def _stems_audio(mixed):
    rng = np.random.default_rng(3)
    clean, backing = rng.normal(0, 0.1, 22050), rng.normal(0, 0.1, 22050)
    return clean, backing, {STEMS["instrumental_clean"]: clean, STEMS["backing_vocals"]: backing,
                            CUSTOM: mixed(clean, backing)}


def test_measure_finds_the_level_in_the_mix_from_the_stored_flacs():
    _, _, audio = _stems_audio(lambda c, b: 0.6 * (c + 0.5 * 1.2 * b))  # level 0.5 at ratio 1.2, normalized
    out, storage = _measure(MIXED_STATE, {**STEMS, "custom_instrumental": CUSTOM}, audio, {"with_backing": 1.2})
    assert out["source"] == "with_backing" and out["natural_ratio"] == 1.2 and not out["fit_failed"]
    assert out["measured_level"] == pytest.approx(0.5, abs=1e-3)
    assert {c.args[0] for c in storage.download_bytes.call_args_list} == {
        CUSTOM, STEMS["instrumental_clean"], STEMS["backing_vocals"]}


def test_measure_reports_a_mix_without_backing_as_zero():
    _, _, audio = _stems_audio(lambda c, b: 0.9 * c)
    out, _ = _measure(MIXED_STATE, {**STEMS, "custom_instrumental": CUSTOM}, audio, {"with_backing": 1.2})
    assert out["measured_level"] == 0.0 and not out["fit_failed"]


def test_measure_reports_a_failed_fit_separately():
    _, _, audio = _stems_audio(lambda c, b: -0.5 * c + 0.3 * b)  # doesn't follow the clean stem
    out, _ = _measure(MIXED_STATE, {**STEMS, "custom_instrumental": CUSTOM}, audio, {"with_backing": 1.2})
    assert out["measured_level"] is None and out["fit_failed"]


@pytest.mark.parametrize("state", [
    {"instrumental_selection": "clean"},
    {"instrumental_selection": "with_backing", "backing_vocals_level": 1.0},  # stem used as it is
    # A record left over from an earlier custom mix, but the reviewer went back to the plain stem.
    {"instrumental_selection": "with_backing", "backing_vocals_level": 1.0,
     "backing_vocals_mix": {"source": "with_backing", "level": 0.7, "mute_regions": 1}},
])
def test_measure_reports_nothing_unless_the_mix_is_used(state):
    out, storage = _measure(state, {**STEMS, "custom_instrumental": CUSTOM}, {}, {"with_backing": 1.2})
    assert out["measured_level"] is None and out["natural_ratio"] is None
    storage.download_bytes.assert_not_called()


def test_admin_backing_mix_check_endpoint():
    from backend.api.routes.admin import check_backing_mix

    with patch("backend.api.routes.admin.JobManager") as jm, \
            patch.object(svc, "measure_backing_level", return_value={"measured_level": 0.5}) as measure:
        jm.return_value.get_job.return_value = _job()
        assert asyncio.run(check_backing_mix("j", ("admin", None, 0))) == {"measured_level": 0.5}
        measure.assert_called_once()
        jm.return_value.get_job.return_value = None
        with pytest.raises(HTTPException) as err:
            asyncio.run(check_backing_mix("j", ("admin", None, 0)))
        assert err.value.status_code == 404


def test_fake_video_worker_runs_the_real_mix():
    from backend.services.fake_workers import pipeline

    with patch.object(pipeline, "_begin", return_value=MagicMock(step_delay_seconds=0, youtube_url_enabled=False)), \
            patch.object(pipeline, "JobManager") as jm, patch.object(pipeline, "StorageService"), \
            patch.object(pipeline, "_media_for", return_value=MagicMock()), \
            patch.object(svc, "materialize_backing_level", side_effect=RuntimeError("boom")) as mat:
        jm.return_value.get_job.return_value = _job()
        try:
            asyncio.run(pipeline.run_video("j"))
        except Exception:  # noqa: BLE001 - uploads of the mocked media may fail; only the mix call matters
            pass
    mat.assert_called_once()
