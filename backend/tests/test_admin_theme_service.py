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


class FakeBlob:
    def __init__(self, storage, path):
        self.storage, self.path = storage, path
        self.generation = storage.generations[path]

    def download_as_bytes(self, if_generation_match=None, **_):
        data = self.storage.files[self.path]
        return data if isinstance(data, bytes) else data.encode()


class FakeBucket:
    def __init__(self, storage):
        self.storage = storage

    def get_blob(self, path):
        if self.storage.fail_reads:
            raise RuntimeError("GCS blip")
        return FakeBlob(self.storage, path) if path in self.storage.files else None


class FakeStorage:
    """Dict-backed stand-in for StorageService (only the calls these paths use),
    with GCS-style generations so conditional writes can be tested."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.generations = {path: 1 for path in self.files}
        self.bucket = FakeBucket(self)
        self.fail_reads = False
        # Called before each conditional write (simulate a concurrent writer).
        self.before_write = None

    def _put(self, path, data):
        self.files[path] = data
        self.generations[path] = self.generations.get(path, 0) + 1

    def download_json(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return json.loads(self.files[path])

    def upload_json(self, path, data, if_generation_match=None, **_):
        from google.api_core.exceptions import PreconditionFailed

        if self.before_write:
            hook, self.before_write = self.before_write, None
            hook()
        if if_generation_match is not None and self.generations.get(path, 0) != if_generation_match:
            raise PreconditionFailed("generation mismatch")
        self._put(path, json.dumps(data, default=str))

    def file_exists(self, path):
        return path in self.files

    def copy_blob(self, src, dst):
        self._put(dst, self.files[src])
        return dst

    def list_files(self, prefix):
        return [p for p in self.files if p.startswith(prefix)]

    def upload_fileobj(self, fileobj, path, content_type=None, cache_control=None):
        self._put(path, fileobj.read())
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
        "tenants/randy-vild/config.json": json.dumps({
            "id": "randy-vild", "name": "Randy Vild",
            "defaults": {"theme_id": "randy-vild", "locked_theme": "randy-vild"},
        }),
        "tenants/shared-portal/config.json": json.dumps({
            "id": "shared-portal", "name": "Shared", "defaults": {"theme_id": "nomad"},
        }),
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
    ({"name": "Ok", "theme_id": "translation-preview"}, svc.ThemeAdminError),  # shadowed by a route
    ({"name": "Ok", "source_theme_id": "missing"}, svc.ThemeMissingError),
])
def test_create_theme_rejects(themes, storage, kwargs, error):
    with pytest.raises(error):
        svc.create_theme(storage=storage, **kwargs)


def test_slugify_short_names():
    assert svc.slugify_theme_id("X") == "theme-x"
    assert svc.slugify_theme_id("  Halloween 2026  ") == "halloween-2026"


def test_publish_rules(themes, storage):
    svc.update_theme_details("default", published=True, name="Classic black", storage=storage)
    meta = themes.get_metadata("default")
    assert meta.published is True and meta.name == "Classic black"
    assert [t.id for t in themes.list_themes()] == ["nomad", "default"]

    with pytest.raises(svc.ThemeAdminError, match="portal"):
        svc.update_theme_details("randy-vild", published=True, storage=storage)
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


# ---------------------------------------------------------------------------
# Registry writes (theme_service.update_registry)
# ---------------------------------------------------------------------------

def _registry(storage):
    return {t["id"]: t for t in json.loads(storage.files["themes/_metadata.json"])["themes"]}


def test_registry_read_failure_never_writes(themes, storage):
    """A GCS blip on read must not write a registry that lost every other theme."""
    storage.fail_reads = True
    before = storage.files["themes/_metadata.json"]
    with pytest.raises(RuntimeError):
        themes.upsert_metadata("xmas", name="Christmas")
    assert storage.files["themes/_metadata.json"] == before


def test_registry_write_retries_on_concurrent_change(themes, storage):
    """Another instance writes between our read and write: re-read, keep both changes."""
    def concurrent_writer():
        reg = json.loads(storage.files["themes/_metadata.json"])
        reg["themes"].append({"id": "singa", "name": "Singa", "description": "", "published": False})
        storage._put("themes/_metadata.json", json.dumps(reg))

    storage.before_write = concurrent_writer
    themes.upsert_metadata("xmas", name="Christmas")
    reg = _registry(storage)
    assert {"nomad", "default", "randy-vild", "singa", "xmas"} <= set(reg)


def test_tenant_registration_keeps_legacy_flags(storage):
    """Adding a tenant theme (with an explicit published=false) to a legacy registry
    keeps nomad published: the legacy flags are written out first."""
    from backend.services.tenant_admin_service import _register_theme_metadata, _unregister_theme_metadata

    _register_theme_metadata(storage, "new-portal", "New Portal")
    reg = _registry(storage)
    assert reg["nomad"]["published"] is True
    assert reg["default"]["published"] is False
    assert reg["new-portal"]["published"] is False
    _register_theme_metadata(storage, "new-portal", "New Portal")  # idempotent
    assert len(_registry(storage)) == 4

    _unregister_theme_metadata(storage, "new-portal")
    assert "new-portal" not in _registry(storage)


def test_registry_created_when_missing():
    from backend.services.theme_service import update_registry

    storage = FakeStorage()
    update_registry(storage, lambda reg: reg["themes"].append({"id": "nomad", "name": "N", "description": ""}))
    assert list(_registry(storage)) == ["nomad"]


def test_publish_refused_when_a_portal_config_is_unreadable(themes, storage):
    """An unreadable portal config might be the owner: refuse rather than publish."""
    storage.files["tenants/broken/config.json"] = "{not json"
    with pytest.raises(svc.ThemeAdminError, match="Try again"):
        svc.update_theme_details("default", published=True, storage=storage)
    assert themes.get_metadata("default").published is False


def test_create_reserves_the_id_atomically(themes, storage):
    """A concurrent create of the same id loses with a conflict, before copying anything."""
    def other_create():
        reg = json.loads(storage.files["themes/_metadata.json"])
        reg["themes"].append({"id": "xmas", "name": "Other", "description": "", "published": False})
        storage._put("themes/_metadata.json", json.dumps(reg))

    storage.before_write = other_create
    with pytest.raises(svc.ThemeConflictError):
        svc.create_theme(name="Xmas", storage=storage)
    assert not any(p.startswith("themes/xmas/") for p in storage.files)


def test_create_rolls_back_when_copying_fails(themes, storage):
    real_copy = storage.copy_blob

    def flaky_copy(src, dst):
        if dst.endswith("assets/bg.png"):
            raise RuntimeError("GCS copy failed")
        return real_copy(src, dst)

    storage.copy_blob = flaky_copy
    storage.delete_folder = lambda prefix: [storage.files.pop(p) for p in list(storage.files) if p.startswith(prefix)]
    with pytest.raises(RuntimeError):
        svc.create_theme(name="Xmas", storage=storage)
    assert not any(p.startswith("themes/xmas/") for p in storage.files)
    assert themes.get_metadata("xmas", force_refresh=True) is None
    # The id is free again.
    storage.copy_blob = real_copy
    assert svc.create_theme(name="Xmas", storage=storage) == "xmas"


def test_create_refuses_a_source_without_a_style_yet(themes, storage):
    """A theme still being created (registered, files not copied) can't be copied."""
    svc._reserve_theme_id(storage, "half-made", name="Half", description="")
    with pytest.raises(svc.ThemeAdminError, match="no style"):
        svc.create_theme(name="Copy", source_theme_id="half-made", storage=storage)
    assert themes.get_metadata("copy", force_refresh=True) is None
