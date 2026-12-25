"""The reduced backing vocals (second separation pass) from upload to encode."""
import asyncio
import inspect
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.models.requests import CompleteReviewRequest, CreateCustomInstrumentalRequest, InstrumentalSelection
from backend.services.auto_approval.instrumental import auto_approval_summary, resolve_auto_instrumental
from backend.services.auto_approval.models import BackingVerdict
from backend.services.auto_approval.scorer import score_backing
from backend.services.gce_encoding.main import resolve_instrumental
from backend.utils.instrumental_stems import local_suffix_for_selection, stem_key_for_selection

STEMS = {
    "instrumental_clean": "jobs/j/stems/instrumental_clean.flac",
    "instrumental_with_backing": "jobs/j/stems/instrumental_with_backing.flac",
    "backing_vocals": "jobs/j/stems/backing_vocals.flac",
}
REDUCED = {
    "instrumental_reduced_backing": "jobs/j/stems/instrumental_reduced_backing.flac",
    "backing_vocals_reduced": "jobs/j/stems/backing_vocals_reduced.flac",
}


def _job(stems, **state):
    return SimpleNamespace(
        job_id="j", file_urls={"stems": dict(stems)}, state_data=state, processing_metadata={},
        existing_instrumental_gcs_path=None, input_media_gcs_path=None, backing_preference="auto", review_mode="auto",
    )


# ---- encoder ----------------------------------------------------------------

@pytest.mark.parametrize("selection,expected", [
    ("clean", "instrumental_clean.flac"),
    ("with_backing", "instrumental_with_backing.flac"),
    ("reduced_backing", "instrumental_reduced_backing.flac"),
])
def test_encoder_picks_exactly_the_selected_stem(tmp_path, selection, expected):
    for path in {**STEMS, **REDUCED}.values():
        (tmp_path / path.rsplit("/", 1)[1]).write_bytes(b"x")
    assert resolve_instrumental(tmp_path, {"instrumental_selection": selection}).name == expected


def test_encoder_never_swaps_versions_when_one_is_missing(tmp_path):
    (tmp_path / "instrumental_reduced_backing.flac").write_bytes(b"x")
    assert resolve_instrumental(tmp_path, {"instrumental_selection": "with_backing"}) is None
    (tmp_path / "instrumental_reduced_backing.flac").rename(tmp_path / "instrumental_with_backing.flac")
    assert resolve_instrumental(tmp_path, {"instrumental_selection": "reduced_backing"}) is None


def test_encoder_finds_the_local_working_copy(tmp_path):
    name = f"A - T (Instrumental {local_suffix_for_selection('reduced_backing')}).flac"
    (tmp_path / name).write_bytes(b"x")
    assert resolve_instrumental(tmp_path, {"instrumental_selection": "reduced_backing"}).name == name


def test_encoder_rejects_a_selection_it_does_not_know(tmp_path):
    (tmp_path / "instrumental_clean.flac").write_bytes(b"x")
    assert resolve_instrumental(tmp_path, {"instrumental_selection": "something_newer"}) is None


def test_cdg_regeneration_uses_the_selected_stem():
    from scripts.regenerate_cdg import get_instrumental_gcs_key, get_instrumental_suffix

    assert get_instrumental_gcs_key("reduced_backing") == "instrumental_reduced_backing"
    assert get_instrumental_gcs_key("custom") == "custom_instrumental"
    assert [get_instrumental_suffix(s) for s in ("clean", "with_backing", "custom")] == ["Clean", "Backing", "Custom"]
    with pytest.raises(ValueError):
        get_instrumental_gcs_key("nonsense")


# ---- upload -----------------------------------------------------------------

def _upload(tmp_path, reduced, existing_stems=None):
    from backend.workers.audio_worker import upload_separation_results

    files = {k: str(tmp_path / f"{k}.flac") for k in ("clean", "mix", "kept", "reduced_mix")}
    for path in files.values():
        open(path, "wb").close()
    result = {
        "clean_instrumental": {"instrumental": files["clean"]},
        "combined_instrumentals": {"karaoke": files["mix"]},
    }
    if reduced == "changed":
        result["reduced_backing"] = {
            "backing_vocals": files["kept"], "instrumental": files["reduced_mix"],
            "comparison": {"removed_something": True},
        }
    elif reduced == "unchanged":
        result["reduced_backing"] = {"comparison": {"removed_something": False}}
    jm, storage = MagicMock(), MagicMock()
    jm.get_job.return_value = _job(existing_stems or {})
    storage.upload_file.side_effect = lambda local, path: path
    asyncio.run(upload_separation_results("j", result, storage, jm))
    urls = {c.args[2]: c.args[3] for c in jm.update_file_url.call_args_list}
    state = {c.args[1]: c.args[2] for c in jm.update_state_data.call_args_list}
    return urls, state


