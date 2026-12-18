"""Renaming a finished track that has a countdown intro must reopen review.

A finished render leaves ``lyrics_metadata.has_countdown_padding`` set, so the
screens re-run after an edit used to move the job to APPLYING_PADDING (a no-op
step). The auto-approval scorer only accepts GENERATING_SCREENS, returned
"wrong_status", and the job stayed at applying_padding forever (cbecbf6c,
2026-12-17).
"""
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.models.job import Job, JobStatus


@pytest.mark.asyncio
async def test_edited_countdown_track_reaches_review():
    from backend.workers import screens_worker as sw

    job = Job(
        job_id="j1", artist="A", title="Fixed Title", status=JobStatus.LYRICS_COMPLETE,
        created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
        state_data={
            "lyrics_complete": True, "audio_complete": True,
            "instrumental_selection": "with_backing",
            "lyrics_metadata": {"has_countdown_padding": True, "countdown_padding_seconds": 3.0},
        },
    )
    jm = MagicMock()
    jm.get_job.return_value = job

    def transition(job_id, new_status, **kwargs):
        job.status = new_status
        return True

    jm.transition_to_state.side_effect = transition
    style = MagicMock(include_title_screen=False, include_end_screen=False)

    # The scorer itself is real: its status check is what stranded the job.
    with patch.object(sw, "JobManager", return_value=jm), \
         patch("backend.services.job_manager.JobManager", return_value=jm), \
         patch.object(sw, "StorageService"), \
         patch.object(sw, "get_settings"), \
         patch.object(sw, "create_job_logger"), \
         patch.object(sw, "setup_job_logging"), \
         patch.object(sw, "ensure_job_inputs_persisted"), \
         patch.object(sw, "_validate_prerequisites", return_value=True), \
         patch("backend.services.stems_restore.maybe_start_stems_restore",
               AsyncMock(return_value="not_needed")), \
         patch.object(sw, "load_style_config", AsyncMock(return_value=style)), \
         patch.object(sw, "_create_video_generator"), \
         patch.object(sw, "_upload_screens", AsyncMock()), \
         patch.object(sw, "_transcode_review_audio", AsyncMock()), \
         patch("backend.services.auto_approval.pre_apply.ensure_and_pre_apply",
               AsyncMock(return_value={"reason": "corrections_updated_exists"})), \
         patch("backend.services.review_assets.prepare_review_assets", AsyncMock()):
        assert await sw.generate_screens("j1") is True, jm.mark_job_failed.call_args

    assert job.status == JobStatus.AWAITING_REVIEW
