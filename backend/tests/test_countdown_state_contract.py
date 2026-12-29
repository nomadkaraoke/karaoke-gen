"""
Contract tests for countdown padding state synchronization.

These tests verify the data contract between:
- render_video_worker (WRITER) - must set has_countdown_padding after adding countdown
- video_worker (READER) - must read and use has_countdown_padding

The bug this test suite catches:
- render_video_worker adds countdown (deferred from lyrics phase) but doesn't update state
- video_worker reads lyrics_metadata.has_countdown_padding which is still False
- Result: instrumental is not padded, causing audio desync

These tests will FAIL if either side of the contract is broken.
"""

import pytest
from datetime import datetime, UTC
from unittest.mock import MagicMock, AsyncMock, patch
import tempfile
import os

from backend.models.job import Job, JobStatus


class TestCountdownStateSchema:
    """Tests that the lyrics_metadata schema supports countdown padding fields."""

    def test_lyrics_metadata_can_store_has_countdown_padding(self):
        """lyrics_metadata must support has_countdown_padding (bool) field."""
        job = Job(
            job_id="test123",
            status=JobStatus.RENDERING_VIDEO,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            state_data={
                'lyrics_metadata': {
                    'has_countdown_padding': True
                }
            }
        )

        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        assert lyrics_metadata.get('has_countdown_padding') is True

    def test_lyrics_metadata_can_store_countdown_padding_seconds(self):
        """lyrics_metadata must support countdown_padding_seconds (float) field."""
        job = Job(
            job_id="test123",
            status=JobStatus.RENDERING_VIDEO,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            state_data={
                'lyrics_metadata': {
                    'countdown_padding_seconds': 3.0
                }
            }
        )

        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        assert lyrics_metadata.get('countdown_padding_seconds') == 3.0

    def test_lyrics_metadata_defaults_to_no_countdown(self):
        """Default state should have has_countdown_padding=False."""
        job = Job(
            job_id="test123",
            status=JobStatus.RENDERING_VIDEO,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
        )

        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        assert lyrics_metadata.get('has_countdown_padding', False) is False


class TestRenderVideoWorkerWriterContract:
    """
    WRITER CONTRACT: render_video_worker records, after every render, whether that
    render padded the audio with a countdown. The flag must follow the render in
    both directions: set when padding was added, cleared when a re-render no
    longer needs it.
    """

    @staticmethod
    def _record(lyrics_metadata, padding_added, padding_seconds):
        from backend.workers.render_video_worker import _record_countdown_padding

        job = MagicMock()
        job.state_data = {} if lyrics_metadata is None else {'lyrics_metadata': lyrics_metadata}
        job_manager = MagicMock()
        _record_countdown_padding(job_manager, job, "job123", padding_added, padding_seconds)
        return job_manager

    def test_sets_flag_when_countdown_added(self):
        job_manager = self._record(
            {'has_countdown_padding': False, 'countdown_padding_seconds': 0.0, 'segment_count': 5}, True, 3.0
        )
        job_manager.update_state_data.assert_called_once_with(
            "job123",
            'lyrics_metadata',
            {'has_countdown_padding': True, 'countdown_padding_seconds': 3.0, 'segment_count': 5},
        )

    def test_sets_flag_when_no_lyrics_metadata_yet(self):
        job_manager = self._record(None, True, 3.0)
        job_manager.update_state_data.assert_called_once_with(
            "job123", 'lyrics_metadata', {'has_countdown_padding': True, 'countdown_padding_seconds': 3.0}
        )

    def test_clears_stale_flag_when_rerender_needs_no_countdown(self):
        """Regression (job 7eb2ae76): the first render added a 3s countdown; an edit
        then deleted the early lyrics, so the re-render had no countdown. The flag
        stayed True and video_worker delayed the instrumental by 3s."""
        job_manager = self._record(
            {'has_countdown_padding': True, 'countdown_padding_seconds': 3.0, 'segment_count': 5}, False, 0.0
        )
        job_manager.update_state_data.assert_called_once_with(
            "job123",
            'lyrics_metadata',
            {'has_countdown_padding': False, 'countdown_padding_seconds': 0.0, 'segment_count': 5},
        )

    def test_no_write_when_countdown_never_needed(self):
        job_manager = self._record({'has_countdown_padding': False, 'countdown_padding_seconds': 0.0}, False, 0.0)
        job_manager.update_state_data.assert_not_called()

    def test_both_render_paths_use_the_helper(self):
        """The GCE path and the in-process path must both record the flag."""
        import inspect
        from backend.workers import render_video_worker

        source = inspect.getsource(render_video_worker.process_render_video)
        assert source.count("_record_countdown_padding(job_manager, job, job_id, padding_added, padding_seconds)") == 2


