"""
Tenant self-service theme editing (used by /api/tenant/theme).

Tenant users edit their own tenant's theme, so their input is untrusted and is
validated more strictly than the admin console's:

- every asset field must be a bare basename that exists in the theme's assets
  (or, for the font, a bundled karaoke_gen font) — no absolute/gs:// paths;
- the font is kept consistent with the render pipeline, which downloads ONE font
  asset (``intro.font``) and applies it to intro/karaoke/end/cdg: all four fields
  are set to it, ``karaoke.font`` is set to the family name libass matches, and a
  bundled font is copied into the theme's assets on save so render jobs find it;
- ASS style keys ``build_karaoke_styles`` needs without defaults are filled in;
- numeric layout values are bounded.

Uploads are stored content-addressed (``<stem>-<sha8>.<ext>``) so an upload can
never overwrite an asset that saved themes / existing jobs reference.
"""

import copy
import hashlib
import io
import logging
import os
import re
import tempfile
from typing import Dict, List, Optional, Tuple

from backend.services.storage_service import NO_STORE_CACHE_CONTROL, StorageService
from backend.services.tenant_admin_service import (
    IMAGE_CONTENT_TYPES,
    TenantValidationError,
    _content_type_for,
    _safe_asset_name,
    _theme_id_for,
    _validate_style_params,
    update_tenant,
)
from backend.services.theme_preview_service import BUNDLED_FONTS_DIR, bundled_fonts, cdg_transitions, font_family_name
from backend.services.theme_service import THEMES_PREFIX

logger = logging.getLogger(__name__)

FONT_CONTENT_TYPES = {"ttf": "font/ttf", "otf": "font/otf"}
MAX_IMAGE_SIDE = 8000  # 4K backgrounds are 3840x2160; this leaves headroom
MAX_IMAGE_PIXELS = 40_000_000  # decoded size bound (PIL only errors at ~179 MP)
UPLOAD_EXTENSIONS = set(IMAGE_CONTENT_TYPES) | set(FONT_CONTENT_TYPES)

# (section, field) pairs that hold image asset basenames.
# (existing_image is not editable: neither the preview nor production resolves it.)
IMAGE_FIELDS = (
    ("intro", "background_image"),
    ("karaoke", "background_image"),
    ("end", "background_image"),
    ("cdg", "instrumental_background"),
    ("cdg", "title_screen_background"),
    ("cdg", "outro_background"),
)
FONT_FIELDS = (("intro", "font"), ("karaoke", "font_path"), ("end", "font"), ("cdg", "font_path"))

DEFAULT_FONT = "AvenirNext-Bold.ttf"  # bundled; used when a draft names no font

# Every key lyrics_transcriber.output.ass.style.build_karaoke_styles reads without a
# default — a theme missing one previews fine but crashes every real render.
REQUIRED_KARAOKE_KEYS = (
    "font", "ass_name", "primary_color", "secondary_color", "outline_color", "back_color",
    "bold", "italic", "underline", "strike_out", "scale_x", "scale_y", "spacing", "angle",
    "border_style", "outline", "shadow", "margin_l", "margin_r", "margin_v", "encoding",
)

# Free-text values written verbatim into the ASS header / style line.
ASS_TEXT_FIELDS = (("karaoke", "font"), ("karaoke", "ass_name"))
_ASS_UNSAFE = re.compile(r"[,\r\n{}\\]")