def test_upload_registers_the_reduced_version(tmp_path):
    urls, state = _upload(tmp_path, "changed")
    assert {k: urls[k] for k in REDUCED} == REDUCED
    assert state["second_pass"] == {"removed_something": True}
    assert set(state["instrumental_options"]) == {"clean", "with_backing", "reduced_backing"}


@pytest.mark.parametrize("reduced", ["unchanged", None])
def test_reseparation_drops_a_stale_reduced_version(tmp_path, reduced):
    urls, state = _upload(tmp_path, reduced, existing_stems=REDUCED)
    assert {k: urls[k] for k in REDUCED} == dict.fromkeys(REDUCED)
    assert "reduced_backing" not in state["instrumental_options"]
    assert (state["second_pass"] or {}).get("removed_something") in (None, False)


# ---- review decision --------------------------------------------------------

KEEP_ANALYSIS = {
    "has_audible_content": True, "audible_percentage": 40.0, "recommended_selection": "with_backing",
    "audible_segments": [{"avg_amplitude_db": -20, "peak_amplitude_db": -10}],
    "stem_comparison": {
        "coverage_ratio": 0.4, "corr_backing_vocals": 0.3, "lead_overlap_fraction": 0.6,
        "backing_audible_fraction": 0.4, "lead_audible_fraction": 0.7, "backing_median_db": -25.0, "lead_median_db": -15.0,
    },
}


def test_losing_most_of_the_backing_needs_a_human():
    assert score_backing(KEEP_ANALYSIS).verdict is BackingVerdict.WITH_BACKING
    result = score_backing({**KEEP_ANALYSIS, "second_pass": {
        "removed_something": True, "needs_review": True, "removed_audible_seconds": 42.0, "removed_fraction": 0.8}})
    assert result.verdict is BackingVerdict.REVIEW and result.non_subjective is False
    assert "42s (80%)" in result.reasons[0]


@pytest.mark.parametrize("second_pass", [
    None, {}, {"removed_something": False, "removed_audible_seconds": 1.0},
    {"removed_something": True, "needs_review": False, "removed_audible_seconds": 30.0, "removed_fraction": 0.4},
])
def test_smaller_changes_keep_the_automatic_decision(second_pass):
    result = score_backing({**KEEP_ANALYSIS, "second_pass": second_pass})
    assert result.verdict is BackingVerdict.WITH_BACKING and result.non_subjective is True


def test_always_clean_preference_still_skips_the_choice():
    job = _job({**STEMS, **REDUCED})
    job.backing_preference = "clean"
    job.processing_metadata = {"auto_approval": {"backing": {"verdict": "review", "non_subjective": False},
                                                "backing_analysis_available": True}}
    settings = SimpleNamespace(auto_approval_backing_keep_enabled=True, auto_approval_timing_gate_enabled=True)
    assert resolve_auto_instrumental(job, settings) == "clean"
    job.backing_preference = "auto"
    assert auto_approval_summary(job, settings)["backing"]["confident"] is False


def test_analysis_carries_the_second_pass(tmp_path):
    from backend.workers.screens_worker import _analyze_backing_vocals

    segment = SimpleNamespace(start_seconds=1.0, end_seconds=2.0, duration_seconds=1.0, avg_amplitude_db=-20, peak_amplitude_db=-10)
    result = MagicMock(has_audible_content=True, total_duration_seconds=60.0, audible_segments=[segment], segment_count=1,
                       total_audible_duration_seconds=1.0, audible_percentage=30.0, silence_threshold_db=-40.0)
    result.recommended_selection.value = "with_backing"
    service = MagicMock()
    service.analyze_and_generate_waveform.return_value = (result, "w.png", None)
    service.analyze_backing_vocals.return_value = result
    jm = MagicMock()
    jm.get_job.return_value = _job({**STEMS, **REDUCED}, second_pass={"removed_something": True, "removed_audible_seconds": 9.0})
    with patch("backend.services.audio_analysis_service.AudioAnalysisService", return_value=service):
        asyncio.run(_analyze_backing_vocals("j", jm, MagicMock(), MagicMock()))
        stored = {c.args[1]: c.args[2] for c in jm.update_state_data.call_args_list}["backing_vocals_analysis"]
        assert stored["second_pass"]["removed_something"] is True
        assert stored["second_pass"]["audible_segments"][0]["start_seconds"] == 1.0
        assert "analysis_error" not in stored

        # A failure analysing only the reduced stem must not lose the main analysis.
        service.analyze_backing_vocals.side_effect = RuntimeError("decode failed")
        asyncio.run(_analyze_backing_vocals("j", jm, MagicMock(), MagicMock()))
    stored = jm.update_state_data.call_args_list[-1].args[2]
    assert stored["second_pass"]["removed_something"] is True and "analysis_error" not in stored


