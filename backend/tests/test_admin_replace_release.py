"""Tests for the admin replace-release endpoints (preview + confirmed delete)."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.dependencies import require_admin
from backend.api.routes.admin import router
from backend.services.auth_service import AuthResult, UserType
from backend.services.release_replacement_service import ReplacementError


def get_mock_admin():
    return AuthResult(is_valid=True, user_type=UserType.ADMIN, remaining_uses=999,
                      message="ok", user_email="admin@example.com", is_admin=True)


app = FastAPI()
app.include_router(router, prefix="/api")
app.dependency_overrides[require_admin] = get_mock_admin

JOB = SimpleNamespace(job_id="j1")


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def svc():
    with patch("backend.api.routes.admin.JobManager") as jm, \
         patch("backend.api.routes.admin.log_to_job"), \
         patch("backend.services.release_replacement_service.ReleaseReplacementService") as cls:
        jm.return_value.get_job.side_effect = lambda jid: JOB if jid == "j1" else None
        yield cls.return_value


def test_preview_passes_choices_through(client, svc):
    svc.preview.return_value = {"old_brand_code": "NOMAD-0165"}
    r = client.post("/api/admin/jobs/j1/replace-release/preview",
                    json={"old_brand_code": "NOMAD-0165", "youtube_video_ids": []})
    assert r.status_code == 200 and r.json() == {"old_brand_code": "NOMAD-0165"}
    svc.preview.assert_called_once_with(JOB, "NOMAD-0165", [])


def test_preview_defaults_to_suggestions(client, svc):
    svc.preview.return_value = {}
    client.post("/api/admin/jobs/j1/replace-release/preview", json={})
    svc.preview.assert_called_once_with(JOB, None, None)


def test_preview_unknown_job_404(client, svc):
    assert client.post("/api/admin/jobs/nope/replace-release/preview", json={}).status_code == 404


def test_preview_bad_request_400(client, svc):
    svc.preview.side_effect = ReplacementError("nope")
    r = client.post("/api/admin/jobs/j1/replace-release/preview", json={})
    assert r.status_code == 400 and r.json()["detail"] == "nope"


def test_replace_requires_confirm(client, svc):
    r = client.post("/api/admin/jobs/j1/replace-release", json={"old_brand_code": "NOMAD-0165"})
    assert r.status_code == 400
    svc.execute.assert_not_called()


def test_replace_runs_with_admin_email(client, svc):
    svc.execute.return_value = {"old_brand_code": "NOMAD-0165", "status": "complete", "results": {}}
    r = client.post("/api/admin/jobs/j1/replace-release", json={
        "old_brand_code": "NOMAD-0165", "youtube_video_ids": ["v"], "youtube_action": "unlisted", "confirm": True,
    })
    assert r.status_code == 200 and r.json()["status"] == "complete"
    svc.execute.assert_called_once_with(JOB, "NOMAD-0165", ["v"], "unlisted", "admin@example.com")


def test_replace_rejects_unknown_action(client, svc):
    r = client.post("/api/admin/jobs/j1/replace-release",
                    json={"old_brand_code": "NOMAD-0165", "youtube_action": "nuke", "confirm": True})
    assert r.status_code == 422


def test_replace_error_400(client, svc):
    svc.execute.side_effect = ReplacementError("not published")
    r = client.post("/api/admin/jobs/j1/replace-release", json={"old_brand_code": "NOMAD-0165", "confirm": True})
    assert r.status_code == 400 and "not published" in r.json()["detail"]