NUMERIC_BOUNDS = {
    ("karaoke", "scale_x"): (10, 400),
    ("karaoke", "scale_y"): (10, 400),
    ("karaoke", "spacing"): (-50, 200),
    ("karaoke", "angle"): (-360, 360),
    ("karaoke", "border_style"): (1, 4),
    ("karaoke", "margin_l"): (0, 3840),
    ("karaoke", "margin_r"): (0, 3840),
    ("karaoke", "margin_v"): (0, 2160),
    ("karaoke", "encoding"): (0, 255),
    ("karaoke", "font_size"): (40, 600),
    ("karaoke", "top_padding"): (0, 2000),
    ("karaoke", "max_line_length"): (10, 80),
    ("karaoke", "outline"): (0, 20),
    ("karaoke", "shadow"): (0, 20),
    ("cdg", "font_size"): (8, 40),
    ("cdg", "stroke_width"): (0, 4),
    ("cdg", "title_font_size"): (8, 60),
    ("cdg", "artist_font_size"): (8, 60),
    ("cdg", "title_separator_font_size"): (6, 40),
    ("cdg", "title_block_top"): (0, 180),
    ("cdg", "title_max_height"): (30, 216),
    ("cdg", "title_artist_gap"): (0, 80),
    ("cdg", "outro_line1_line2_gap"): (0, 80),
    ("cdg", "instrumental_gap_threshold"): (300, 12000),  # centiseconds (3s-120s)
    ("intro", "video_duration"): (1, 30),
    ("end", "video_duration"): (1, 30),
}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_RGBA = re.compile(r"^\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*$")
HEX_COLOR_FIELDS = (
    ("intro", "background_color"), ("intro", "title_color"), ("intro", "artist_color"), ("intro", "extra_text_color"),
    ("end", "background_color"), ("end", "title_color"), ("end", "artist_color"), ("end", "extra_text_color"),
    ("karaoke", "background_color"),
)
# CD+G colours are plain hex; the screen is 300x216 with a 16-colour palette.
CDG_HEX_COLOR_FIELDS = tuple(
    ("cdg", f) for f in (
        "background_color", "border_color", "title_color", "artist_color", "title_separator_color",
        "active_fill", "active_stroke", "inactive_fill", "inactive_stroke", "instrumental_font_color",
        "outro_line1_color", "outro_line2_color",
    )
)
CDG_TEXT_FIELDS = {  # field: max length (rendered on the 300px-wide CDG screen)
    "title_separator_text": 40,
    "instrumental_text": 40,
    "outro_text_line1": 80,
    "outro_text_line2": 80,
}
CDG_IMAGE_SIZE = (300, 216)
CDG_TRANSITION_FIELDS = ("title_screen_transition", "instrumental_transition", "outro_transition")
RGBA_COLOR_FIELDS = (
    ("karaoke", "primary_color"), ("karaoke", "secondary_color"),
    ("karaoke", "outline_color"), ("karaoke", "back_color"),
)
REGION_FIELDS = (
    ("intro", "title_region"), ("intro", "artist_region"), ("intro", "extra_text_region"),
    ("end", "title_region"), ("end", "artist_region"), ("end", "extra_text_region"),
)


def _theme_assets(storage: StorageService, theme_id: str) -> List[str]:
    return sorted(
        p.rsplit("/", 1)[-1]
        for p in storage.list_files(f"{THEMES_PREFIX}/{theme_id}/assets/")
        if p.rsplit("/", 1)[-1]
    )


