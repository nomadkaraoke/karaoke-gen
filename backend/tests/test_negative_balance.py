"""New work is refused while a customer's credit balance is below zero.

A refund of credits that were already spent leaves the balance negative
(buy, spend, refund). Until it is bought back up, that customer can't create a
job, nor start one that is still waiting for its audio. A balance of exactly 0
behaves as before, bypassed jobs (admin / tenant / made-for-you) keep working,
and jobs already past the audio stage can be finished.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.api.dependencies import AuthResult, UserType, require_auth
from backend.exceptions import InsufficientCreditsError
from backend.main import app
from backend.models.job import Job, JobCreate, JobStatus
from backend.services.job_manager import JobManager

EMAIL = "buyer@example.com"
NEGATIVE = "negative_credit_balance"


def _auth(is_admin=False):
    return lambda: AuthResult(
        is_valid=True, user_type=UserType.ADMIN if is_admin else UserType.STRIPE,
        remaining_uses=999, message="ok",
        user_email="admin@nomadkaraoke.com" if is_admin else EMAIL, is_admin=is_admin,
    )


@pytest.fixture
def users():
    """UserService with a settable balance (users.check_credits.return_value)."""
    svc = MagicMock()
    svc.check_credits.return_value = -1
    svc.has_credits.side_effect = lambda e: svc.check_credits(e) > 0
    svc.deduct_credits.return_value = (True, 0, "ok")
    with patch("backend.services.user_service.get_user_service", return_value=svc), \
         patch("backend.api.routes.audio_search.get_user_service", return_value=svc):
        yield svc


@pytest.fixture
def client():
    app.dependency_overrides[require_auth] = _auth()
    yield TestClient(app)
    app.dependency_overrides.pop(require_auth, None)


def _assert_negative(resp, balance=-1):
    assert resp.status_code == 402, resp.text
    body = resp.json()
    assert body["error"] == NEGATIVE
    assert body["credits_available"] == balance
    assert body["credits_required"] == 1
    assert body["buy_url"]
    assert "refund" in body["detail"].lower() and str(balance) in body["detail"]


# ---------------------------------------------------------------- create_job


class TestCreateJob:
    @pytest.fixture
    def jm(self):
        with patch("backend.services.job_manager.FirestoreService"), \
             patch("backend.services.job_manager.StorageService"):
            yield JobManager()

    def _create(self, jm, is_admin=False, **over):
        fields = {"artist": "A", "title": "T", "theme_id": "nomad", "user_email": EMAIL, **over}
        return jm.create_job(JobCreate(**fields), is_admin=is_admin)

    def test_negative_balance_is_refused_with_its_own_code(self, jm, users):
        with pytest.raises(InsufficientCreditsError) as exc:
            self._create(jm)
        assert exc.value.error_code == NEGATIVE
        assert exc.value.credits_available == -1
        jm.firestore.create_job.assert_not_called()
        users.deduct_credits.assert_not_called()

    def test_zero_balance_keeps_the_out_of_credits_error(self, jm, users):
        users.check_credits.return_value = 0
        with pytest.raises(InsufficientCreditsError) as exc:
            self._create(jm)
        assert exc.value.error_code == "insufficient_credits"

    def test_refund_landing_between_check_and_deduct(self, jm, users):
        users.check_credits.return_value = 1
        users.deduct_credits.return_value = (False, -1, "Insufficient credits")
        with pytest.raises(InsufficientCreditsError) as exc:
            self._create(jm)
        assert exc.value.error_code == NEGATIVE
        jm.firestore.delete_job.assert_called_once()

    def test_admin_created_job_is_not_checked(self, jm, users):
        assert self._create(jm, is_admin=True).state_data["payment_bypassed"] is True

    def test_tenant_billed_job_is_not_checked(self, jm, users):
        with patch.object(JobManager, "_is_tenant_billed", return_value=True):
            assert self._create(jm, tenant_id="acme").state_data["payment_bypassed"] is True


# ------------------------------------------------------------------ HTTP shape


class TestErrorResponse:
    def _handle(self, exc, lang="en"):
        import asyncio

        from backend.main import insufficient_credits_exception_handler
        request = SimpleNamespace(headers={"accept-language": lang}, query_params={}, state=SimpleNamespace())
        return json.loads(asyncio.run(insufficient_credits_exception_handler(request, exc)).body)

    def test_out_of_credits_gets_a_code_and_keeps_its_fields(self):
        body = self._handle(InsufficientCreditsError("out", credits_available=0, credits_required=2))
        assert body["error"] == "insufficient_credits"
        assert body["credits_available"] == 0 and body["credits_required"] == 2
        assert body["detail"] == "Insufficient credits for this operation"

    @pytest.mark.parametrize("lang", ["es", "de"])
    def test_negative_balance_message_is_translated(self, lang):
        from backend.exceptions import NegativeBalanceError
        en = self._handle(NegativeBalanceError(-2))["detail"]
        other = self._handle(NegativeBalanceError(-2), lang)["detail"]
        assert "-2" in en and "-2" in other and en != other

    def test_search_before_creating(self, client, users):
        with patch("backend.api.routes.audio_search.get_audio_search_service") as search:
            resp = client.post("/api/audio-search/search-standalone", json={"artist": "A", "title": "T"})
        _assert_negative(resp)
        search.assert_not_called()

    def test_bulk_submit(self, client, users):
        with patch("backend.services.job_manager.JobManager") as jm:
            resp = client.post("/api/bulk/submit", json={"songs": [{"artist": "A", "title": "T"}]})
        _assert_negative(resp)
        jm.assert_not_called()


# ---------------------------------------- starting a job that awaits its audio


def _job(status, **over):
    job = Job(
        job_id="job1", status=status, progress=0, created_at="2026-12-25T00:00:00Z",
        updated_at="2026-12-25T00:00:00Z", artist="A", title="T", user_email=EMAIL,
        state_data={"credits_charged": 1, "audio_search_results": [{"title": "T", "duration": 200}]},
    )
    for key, value in over.items():
        setattr(job, key, value)
    return job


SELECTION = JobStatus.AWAITING_AUDIO_SELECTION
START_PATHS = [
    ("audio_search", "/api/audio-search/job1/select", {"selection_index": 0}, _job(SELECTION)),
    ("audio_search", "/api/audio-search/job1/provide-url", {"url": "https://youtu.be/abcdefghijk"}, _job(SELECTION)),
    ("audio_search", "/api/audio-search/job1/attach-upload-url", {"filename": "a.mp3"}, _job(SELECTION)),
    ("audio_search", "/api/audio-search/job1/attach-upload-complete", {}, _job(SELECTION)),
    ("file_upload", "/api/jobs/job1/uploads-complete", {"uploaded_files": ["audio"]}, _job(JobStatus.PENDING)),
    ("file_upload", "/api/jobs/job1/finalise-uploads-complete", {"uploaded_files": ["with_vocals"]},
     _job(JobStatus.PENDING, finalise_only=True)),
    ("jobs", "/api/jobs/job1/retry", {}, _job(JobStatus.FAILED, input_media_gcs_path="jobs/job1/input/a.flac")),
    ("jobs", "/api/jobs/job1/retry", {},
     _job(JobStatus.CANCELLED, audio_source_type="audio_search", source_name="RED", source_id="1")),
    ("jobs", "/api/jobs/job1/choose-different-audio", {},
     _job(JobStatus.FAILED, error_details={"stage": "audio_download"})),
]
PATH_IDS = ["select", "provide-url", "attach-upload-url", "attach-upload-complete", "uploads-complete",
            "finalise-uploads-complete", "retry-from-start", "retry-download", "choose-different-audio"]


class TestStartingAnExistingJob:
    @pytest.mark.parametrize("module,path,body,job", START_PATHS, ids=PATH_IDS)
    def test_negative_owner_is_refused_before_anything_changes(self, client, users, module, path, body, job):
        with patch(f"backend.api.routes.{module}.job_manager") as jm:
            jm.get_job.return_value = job
            resp = client.post(path, json=body)
        _assert_negative(resp)
        jm.update_job.assert_not_called()
        jm.transition_to_state.assert_not_called()
        users.deduct_credits.assert_not_called()

    def _select(self, client, job):
        worker = MagicMock(trigger_audio_download_worker=AsyncMock(return_value=True))
        info = {"selected_index": 0, "selected_title": "T", "selected_artist": "A", "selected_provider": "RED"}
        with patch("backend.api.routes.audio_search.job_manager") as jm, \
             patch("backend.api.routes.audio_search.get_audio_search_service"), \
             patch("backend.api.routes.audio_search._validate_and_prepare_selection", return_value=info), \
             patch("backend.api.routes.audio_search.get_worker_service", return_value=worker):
            jm.get_job.return_value = job
            return client.post("/api/audio-search/job1/select", json={"selection_index": 0})

    def test_zero_balance_can_still_select_audio_for_a_paid_job(self, client, users):
        users.check_credits.return_value = 0
        assert self._select(client, _job(SELECTION)).status_code == 200

    def test_bypassed_job_can_still_select_audio(self, client, users):
        job = _job(SELECTION, state_data={"credits_charged": 0, "payment_bypassed": True,
                                          "audio_search_results": [{"title": "T", "duration": 200}]})
        assert self._select(client, job).status_code == 200

    def test_admin_can_start_a_customers_job(self, client, users):
        app.dependency_overrides[require_auth] = _auth(is_admin=True)
        assert self._select(client, _job(SELECTION)).status_code == 200

    def test_retry_that_returns_to_review_is_allowed(self, client, users):
        job = _job(JobStatus.FAILED, file_urls={
            "lyrics": {"corrections": "c.json"}, "screens": {"title": "t.png", "title_png": "t.png"},
        })
        with patch("backend.api.routes.jobs.job_manager") as jm, \
             patch("backend.api.routes.jobs._has_title_screen", return_value=True):
            jm.get_job.return_value = job
            resp = client.post("/api/jobs/job1/retry", json={})
        assert resp.status_code == 200, resp.text
        assert resp.json()["retry_stage"] == "awaiting_review"


# --------------------------------------------------------------------- workers


@pytest.mark.asyncio
async def test_bulk_worker_parks_instead_of_starting(users):
    from backend.workers import bulk_search_worker as worker
    trigger = AsyncMock(return_value=True)
    with patch.object(worker, "get_worker_service",
                      return_value=MagicMock(trigger_audio_download_worker=trigger)), \
         patch.object(worker, "get_user_service", return_value=users), \
         patch("backend.api.routes.audio_search._validate_and_prepare_selection", return_value={}):
        started = await worker._auto_select(_job(JobStatus.SEARCHING_AUDIO), 0, {"duration": 200}, MagicMock())
    assert started is False
    trigger.assert_not_awaited()


class TestCommunityPick:
    def _request(self, rid, owner):
        from backend.models.song_request import SongRequest
        return SongRequest(id=rid, artist=rid, title="T", artist_raw=rid, title_raw="T", dedupe_key=rid,
                           submitted_by=owner, source="human", status="open", vote_count=5)

    @pytest.mark.asyncio
    async def test_daily_pick_skips_a_negative_owner(self, users):
        from backend.workers import community_daily_pick as cdp
        users.check_credits.side_effect = lambda e: -1 if e == "neg@x.com" else 0
        service = MagicMock()
        service.list_pick_candidates.return_value = [self._request("r1", "neg@x.com"), self._request("r2", "ok@x.com")]
        service.pick_owner.side_effect = lambda r: r.submitted_by
        clean = AsyncMock(return_value={"has_community": False})
        with patch.object(cdp, "get_user_service", return_value=users), \
             patch("backend.services.karaokenerds_service.check_community_versions", clean):
            chosen, _ = await cdp._select_candidate(service, shadow=False)
        assert chosen.id == "r2"

    @pytest.mark.asyncio
    async def test_no_gift_credit_for_a_negative_owner(self, users):
        """The gift would only pay off the debt: the job would still be refused at 0."""
        from backend.workers import community_daily_pick as cdp
        service = MagicMock()
        with patch.object(cdp, "get_user_service", return_value=users):
            result = await cdp._provision_and_start(service, MagicMock(), self._request("r1", EMAIL), EMAIL)
        assert result["status"] == "error" and result["step"] == "negative_balance"
        users.add_credits.assert_not_called()
        service.transition_status.assert_not_called()
