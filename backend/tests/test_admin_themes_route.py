"""
Admin theme management routes (/api/admin/themes), the admin apply-theme-to-job
endpoint (/api/admin/jobs/{id}/theme) and the job-creation theme guard.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.api.dependencies import require_auth
from backend.api.routes import admin, admin_themes, file_upload
from backend.models.job import JobStatus
from backend.models.tenant import TenantConfig, TenantDefaults
from backend.services import admin_theme_service, theme_change_service as change
from backend.services.auth_service import AuthResult, UserType
from backend.services.theme_preview_service import PreviewImages

app = FastAPI()
app.include_router(admin_themes.router, prefix="/api")
app.include_router(admin.router, prefix="/api")

EDITOR = {
    "theme_id": "xmas", "style_params": {"intro": {}}, "images": ["snow.png"], "fonts": ["A.ttf"],
    "cdg_images": [], "cdg_transitions": [],
}


def _auth(email):
    return AuthResult(
        is_valid=True, user_type=UserType.LIMITED, remaining_uses=0, message="ok",
        user_email=email, is_admin=email.endswith("@nomadkaraoke.com"),
    )


@pytest.fixture
def client():
    def make(email="andrew@nomadkaraoke.com"):
        app.dependency_overrides[require_auth] = lambda: _auth(email)
        return TestClient(app)
    yield make
    app.dependency_overrides.clear()


@pytest.fixture
def meta():
    service = MagicMock()
    service.get_metadata.return_value = SimpleNamespace(name="Christmas", description="Snow", published=False)
    service.theme_exists.return_value = True
    with patch.object(admin_themes, "get_theme_service", return_value=service), \
         patch.object(admin_themes, "get_theme_for_editor_by_id", return_value=dict(EDITOR)), \
         patch.object(admin_themes, "tenant_theme_owners", return_value={}), \
         patch.object(admin_themes, "require_theme"):
        yield service


def test_non_admin_rejected_everywhere(client, meta):
    c = client("customer@gmail.com")
    with patch.object(admin_themes, "save_theme_style") as save, \
         patch.object(admin_themes, "create_theme") as create, \
         patch.object(admin_themes, "store_theme_asset") as store:
        assert c.get("/api/admin/themes").status_code == 403
        assert c.post("/api/admin/themes", json={"name": "x"}).status_code == 403
        assert c.get("/api/admin/themes/xmas").status_code == 403
        assert c.patch("/api/admin/themes/xmas", json={"published": True}).status_code == 403
        assert c.put("/api/admin/themes/xmas", json={"style_params": {}}).status_code == 403
        assert c.post("/api/admin/themes/xmas/preview", json={"style_params": {}}).status_code == 403
        assert c.post("/api/admin/themes/xmas/assets", files={"file": ("a.png", b"x")}).status_code == 403
        assert c.post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"}).status_code == 403
    save.assert_not_called(); create.assert_not_called(); store.assert_not_called()


def test_list_themes(client):
    themes = [{"id": "nomad", "name": "Nomad", "description": "", "published": True, "tenant_name": None},
              {"id": "randy-vild", "name": "Randy", "description": "", "published": False, "tenant_name": "Randy Vild"}]
    with patch.object(admin_themes, "list_admin_themes", return_value=themes):
        resp = client().get("/api/admin/themes")
    assert resp.status_code == 200
    assert [(t["id"], t["published"], t["tenant_name"]) for t in resp.json()["themes"]] == [
        ("nomad", True, None), ("randy-vild", False, "Randy Vild")]


def test_create_and_get(client, meta):
    with patch.object(admin_themes, "create_theme", return_value="xmas") as create:
        resp = client().post("/api/admin/themes", json={"name": "Christmas", "source_theme_id": "nomad"})
    assert resp.status_code == 200
    assert resp.json()["theme_id"] == "xmas" and resp.json()["name"] == "Christmas"
    assert create.call_args.kwargs["source_theme_id"] == "nomad"

    with patch.object(admin_themes, "create_theme", side_effect=admin_theme_service.ThemeConflictError("taken")):
        assert client().post("/api/admin/themes", json={"name": "Christmas"}).status_code == 409
    with patch.object(admin_themes, "create_theme", side_effect=admin_theme_service.ThemeAdminError("bad")):
        assert client().post("/api/admin/themes", json={"name": "Christmas"}).status_code == 400

    resp = client().get("/api/admin/themes/xmas")
    assert resp.status_code == 200 and resp.json()["images"] == ["snow.png"]
    meta.get_metadata.return_value = None
    assert client().get("/api/admin/themes/missing").status_code == 404


def test_patch_publish(client):
    listed = [{"id": "xmas", "name": "Christmas", "description": "", "published": True, "tenant_name": None}]
    with patch.object(admin_themes, "update_theme_details") as update, \
         patch.object(admin_themes, "list_admin_themes", return_value=listed):
        resp = client().patch("/api/admin/themes/xmas", json={"published": True})
    assert resp.status_code == 200 and resp.json()["published"] is True
    assert update.call_args.kwargs["published"] is True
    with patch.object(admin_themes, "update_theme_details",
                      side_effect=admin_theme_service.ThemeAdminError("portal theme")):
        assert client().patch("/api/admin/themes/randy-vild", json={"published": True}).status_code == 400


def test_save_writes_preview_and_refreshes_portal_tracks(client, meta):
    with patch.object(admin_themes, "save_theme_style", return_value={"intro": {}}) as save, \
         patch.object(admin_themes, "write_preview_images", return_value=True) as preview:
        resp = client().put("/api/admin/themes/xmas", json={"style_params": {"intro": {}}})
    assert resp.status_code == 200
    assert resp.json()["preview_updated"] is True and resp.json()["refreshed_jobs"] == 0
    assert save.call_args.args[0] == "xmas"
    preview.assert_called_once_with("xmas", {"intro": {}})

    # A portal's own theme: its in-progress tracks follow the save.
    with patch.object(admin_themes, "tenant_theme_owners", return_value={"randy-vild": "Randy Vild"}), \
         patch.object(admin_themes, "save_theme_style", return_value={}), \
         patch.object(admin_themes, "write_preview_images", return_value=False), \
         patch("backend.services.theme_change_service.refresh_inflight_jobs",
               return_value={"updated": 2, "failed": 0}) as refresh:
        resp = client().put("/api/admin/themes/randy-vild", json={"style_params": {}})
    assert resp.json()["refreshed_jobs"] == 2
    refresh.assert_called_once_with("randy-vild", "randy-vild")


def test_upload_and_preview(client, meta):
    with patch.object(admin_themes, "store_theme_asset", return_value="snow-1234abcd.png") as store:
        resp = client().post("/api/admin/themes/xmas/assets", files={"file": ("snow.png", b"png")})
    assert resp.status_code == 200 and resp.json()["name"] == "snow-1234abcd.png"
    assert store.call_args.args[:2] == ("xmas", "snow.png")
    assert client().post("/api/admin/themes/xmas/assets", files={"file": ("e.png", b"")}).status_code == 400

    with patch.object(admin_themes, "prepare_preview_styles_for", return_value={"intro": {}}), \
         patch("backend.api.routes.tenant_theme.render_theme_preview",
               return_value=PreviewImages(title_card=b"jpg", karaoke_frame=None)) as render:
        resp = client().post("/api/admin/themes/xmas/preview", json={"style_params": {}})
    assert resp.status_code == 200
    assert resp.json()["title_card"].startswith("data:image/jpeg;base64,")
    assert render.call_args.args[0] == "xmas"


def test_theme_id_no_longer_patchable_on_jobs():
    assert "theme_id" not in admin.EDITABLE_JOB_FIELDS


# ---------------------------------------------------------------------------
# apply_theme_to_job (service)
# ---------------------------------------------------------------------------

def _job(status, **kw):
    return SimpleNamespace(job_id="j1", status=status, color_overrides={"title_color": "#ff0000"},
                           theme_id="nomad", state_data={}, **kw)


@pytest.fixture
def snapshot():
    fields = {"theme_id": "xmas", "style_params_gcs_path": "jobs/j1/style/style_params.json"}
    with patch.object(change, "snapshot_theme_update", return_value=dict(fields)) as snap, \
         patch.object(change, "_update_if_status", return_value=True) as update:
        yield snap, update


@pytest.mark.parametrize("status,outcome,stale", [
    (JobStatus.TRANSCRIBING, change.APPLY_SNAPSHOT_ONLY, False),
    # Flagged in the guarded write: if review is submitted before the screens are
    # remade, the render remakes them. A successful regeneration clears the flag.
    (JobStatus.AWAITING_REVIEW, change.APPLY_REGENERATE_SCREENS, True),
    (JobStatus.IN_REVIEW, change.APPLY_REGENERATE_SCREENS, True),
    (JobStatus.GENERATING_SCREENS, change.APPLY_AT_RENDER, True),
    (JobStatus.COMPLETE, change.APPLY_NEEDS_RERENDER, False),
    (JobStatus.FAILED, change.APPLY_SNAPSHOT_ONLY, False),  # a restart uses the snapshot
    (JobStatus.CANCELLED, change.APPLY_SNAPSHOT_ONLY, False),
])
def test_apply_theme_outcomes(snapshot, status, outcome, stale):
    snap, update = snapshot
    assert change.apply_theme_to_job(_job(status), "xmas", "andrew@nomadkaraoke.com", MagicMock()) == outcome
    assert snap.call_args.kwargs == {"keep_color_overrides": False}
    fields = update.call_args.args[2]
    assert fields["theme_id"] == "xmas"
    assert (f"state_data.{change.THEME_SCREENS_STALE_KEY}" in fields) is stale
    assert update.call_args.args[3] == {status}
    # The customer's colours are cleared (kept aside) so no later re-snapshot restores them.
    assert fields["color_overrides"] == {}
    assert fields["state_data.dropped_color_overrides"] == {"title_color": "#ff0000"}


def test_apply_theme_refuses_while_rendering(snapshot):
    snap, _ = snapshot
    with pytest.raises(change.ThemeApplyError):
        change.apply_theme_to_job(_job(JobStatus.REVIEW_COMPLETE), "xmas", "a", MagicMock())
    snap.assert_not_called()


def test_apply_theme_reports_a_race_and_restores_the_old_style(snapshot):
    snap, update = snapshot
    update.return_value = False
    with pytest.raises(change.ThemeApplyError, match="changed status"):
        change.apply_theme_to_job(_job(JobStatus.COMPLETE), "xmas", "a", MagicMock())
    # The job's own theme (with its colours) is copied back over the new style.
    assert snap.call_args_list[-1].args[1] == "nomad"
    assert snap.call_args_list[-1].kwargs == {}


def test_snapshot_can_drop_color_overrides():
    job = _job(JobStatus.COMPLETE)
    with patch("backend.api.routes.file_upload._prepare_theme_for_job",
               return_value=("p", {}, None)) as prep:
        change.snapshot_theme_update(job, "xmas", keep_color_overrides=False)
        assert prep.call_args.args[2] is None
        change.snapshot_theme_update(job, "xmas")
        assert prep.call_args.args[2] == {"title_color": "#ff0000"}


# ---------------------------------------------------------------------------
# POST /api/admin/jobs/{id}/theme
# ---------------------------------------------------------------------------

@pytest.fixture
def apply_env():
    theme_service = MagicMock()
    theme_service.theme_exists.return_value = True
    jm = MagicMock()
    jm.get_job.return_value = _job(JobStatus.AWAITING_REVIEW)
    with patch("backend.services.theme_service.get_theme_service", return_value=theme_service), \
         patch.object(admin, "JobManager", return_value=jm):
        yield theme_service, jm


def test_apply_endpoint_regenerates_screens_in_review(client, apply_env):
    regen = admin.RegenerateScreensResponse(status="success", job_id="j1", message="ok",
                                            previous_screens_deleted=True, worker_triggered=True)
    with patch.object(change, "apply_theme_to_job", return_value=change.APPLY_REGENERATE_SCREENS), \
         patch.object(admin, "_regenerate_screens_for", AsyncMock(return_value=regen)) as regen_fn:
        resp = client().post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["outcome"] == "regenerate_screens" and body["screens_regenerating"] is True
    regen_fn.assert_awaited_once()


@pytest.mark.parametrize("regen", [
    AsyncMock(side_effect=HTTPException(status_code=400, detail="Audio not complete")),
    AsyncMock(return_value=admin.RegenerateScreensResponse(
        status="error", job_id="j1", message="x", previous_screens_deleted=True, worker_triggered=False,
        error="Audio not complete")),
])
def test_apply_endpoint_regen_failure_leaves_screens_to_the_render(client, apply_env, regen):
    """If the screens can't be remade now, the stale flag the apply set stays, so
    the render worker remakes them; no second, unguarded write."""
    _, jm = apply_env
    with patch.object(change, "apply_theme_to_job", return_value=change.APPLY_REGENERATE_SCREENS), \
         patch.object(admin, "_regenerate_screens_for", regen):
        resp = client().post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"})
    assert resp.status_code == 200
    assert resp.json()["screens_regenerating"] is False and resp.json()["error"] == "Audio not complete"
    jm.update_job.assert_not_called()
    assert "when the video renders" in resp.json()["message"]


def test_apply_endpoint_complete_needs_rerender(client, apply_env):
    with patch.object(change, "apply_theme_to_job", return_value=change.APPLY_NEEDS_RERENDER):
        resp = client().post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"})
    assert resp.json()["needs_rerender"] is True


def test_apply_endpoint_errors(client, apply_env):
    theme_service, jm = apply_env
    with patch.object(change, "apply_theme_to_job", side_effect=change.ThemeApplyError("rendering")):
        assert client().post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"}).status_code == 409
    jm.get_job.return_value = None
    assert client().post("/api/admin/jobs/j1/theme", json={"theme_id": "xmas"}).status_code == 404
    theme_service.theme_exists.return_value = False
    assert client().post("/api/admin/jobs/j1/theme", json={"theme_id": "nope"}).status_code == 404


# ---------------------------------------------------------------------------
# Job-creation guard: unpublished themes
# ---------------------------------------------------------------------------

RANDY = TenantConfig(id="randy-vild", name="Randy Vild", subdomain="randy-vild.nomadkaraoke.com",
                     defaults=TenantDefaults(theme_id="randy-vild", locked_theme="randy-vild"))


@pytest.fixture
def registry():
    service = MagicMock()
    published = {"nomad": True, "xmas": False, "randy-vild": False}
    service.theme_exists.side_effect = lambda t: t in published
    service.is_published.side_effect = lambda t: published.get(t, False)
    service.get_default_theme_id.return_value = "nomad"
    with patch.object(file_upload, "get_theme_service", return_value=service):
        yield service


@pytest.mark.parametrize("theme_id,tenant,is_admin,allowed", [
    ("nomad", None, False, True),
    ("xmas", None, False, False),  # unpublished: customers can't use it
    ("xmas", None, True, True),  # admins can
    ("randy-vild", None, False, False),  # another portal's theme
    ("randy-vild", RANDY, False, True),  # its own portal can
    ("missing", None, True, False),
])
def test_job_creation_theme_guard(registry, theme_id, tenant, is_admin, allowed):
    if allowed:
        file_upload._require_theme_exists(theme_id, "en", tenant_config=tenant, is_admin=is_admin)
    else:
        with pytest.raises(HTTPException) as exc:
            file_upload._require_theme_exists(theme_id, "en", tenant_config=tenant, is_admin=is_admin)
        assert exc.value.status_code == 400