def _basename_only(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TenantValidationError(f"{where} must be a file name.")
    name = value.strip()
    if "/" in name or "\\" in name or name.startswith(".") or ":" in name:
        raise TenantValidationError(f"{where} must be one of your theme's uploaded files, not a path.")
    return name


def _check_region(value: object, where: str) -> None:
    if value is None:
        return
    try:
        x, y, w, h = (int(float(p)) for p in str(value).split(","))
    except (ValueError, OverflowError) as exc:
        raise TenantValidationError(f"{where} must be 'x, y, width, height'.") from exc
    if min(x, y) < 0 or w <= 0 or h <= 0 or x + w > 3840 or y + h > 2160:
        raise TenantValidationError(f"{where} must fit inside the 3840x2160 frame.")


def sanitize_style_params(
    style_params: object, *, available_assets: List[str]
) -> Tuple[Dict, Optional[str]]:
    """Validate + normalise tenant-supplied style_params.

    Returns (clean_style_params, font_basename). Raises TenantValidationError.
    """
    styles = copy.deepcopy(_validate_style_params(style_params))
    for section in ("intro", "karaoke", "end", "cdg"):
        styles.setdefault(section, {})

    assets = set(available_assets)
    fonts_ok = assets | set(bundled_fonts())

    for section in ("intro", "end"):
        if "existing_image" in styles[section]:
            styles[section]["existing_image"] = None
        # Optional on/off switch for including the screen in videos (absent = on).
        if "enabled" in styles[section] and not isinstance(styles[section]["enabled"], bool):
            raise TenantValidationError(f"{section}.enabled must be true or false.")

    for section, field in IMAGE_FIELDS:
        value = styles[section].get(field)
        if value in (None, ""):
            if field in styles[section]:
                styles[section][field] = None
            continue
        name = _basename_only(value, f"{section}.{field}")
        if name not in assets:
            raise TenantValidationError(f"{section}.{field} '{name}' hasn't been uploaded to this theme.")
        styles[section][field] = name

    # One font for every section (the render pipeline applies intro.font everywhere).
    # Always set, so no section can keep a path of its own (e.g. an absolute
    # karaoke.font_path would otherwise reach the ffmpeg fontsdir / libass).
    font = _basename_only(styles["intro"].get("font") or DEFAULT_FONT, "intro.font")
    if font not in fonts_ok:
        raise TenantValidationError(f"Font '{font}' isn't available — upload it or pick a built-in font.")
    # The one exception: CDG may keep a distinct lyrics font (rendered as its own
    # "cdg_font" asset — e.g. a condensed face so lyric lines fit the CDG screen),
    # as long as it's a basename the theme can actually serve.
    cdg_font = styles["cdg"].get("font_path")
    keep_cdg_font = (
        isinstance(cdg_font, str)
        and cdg_font
        and os.path.basename(cdg_font) == cdg_font
        and cdg_font != font
        and cdg_font.lower().endswith((".ttf", ".otf"))
        and cdg_font in fonts_ok
    )
    for section, field in FONT_FIELDS:
        if keep_cdg_font and (section, field) == ("cdg", "font_path"):
            continue
        styles[section][field] = font

    from karaoke_gen.style_loader import DEFAULT_KARAOKE_STYLE

    for key in REQUIRED_KARAOKE_KEYS:
        if styles["karaoke"].get(key) is None:
            styles["karaoke"][key] = DEFAULT_KARAOKE_STYLE[key]
    for section, field in ASS_TEXT_FIELDS:
        value = styles[section].get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > 80 or _ASS_UNSAFE.search(value):
            raise TenantValidationError(f"{section}.{field} must be a short name without commas or line breaks.")

    singers = styles["karaoke"].get("singers")
    if singers is not None:
        if not isinstance(singers, dict) or not all(isinstance(v, dict) for v in singers.values()):
            raise TenantValidationError("karaoke.singers must map singer keys to colour settings.")
        for key, colours in singers.items():
            for name, value in colours.items():
                if name.endswith("_color") and (
                    not _RGBA.match(str(value)) or any(int(p) > 255 for p in str(value).split(","))
                ):
                    raise TenantValidationError(f"karaoke.singers.{key}.{name} must be 'r, g, b, a' (0-255).")

    for (section, field), (lo, hi) in NUMERIC_BOUNDS.items():
        if field in styles[section] and styles[section][field] is not None:
            value = styles[section][field]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
                raise TenantValidationError(f"{section}.{field} must be a number between {lo} and {hi}.")

    for section, field in HEX_COLOR_FIELDS + CDG_HEX_COLOR_FIELDS:
        value = styles[section].get(field)
        if value is not None and not _HEX.match(str(value)):
            raise TenantValidationError(f"{section}.{field} must be a colour like #ff5bb8.")
    for section, field in RGBA_COLOR_FIELDS:
        value = styles[section].get(field)
        if value is not None:
            if not _RGBA.match(str(value)) or any(int(p) > 255 for p in str(value).split(",")):
                raise TenantValidationError(f"{section}.{field} must be 'r, g, b, a' (0-255).")
    for section, field in REGION_FIELDS:
        _check_region(styles[section].get(field), f"{section}.{field}")

    transitions = set(cdg_transitions())
    for field in CDG_TRANSITION_FIELDS:
        value = styles["cdg"].get(field)
        if value is not None and (not isinstance(value, str) or value not in transitions):
            raise TenantValidationError(f"cdg.{field} must be one of the built-in CD+G transitions.")

    for field, max_len in CDG_TEXT_FIELDS.items():
        value = styles["cdg"].get(field)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > max_len or any(c in value for c in "\r\n"):
            raise TenantValidationError(f"cdg.{field} must be a single line of up to {max_len} characters.")

    return styles, font


def check_cdg_image_sizes(styles: Dict, theme_id: str, storage: StorageService) -> None:
    """CD+G backgrounds aren't resized by the CDG renderer: they must be 300x216."""
    from PIL import Image

    from backend.services.theme_preview_service import CDG_IMAGE_FIELDS

    for section, field in CDG_IMAGE_FIELDS:
        name = (styles.get(section) or {}).get(field)
        if not name:
            continue
        try:
            data = storage.download_bytes(f"{THEMES_PREFIX}/{theme_id}/assets/{name}")
            with Image.open(io.BytesIO(data)) as img:
                size = img.size
        except Exception as exc:
            raise TenantValidationError(f"CD+G image '{name}' couldn't be read.") from exc
        if size != CDG_IMAGE_SIZE:
            raise TenantValidationError(
                f"CD+G image '{name}' is {size[0]}x{size[1]}; CD+G screens must be exactly 300x216 pixels. "
                "Upload it from the CD+G tab and it will be fitted automatically."
            )


def fit_cdg_image(data: bytes) -> bytes:
    """Fit an uploaded image to the 300x216 CD+G screen (letterboxed on black) as PNG."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as img:
        img = img.convert("RGB")
        if img.size == CDG_IMAGE_SIZE:
            fitted = img
        else:
            fitted = ImageOps.pad(img, CDG_IMAGE_SIZE, method=Image.LANCZOS, color=(0, 0, 0))
        buf = io.BytesIO()
        fitted.save(buf, "PNG")
        return buf.getvalue()


def _font_local_path(storage: StorageService, theme_id: str, font: str, workdir: str) -> str:
    blob_path = f"{THEMES_PREFIX}/{theme_id}/assets/{font}"
    if storage.file_exists(blob_path):
        local = os.path.join(workdir, font)
        storage.download_file(blob_path, local)
        return local
    return os.path.join(BUNDLED_FONTS_DIR, font)


class ThemeNotEditableError(TenantValidationError):
    """The tenant uses a shared/default theme it may not modify."""


def _editable_theme_id(config) -> str:
    """Tenants may only edit their own 1:1 theme (the one the admin console
    creates, named after the tenant) — never a shared or default theme."""
    theme_id = _theme_id_for(config)
    if theme_id != config.id:
        raise ThemeNotEditableError(
            "This portal uses a shared theme, so it can't be edited here. Contact Nomad Karaoke."
        )
    return theme_id


class ThemeNotFoundError(TenantValidationError):
    """The tenant's theme files are missing."""


def get_theme_for_editor(config, storage: Optional[StorageService] = None) -> Dict[str, object]:
    return get_theme_for_editor_by_id(
        _editable_theme_id(config), storage,
        not_found_message="This portal's theme couldn't be found. Contact Nomad Karaoke.",
    )


def get_theme_for_editor_by_id(
    theme_id: str, storage: Optional[StorageService] = None, *, not_found_message: str = "Theme not found."
) -> Dict[str, object]:
    """The theme's style + its uploaded images/fonts, as the editor needs them."""
    storage = storage or StorageService()
    try:
        style_params = storage.download_json(f"{THEMES_PREFIX}/{theme_id}/style_params.json")
    except Exception as exc:
        raise ThemeNotFoundError(not_found_message) from exc
    assets = _theme_assets(storage, theme_id)
    fonts = sorted(set(bundled_fonts()) | {a for a in assets if a.lower().endswith((".ttf", ".otf"))})
    images = [a for a in assets if a.rsplit(".", 1)[-1].lower() in IMAGE_CONTENT_TYPES]
    return {
        "theme_id": theme_id, "style_params": style_params, "images": images, "fonts": fonts,
        "cdg_images": [name for name in images if _is_cdg_sized(storage, theme_id, name)],
        "cdg_transitions": cdg_transitions(),
    }


def _is_cdg_sized(storage: StorageService, theme_id: str, name: str) -> bool:
    """True if the image is exactly 300x216 (reads only the file header)."""
    from PIL import Image

    try:
        blob = storage.bucket.get_blob(f"{THEMES_PREFIX}/{theme_id}/assets/{name}")
        if blob is None:
            return False
        head = blob.download_as_bytes(start=0, end=64 * 1024 - 1)
        with Image.open(io.BytesIO(head)) as img:
            return img.size == CDG_IMAGE_SIZE
    except Exception:  # noqa: BLE001 - unreadable header = not offered for CD+G
        return False


def store_uploaded_asset(
    config, filename: str, data: bytes, storage: Optional[StorageService] = None, *, purpose: Optional[str] = None
) -> str:
    """Store an upload in the tenant's own theme (see store_theme_asset)."""
    return store_theme_asset(_editable_theme_id(config), filename, data, storage, purpose=purpose)


def store_theme_asset(
    theme_id: str, filename: str, data: bytes, storage: Optional[StorageService] = None, *,
    purpose: Optional[str] = None,
) -> str:
    """Store an uploaded image/font content-addressed; return its basename.

    ``purpose="cdg"``: an image is fitted to the 300x216 CD+G screen and stored as PNG.
    """
    storage = storage or StorageService()
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in UPLOAD_EXTENSIONS:
        raise TenantValidationError("Upload a PNG, JPG, GIF or WEBP image, or a TTF/OTF font.")
    if ext in FONT_CONTENT_TYPES:
        # Must be a real font PIL/libass can load.
        from PIL import ImageFont

        try:
            ImageFont.truetype(io.BytesIO(data), 20)
        except Exception as exc:
            raise TenantValidationError("That font file couldn't be read.") from exc
    else:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
                img.verify()
        except Exception as exc:
            raise TenantValidationError("That image file couldn't be read.") from exc
        if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or width * height > MAX_IMAGE_PIXELS:
            raise TenantValidationError(
                f"That image is too large ({width}x{height}). Use up to {MAX_IMAGE_SIDE}x{MAX_IMAGE_SIDE} pixels."
            )
        if purpose == "cdg":
            data = fit_cdg_image(data)
            ext = "png"
            filename = f"{filename.rsplit('.', 1)[0]}-cdg.png"

    stem = _safe_asset_name(filename).rsplit(".", 1)[0][:60] or "asset"
    digest = hashlib.sha256(data).hexdigest()[:8]
    name = f"{stem}-{digest}.{ext}"
    content_type = FONT_CONTENT_TYPES.get(ext) or _content_type_for(ext)
    storage.upload_fileobj(
        io.BytesIO(data),
        f"{THEMES_PREFIX}/{theme_id}/assets/{name}",
        content_type=content_type,
        cache_control=NO_STORE_CACHE_CONTROL,
    )
    return name


def prepare_preview_styles(config, style_params: object, storage: Optional[StorageService] = None) -> Dict:
    return prepare_preview_styles_for(_editable_theme_id(config), style_params, storage)


def prepare_preview_styles_for(theme_id: str, style_params: object, storage: Optional[StorageService] = None) -> Dict:
    """Validate a draft of ``theme_id``'s style for a preview render (nothing saved)."""
    storage = storage or StorageService()
    styles, _font = sanitize_style_params(style_params, available_assets=_theme_assets(storage, theme_id))
    check_cdg_image_sizes(styles, theme_id, storage)
    return styles


def save_tenant_theme(config, style_params: object, storage: Optional[StorageService] = None) -> Dict:
    """Validate, finalise and save the tenant's own theme."""
    storage = storage or StorageService()
    theme_id = _editable_theme_id(config)
    styles, assets, font = finalize_theme_style(theme_id, style_params, storage)
    update_tenant(config.id, style_params=styles, assets=assets or None, storage=storage)
    logger.info(f"Tenant '{config.id}' saved theme '{theme_id}' (font={font})")
    return styles


def save_theme_style(theme_id: str, style_params: object, storage: Optional[StorageService] = None) -> Dict:
    """Validate, finalise and save any theme's style (admin theme editor)."""
    from backend.services.theme_service import get_theme_service

    storage = storage or StorageService()
    styles, assets, font = finalize_theme_style(theme_id, style_params, storage)
    for name, (data, ext) in assets.items():
        storage.upload_fileobj(
            io.BytesIO(data),
            f"{THEMES_PREFIX}/{theme_id}/assets/{_safe_asset_name(name)}",
            content_type=FONT_CONTENT_TYPES.get(ext) or _content_type_for(ext),
            cache_control=NO_STORE_CACHE_CONTROL,
        )
    _validate_style_params(styles)
    storage.upload_json(f"{THEMES_PREFIX}/{theme_id}/style_params.json", styles)
    # Bumps the registry's updated_at, which outdated-track checks compare against.
    get_theme_service().upsert_metadata(theme_id)
    logger.info(f"Saved theme '{theme_id}' (font={font})")
    return styles


def finalize_theme_style(
    theme_id: str, style_params: object, storage: StorageService
) -> Tuple[Dict, Dict[str, Tuple[bytes, str]], str]:
    """Validate a theme style and finalise its fonts.

    Returns (styles, bundled fonts to copy into the theme's assets, font).
    """
    styles, font = sanitize_style_params(style_params, available_assets=_theme_assets(storage, theme_id))
    check_cdg_image_sizes(styles, theme_id, storage)

    assets: Dict[str, Tuple[bytes, str]] = {}
    with tempfile.TemporaryDirectory() as workdir:
        local = _font_local_path(storage, theme_id, font, workdir)
        try:
            styles["karaoke"]["font"] = font_family_name(local)
        except Exception as exc:
            raise TenantValidationError(f"Font '{font}' couldn't be read.") from exc
        if not storage.file_exists(f"{THEMES_PREFIX}/{theme_id}/assets/{font}"):
            # Bundled font: copy into the theme so render jobs download it.
            with open(local, "rb") as fh:
                assets[font] = (fh.read(), font.rsplit(".", 1)[-1])
        cdg_font = styles["cdg"].get("font_path")
        if cdg_font and cdg_font != font:
            # Distinct CDG lyrics font: it must really be a font, and a bundled one
            # is copied into the theme so render jobs find it.
            cdg_local = _font_local_path(storage, theme_id, cdg_font, workdir)
            try:
                font_family_name(cdg_local)
            except Exception as exc:
                raise TenantValidationError(f"CDG font '{cdg_font}' couldn't be read.") from exc
            if not storage.file_exists(f"{THEMES_PREFIX}/{theme_id}/assets/{cdg_font}"):
                with open(cdg_local, "rb") as fh:
                    assets[cdg_font] = (fh.read(), cdg_font.rsplit(".", 1)[-1])

    return styles, assets, font
