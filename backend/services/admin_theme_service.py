"""
Admin theme management (``/api/admin/themes``).

Admins create, edit, preview and publish themes from the admin UI, and apply
any theme (published or not) to a job. Published themes are offered to every
customer in the job creation flow; unpublished ones are for one-off customer
requests and stay admin-only. A tenant portal's own theme (id == tenant id) is
listed and editable here too, but is never publishable: it belongs to that
portal.

Editing reuses the tenant theme editor's validation and preview rendering
(``tenant_theme_service`` / ``theme_preview_service``), keyed by theme id.
"""

import io
import logging
import re
from typing import Dict, List, Optional

from backend.services.storage_service import NO_STORE_CACHE_CONTROL, StorageService
from backend.services.tenant_admin_service import TenantValidationError, list_tenants
from backend.services.theme_service import THEMES_PREFIX, get_theme_service

logger = logging.getLogger(__name__)

THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
# Static routes under /api/themes/ that a theme id would be shadowed by.
RESERVED_THEME_IDS = frozenset({"translation-preview"})
PREVIEW_SIZE = (1920, 1080)
THUMBNAIL_SIZE = (480, 270)
# Copied from the source theme when a theme is created / duplicated.
_THEME_FILES = ("style_params.json", "youtube_description.txt", "preview.png", "preview_thumbnail.png")


class ThemeAdminError(TenantValidationError):
    """A theme admin request that can't be carried out (shown to the admin)."""


class ThemeConflictError(ThemeAdminError):
    """The theme id is already taken."""


class ThemeMissingError(ThemeAdminError):
    """No such theme."""


def tenant_theme_owners(storage: Optional[StorageService] = None) -> Dict[str, str]:
    """{theme_id: tenant name} for themes that are a portal's own theme.

    A portal owns a theme only when the theme is named after it (the admin
    tenant console creates them that way); a portal that uses a shared theme
    such as ``nomad`` doesn't own it.
    """
    owners: Dict[str, str] = {}
    for tenant in list_tenants(storage):
        theme_id = tenant.get("locked_theme") or tenant.get("theme_id") or tenant.get("id")
        if theme_id and theme_id == tenant.get("id"):
            owners[str(theme_id)] = str(tenant.get("name") or tenant.get("id"))
    return owners


def list_admin_themes(storage: Optional[StorageService] = None) -> List[Dict[str, object]]:
    """Every theme (published or not), each tagged with its owning portal, if any."""
    owners = tenant_theme_owners(storage)
    themes = []
    for summary in get_theme_service().list_themes(include_unpublished=True):
        item = summary.model_dump(mode="json")
        item["tenant_name"] = owners.get(summary.id)
        themes.append(item)
    return themes


def require_theme(theme_id: str) -> None:
    if not get_theme_service().theme_exists(theme_id):
        raise ThemeMissingError(f"Theme '{theme_id}' not found.")


def slugify_theme_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return slug if len(slug) >= 3 else f"theme-{slug}".strip("-")


def create_theme(
    *,
    name: str,
    description: str = "",
    source_theme_id: Optional[str] = None,
    theme_id: Optional[str] = None,
    storage: Optional[StorageService] = None,
) -> str:
    """Create an unpublished theme as a copy of ``source_theme_id`` (default: the default theme).

    Returns the new theme's id (from ``theme_id`` or derived from ``name``).
    """
    storage = storage or StorageService()
    theme_service = get_theme_service()
    name = (name or "").strip()
    if not name:
        raise ThemeAdminError("Give the theme a name.")
    if len(name) > 80:
        raise ThemeAdminError("The theme name is too long (max 80 characters).")
    source = source_theme_id or theme_service.get_default_theme_id()
    if not source:
        raise ThemeAdminError("No theme to copy from.")
    require_theme(source)

    new_id = (theme_id or slugify_theme_id(name)).strip().lower()
    if not THEME_ID_RE.match(new_id) or new_id in RESERVED_THEME_IDS:
        raise ThemeAdminError(
            "Theme ids are 3-40 lowercase letters, digits and dashes, starting and ending with a letter or digit."
        )
    if theme_service.get_metadata(new_id, force_refresh=True) is not None or storage.file_exists(
        f"{THEMES_PREFIX}/{new_id}/style_params.json"
    ):
        raise ThemeConflictError(f"A theme with id '{new_id}' already exists.")

    src_prefix = f"{THEMES_PREFIX}/{source}/"
    dst_prefix = f"{THEMES_PREFIX}/{new_id}/"
    for filename in _THEME_FILES:
        if storage.file_exists(f"{src_prefix}{filename}"):
            storage.copy_blob(f"{src_prefix}{filename}", f"{dst_prefix}{filename}")
    for path in storage.list_files(f"{src_prefix}assets/"):
        basename = path.rsplit("/", 1)[-1]
        if basename:
            storage.copy_blob(path, f"{dst_prefix}assets/{basename}")

    theme_service.upsert_metadata(
        new_id, name=name, description=(description or "").strip()[:300], published=False, is_default=False
    )
    logger.info(f"Created theme '{new_id}' from '{source}'")
    return new_id


def update_theme_details(
    theme_id: str,
    *,
    name: Optional[str] = None,
    description: Optional[str] = None,
    published: Optional[bool] = None,
    storage: Optional[StorageService] = None,
) -> None:
    """Rename / describe / publish or unpublish a theme."""
    require_theme(theme_id)
    fields: Dict[str, object] = {}
    if name is not None:
        name = name.strip()
        if not name or len(name) > 80:
            raise ThemeAdminError("The theme name must be 1-80 characters.")
        fields["name"] = name
    if description is not None:
        fields["description"] = description.strip()[:300]
    if published is not None:
        theme_service = get_theme_service()
        if published and theme_id in tenant_theme_owners(storage):
            raise ThemeAdminError("A portal's own theme can't be published. Duplicate it to make a public copy.")
        if not published and theme_id == theme_service.get_default_theme_id():
            raise ThemeAdminError("The default theme can't be unpublished.")
        fields["published"] = bool(published)
    if fields:
        get_theme_service().upsert_metadata(theme_id, **fields)


def write_preview_images(theme_id: str, styles: Dict, storage: Optional[StorageService] = None) -> bool:
    """Render the theme's karaoke frame and store it as the picker's preview + thumbnail.

    Best effort: returns False (and logs) if the render fails.
    """
    from PIL import Image

    from backend.services.theme_preview_service import render_theme_preview

    storage = storage or StorageService()
    try:
        images = render_theme_preview(theme_id, styles, kinds=["karaoke_frame"], storage=storage)
        if not images.karaoke_frame:
            return False
        with Image.open(io.BytesIO(images.karaoke_frame)) as frame:
            frame = frame.convert("RGB")
            for filename, size in (("preview.png", PREVIEW_SIZE), ("preview_thumbnail.png", THUMBNAIL_SIZE)):
                buf = io.BytesIO()
                resized = frame.copy()
                resized.thumbnail(size, Image.LANCZOS)
                resized.save(buf, "PNG", optimize=True)
                buf.seek(0)
                storage.upload_fileobj(
                    buf,
                    f"{THEMES_PREFIX}/{theme_id}/{filename}",
                    content_type="image/png",
                    cache_control=NO_STORE_CACHE_CONTROL,
                )
        return True
    except Exception:
        logger.warning(f"Couldn't render preview images for theme '{theme_id}'", exc_info=True)
        return False
