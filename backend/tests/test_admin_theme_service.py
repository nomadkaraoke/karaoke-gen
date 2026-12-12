"""
Admin theme management service: create/duplicate, publish rules, tenant
ownership, picker preview images.
"""
import io
import json
from unittest.mock import patch

import pytest
from PIL import Image

from backend.services import admin_theme_service as svc
from backend.services.theme_preview_service import PreviewImages
from backend.services.theme_service import ThemeService


class FakeStorage:
    """Dict-backed stand-in for StorageService (only the calls these paths use)."""

    def __init__(self, files=None):
        self.files = dict(files or {})

    def download_json(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return json.loads(self.files[path])

    def upload_json(self, path, data, **_):
        self.files[path] = json.dumps(data, default=str)

    def file_exists(self, path):
        return path in self.files

    def copy_blob(self, src, dst):
        self.files[dst] = self.files[src]
        return dst

    def list_files(self, prefix):
        return [p for p in self.files if p.startswith(prefix)]

    def upload_fileobj(self, fileobj, path, content_type=None, cache_control=None):
        self.files[path] = fileobj.read()
        return path

    def generate_signed_url(self, path, expiration_minutes=60):
        return f"https://signed/{path}"


LEGACY_REGISTRY = {
    "version": 1,
    "themes": [
        {"id": "nomad", "name": "Nomad Karaoke", "description": "d", "is_default": True},
        {"id": "default", "name": "Classic", "description": "d", "is_default": False},
        {"id": "randy-vild", "name": "Randy Vild", "description": "d", "is_default": False},
    ],
}
TENANTS = [
    {"id": "randy-vild", "name": "Randy Vild", "locked_theme": "randy-vild", "theme_id": "randy-vild"},
    # A portal that uses the shared nomad theme doesn't own it.
    {"id": "shared-portal", "name": "Shared", "locked_theme": None, "theme_id": "nomad"},
]


@pytest.fixture
def storage():
    return FakeStorage({
        "themes/_metadata.json": json.dumps(LEGACY_REGISTRY),
        "themes/nomad/style_params.json": json.dumps({"intro": {"font": "A.ttf"}}),
        "themes/nomad/youtube_description.txt": "desc",
        "themes/nomad/assets/bg.png": b"png",
        "themes/nomad/assets/A.ttf": b"font",
        "themes/randy-vild/style_params.json": json.dumps({"intro": {}}),
    })


@pytest.fixture
def themes(storage):
    service = ThemeService(storage=storage)
    with patch.object(svc, "get_theme_service", return_value=service), \
         patch("backend.services.theme_service.get_theme_service", return_value=service), \
         patch.object(svc, "list_tenants", return_value=TENANTS):
        yield service


def test_tenant_theme_owners_only_counts_own_themes(themes):
    assert svc.tenant_theme_owners() == {"randy-vild": "Randy Vild"}


def test_list_admin_themes_includes_unpublished_and_tenant(themes):
    listed = {t["id"]: t for t in svc.list_admin_themes()}
    assert set(listed) == {"nomad", "default", "randy-vild"}
    assert listed["nomad"]["published"] is True
    assert listed["default"]["published"] is False
    assert listed["randy-vild"]["tenant_name"] == "Randy Vild"
    assert listed["nomad"]["tenant_name"] is None


def test_create_theme_copies_source_and_is_unpublished(themes, storage):
    theme_id = svc.create_theme(name="Christmas Snow!", description="Festive", storage=storage)
    assert theme_id == "christmas-snow"
    assert json.loads(storage.files["themes/christmas-snow/style_params.json"]) == {"intro": {"font": "A.ttf"}}
    assert storage.files["themes/christmas-snow/assets/bg.png"] == b"png"
    assert storage.files["themes/christmas-snow/youtube_description.txt"] == "desc"
    meta = themes.get_metadata("christmas-snow")
    assert meta.name == "Christmas Snow!" and meta.published is False
    assert [t.id for t in themes.list_themes()] == ["nomad"]


def test_create_theme_duplicates_a_given_source(themes, storage):
    theme_id = svc.create_theme(name="Randy copy", source_theme_id="randy-vild", storage=storage)
    assert storage.files[f"themes/{theme_id}/style_params.json"] == storage.files["themes/randy-vild/style_params.json"]


@pytest.mark.parametrize("kwargs,error", [
    ({"name": ""}, svc.ThemeAdminError),
    ({"name": "x" * 81}, svc.ThemeAdminError),
    ({"name": "Ok", "theme_id": "Bad Id"}, svc.ThemeAdminError),
    ({"name": "Nomad"}, svc.ThemeConflictError),  # slug collides with an existing theme
    ({"name": "Ok", "source_theme_id": "missing"}, svc.ThemeMissingError),
])
def test_create_theme_rejects(themes, storage, kwargs, error):
    with pytest.raises(error):
        svc.create_theme(storage=storage, **kwargs)


def test_slugify_short_names():
    assert svc.slugify_theme_id("X") == "theme-x"
    assert svc.slugify_theme_id("  Halloween 2026  ") == "halloween-2026"


def test_publish_rules(themes):
    svc.update_theme_details("default", published=True, name="Classic black")
    meta = themes.get_metadata("default")
    assert meta.published is True and meta.name == "Classic black"
    assert [t.id for t in themes.list_themes()] == ["nomad", "default"]

    with pytest.raises(svc.ThemeAdminError, match="portal"):
        svc.update_theme_details("randy-vild", published=True)
    with pytest.raises(svc.ThemeAdminError, match="default theme"):
        svc.update_theme_details("nomad", published=False)
    with pytest.raises(svc.ThemeMissingError):
        svc.update_theme_details("missing", published=True)
    with pytest.raises(svc.ThemeAdminError):
        svc.update_theme_details("default", name="  ")


def _jpeg(size=(3840, 2160)):
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, "JPEG")
    return buf.getvalue()


def test_write_preview_images_stores_png_preview_and_thumbnail(themes, storage):
    with patch("backend.services.theme_preview_service.render_theme_preview",
               return_value=PreviewImages(title_card=None, karaoke_frame=_jpeg())) as render:
        assert svc.write_preview_images("nomad", {"intro": {}}, storage=storage) is True
    assert render.call_args.kwargs["kinds"] == ["karaoke_frame"]
    with Image.open(io.BytesIO(storage.files["themes/nomad/preview.png"])) as img:
        assert img.format == "PNG" and img.size == (1920, 1080)
    with Image.open(io.BytesIO(storage.files["themes/nomad/preview_thumbnail.png"])) as img:
        assert img.size == (480, 270)


def test_write_preview_images_is_best_effort(themes, storage):
    with patch("backend.services.theme_preview_service.render_theme_preview", side_effect=RuntimeError("ffmpeg")):
        assert svc.write_preview_images("nomad", {}, storage=storage) is False
    assert "themes/nomad/preview.png" not in storage.files