# ---- review API -------------------------------------------------------------

def test_option_offered_only_when_the_stem_exists():
    from backend.api.routes.review import _build_instrumental_options

    with patch("backend.api.routes.review._dev_audio_proxy_enabled", return_value=False):
        without = asyncio.run(_build_instrumental_options(_job(STEMS), MagicMock()))
        with_it = asyncio.run(_build_instrumental_options(_job({**STEMS, **REDUCED}), MagicMock()))
    assert [o["id"] for o in without] == ["clean", "with_backing"]
    assert [o["id"] for o in with_it] == ["clean", "with_backing", "reduced_backing"]
    assert with_it[2]["audio_url"] == "/api/review/j/instrumental-audio/reduced_backing"


@pytest.mark.parametrize("stems,ok", [({**STEMS, **REDUCED}, True), (STEMS, False)])
def test_completing_with_reduced_backing_requires_the_stem(stems, ok):
    from backend.api.routes.review import _save_review_completion
    from backend.models.job import JobStatus

    job = _job(stems)
    job.status = JobStatus.IN_REVIEW
    with patch("backend.api.routes.review.JobManager") as jm, patch("backend.api.routes.review.StorageService"):
        jm.return_value.get_job.return_value = job
        if ok:
            assert _save_review_completion("j", {"instrumental_selection": "reduced_backing"}) == "reduced_backing"
        else:
            with pytest.raises(HTTPException) as err:
                _save_review_completion("j", {"instrumental_selection": "reduced_backing"})
            assert err.value.status_code == 400


def _waveform(stems, source):
    from backend.api.routes.review import get_waveform_data

    analysis = MagicMock()
    analysis.get_review_waveform.return_value = ([0.5], 10.0)
    job = _job(stems)
    job.input_media_gcs_path = "jobs/j/input.flac"
    with patch("backend.api.routes.review.JobManager") as jm, \
            patch("backend.services.audio_analysis_service.AudioAnalysisService", return_value=analysis), \
            patch("backend.services.audio_transcoding_service.AudioTranscodingService"):
        jm.return_value.get_job.return_value = job
        asyncio.run(get_waveform_data("j", num_points=600, source=source, auth_info=("a", "full")))
    return analysis.get_review_waveform.call_args[0][0]


def test_waveform_source_selects_the_version():
    assert _waveform({**STEMS, **REDUCED}, "reduced_backing") == REDUCED["backing_vocals_reduced"]
    assert _waveform({**STEMS, **REDUCED}, "with_backing") == STEMS["backing_vocals"]


@pytest.mark.parametrize("source", ["reduced_backing", "nonsense"])
def test_waveform_never_shows_another_track_for_a_missing_version(source):
    with pytest.raises(HTTPException) as err:
        _waveform(STEMS, source)
    assert err.value.status_code == 404


def test_the_two_waveforms_do_not_share_a_cache_file():
    from backend.services.audio_analysis_service import AudioAnalysisService as Svc

    full = Svc.review_waveform_cache_path("j", 1000, STEMS["backing_vocals"])
    assert full == Svc.review_waveform_cache_path("j", 1000)  # existing caches stay valid
    assert full != Svc.review_waveform_cache_path("j", 1000, REDUCED["backing_vocals_reduced"])


# ---- requests and shared helpers --------------------------------------------

def test_request_models_accept_the_new_selection():
    assert InstrumentalSelection(selection="reduced_backing").selection == "reduced_backing"
    assert CompleteReviewRequest(instrumental_selection="reduced_backing").instrumental_selection == "reduced_backing"
    region = [{"start_seconds": 1, "end_seconds": 2}]
    assert CreateCustomInstrumentalRequest(mute_regions=region).backing_source == "with_backing"
    with pytest.raises(ValidationError):
        CreateCustomInstrumentalRequest(mute_regions=region, backing_source="clean")