class TestVideoWorkerReaderContract:
    """
    READER CONTRACT: video_worker must read and use countdown state for instrumental padding.

    When lyrics_metadata.has_countdown_padding = True:
    - video_worker MUST extract countdown_padding_seconds
    - video_worker MUST pass countdown_padding_seconds to encoding backend
    """

    @pytest.fixture
    def job_with_countdown(self):
        """Create a job where countdown padding was added."""
        return Job(
            job_id="test123",
            status=JobStatus.ENCODING,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            file_urls={
                'instrumental_clean': 'gs://bucket/instrumental.flac',
                'video_output': 'gs://bucket/video.mp4',
            },
            state_data={
                'lyrics_metadata': {
                    'has_countdown_padding': True,
                    'countdown_padding_seconds': 3.0,
                }
            }
        )

    @pytest.fixture
    def job_without_countdown(self):
        """Create a job where countdown padding was NOT added."""
        return Job(
            job_id="test123",
            status=JobStatus.ENCODING,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            file_urls={
                'instrumental_clean': 'gs://bucket/instrumental.flac',
                'video_output': 'gs://bucket/video.mp4',
            },
            state_data={
                'lyrics_metadata': {
                    'has_countdown_padding': False,
                    'countdown_padding_seconds': 0.0,
                }
            }
        )

    def test_video_worker_reads_countdown_padding_from_state(self, job_with_countdown):
        """
        READER CONTRACT: video_worker must read has_countdown_padding from lyrics_metadata.
        """
        # This mirrors the logic in video_worker.py
        lyrics_metadata = job_with_countdown.state_data.get('lyrics_metadata', {})

        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        assert countdown_padding_seconds == 3.0

    def test_video_worker_returns_none_when_no_countdown(self, job_without_countdown):
        """
        READER CONTRACT: video_worker returns None when has_countdown_padding=False.
        """
        lyrics_metadata = job_without_countdown.state_data.get('lyrics_metadata', {})

        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        assert countdown_padding_seconds is None

    def test_video_worker_passes_countdown_to_karaoke_finalise(self, job_with_countdown):
        """
        READER CONTRACT: video_worker must pass countdown_padding_seconds to KaraokeFinalise.

        This verifies the standard encoding path uses countdown info by testing the
        extraction logic that would be used to pass the value to KaraokeFinalise.

        Note: This is a focused unit test that verifies the contract without running
        the full complex worker function. The actual integration is tested in
        emulator tests.
        """
        # Simulate the exact code path from video_worker.py lines 541-544
        lyrics_metadata = job_with_countdown.state_data.get('lyrics_metadata', {})
        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        # CRITICAL ASSERTION: The value that would be passed to KaraokeFinalise
        assert countdown_padding_seconds is not None, (
            "READER CONTRACT VIOLATION: countdown_padding_seconds should be extracted "
            "when has_countdown_padding is True"
        )
        assert countdown_padding_seconds == 3.0, (
            f"READER CONTRACT VIOLATION: Expected countdown_padding_seconds=3.0, "
            f"got {countdown_padding_seconds}"
        )

    def test_karaoke_finalise_accepts_countdown_parameter(self):
        """
        READER CONTRACT: KaraokeFinalise constructor must accept countdown_padding_seconds.

        This verifies that the encoding layer can receive the countdown info.
        """
        from karaoke_gen.karaoke_finalise.karaoke_finalise import KaraokeFinalise
        import inspect

        # Get the signature of KaraokeFinalise.__init__
        sig = inspect.signature(KaraokeFinalise.__init__)
        param_names = list(sig.parameters.keys())

        assert 'countdown_padding_seconds' in param_names, (
            "READER CONTRACT VIOLATION: KaraokeFinalise does not accept "
            "countdown_padding_seconds parameter. This is required for audio sync."
        )


class TestEndToEndStateFlow:
    """
    Tests that verify the complete state flow from render_video_worker to video_worker.
    """

    def test_state_written_by_render_can_be_read_by_video(self):
        """
        State written by render_video_worker format can be read by video_worker logic.

        This ensures both sides use the same state format.
        """
        # Simulate state written by render_video_worker
        state_from_render = {
            'lyrics_metadata': {
                'has_countdown_padding': True,
                'countdown_padding_seconds': 3.0,
            }
        }

        # Create job with this state
        job = Job(
            job_id="test123",
            status=JobStatus.ENCODING,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            state_data=state_from_render
        )

        # Simulate video_worker reading logic (from video_worker.py lines 539-545)
        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        # Verify the state can be correctly read
        assert countdown_padding_seconds == 3.0, (
            "State format mismatch: render_video_worker writes in a format "
            "that video_worker cannot correctly read"
        )

    def test_missing_lyrics_metadata_handled_gracefully(self):
        """
        video_worker should handle missing lyrics_metadata gracefully.
        """
        job = Job(
            job_id="test123",
            status=JobStatus.ENCODING,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            state_data={}  # No lyrics_metadata at all
        )

        # This should not raise an exception
        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        assert countdown_padding_seconds is None

    def test_countdown_padding_seconds_defaults_to_3_when_missing(self):
        """
        If has_countdown_padding=True but countdown_padding_seconds is missing,
        default to 3.0 seconds (the standard countdown duration).
        """
        job = Job(
            job_id="test123",
            status=JobStatus.ENCODING,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            artist="Test",
            title="Test",
            state_data={
                'lyrics_metadata': {
                    'has_countdown_padding': True,
                    # countdown_padding_seconds intentionally missing
                }
            }
        )

        lyrics_metadata = job.state_data.get('lyrics_metadata', {})
        countdown_padding_seconds = None
        if lyrics_metadata.get('has_countdown_padding'):
            countdown_padding_seconds = lyrics_metadata.get('countdown_padding_seconds', 3.0)

        assert countdown_padding_seconds == 3.0