def test_muted_regions_apply_to_the_version_they_were_marked_on():
    from backend.api.routes import jobs as jobs_module
    from backend.models.job import JobStatus

    job = _job({**STEMS, **REDUCED})
    job.status = JobStatus.IN_REVIEW
    editor = MagicMock()
    storage = MagicMock()
    transcoding = MagicMock(get_review_audio_url_async=AsyncMock(return_value="u"))
    request = CreateCustomInstrumentalRequest(
        mute_regions=[{"start_seconds": 1, "end_seconds": 2}], backing_source="reduced_backing")
    with patch.object(jobs_module, "job_manager") as jm, patch.object(jobs_module, "_check_job_ownership", return_value=True), \
            patch.object(jobs_module, "StorageService", return_value=storage), \
            patch.object(jobs_module, "get_locale_from_request", return_value="en"), \
            patch("backend.services.backing_mix_service.get_backing_ratios", return_value={"reduced_backing": 1.1}), \
            patch("karaoke_gen.instrumental_review.AudioEditor", return_value=editor), \
            patch("backend.services.audio_transcoding_service.AudioTranscodingService", return_value=transcoding):
        jm.get_job.return_value = job
        asyncio.run(jobs_module.create_custom_instrumental("j", request, MagicMock(), MagicMock()))
    downloaded = [c.args[0] for c in storage.download_file.call_args_list]
    assert downloaded == [STEMS["instrumental_clean"], REDUCED["backing_vocals_reduced"]]
    assert editor.create_custom_instrumental.call_args.kwargs["backing_gain"] == pytest.approx(0.7 * 1.1)


def test_stem_key_lookup():
    assert stem_key_for_selection("reduced_backing") == "instrumental_reduced_backing"
    assert stem_key_for_selection("custom") is None and stem_key_for_selection(None) is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_fake_workers_can_produce_two_versions():
    from backend.services.fake_workers.config import FakeConfig
    from backend.services.fake_workers.media import get_media

    FakeConfig(backing_vocals="two_versions").validate()
    media = get_media(6, "two_versions")
    assert media.backing_vocals_reduced and media.instrumental_reduced_backing
    assert get_media(6, "audible").backing_vocals_reduced is None


@pytest.mark.parametrize("selection,stems,status", [
    ("reduced_backing", STEMS, 400),
    ("reduced_backing", {**STEMS, **REDUCED}, 200),
    ("clean", STEMS, 200),
])
def test_finalise_only_selection_is_saved_only_when_available(selection, stems, status):
    from backend.api.routes import jobs as jobs_module
    from backend.models.job import JobStatus
    from backend.services.job_manager import JobManager

    job = _job(stems)
    job.status = JobStatus.AWAITING_INSTRUMENTAL_SELECTION
    manager = MagicMock(spec=JobManager)
    manager.get_job.return_value = job
    with patch.object(jobs_module, "job_manager", manager), patch.object(jobs_module, "_check_job_ownership", return_value=True), \
            patch.object(jobs_module, "get_locale_from_request", return_value="en"):
        call = jobs_module.select_instrumental
        args = {"job_id": "j", "selection": InstrumentalSelection(selection=selection), "request": MagicMock(),
                "background_tasks": MagicMock(), "auth_result": MagicMock()}
        args = {k: v for k, v in args.items() if k in inspect.signature(call).parameters}
        run = (lambda: asyncio.run(call(**args))) if inspect.iscoroutinefunction(call) else (lambda: call(**args))
        if status == 200:
            assert run()["selection"] == selection
            manager.update_state_data.assert_any_call("j", "instrumental_selection", selection)
            level = 0.7 if selection == "reduced_backing" else None
            manager.update_state_data.assert_any_call("j", "backing_vocals_level", level)
        else:
            with pytest.raises(HTTPException) as err:
                run()
            assert err.value.status_code == status
            manager.update_state_data.assert_not_called()


def test_reseparation_clears_cached_waveforms(tmp_path):
    from backend.workers.audio_worker import upload_separation_results

    storage, jm = MagicMock(), MagicMock()
    jm.get_job.return_value = _job({})
    storage.delete_file.side_effect = [RuntimeError("503"), True, True, True]  # best-effort
    asyncio.run(upload_separation_results("j", {}, storage, jm))
    assert storage.delete_file.call_count == 4
