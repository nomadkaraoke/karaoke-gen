"""
Admin theme management API (``/api/admin/themes``), admin only.

List every theme (published or not), create one as a copy of another, edit it
with the same editor the tenant portal uses (load / upload asset / preview /
save), and publish or unpublish it. See ``backend/services/admin_theme_service.py``.
"""

import logging
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from backend.api.dependencies import require_admin
from backend.api.routes.tenant_theme import (
    PreviewRequest,
    PreviewResponse,
    SaveRequest,
    ThemeResponse,
    read_theme_upload,
    render_preview_response,
)
from backend.services.admin_theme_service import (
    ThemeConflictError,
    ThemeMissingError,
    create_theme,
    list_admin_themes,
    require_theme,
    tenant_theme_owners,
    update_theme_details,
    write_preview_images,
)
from backend.services.auth_service import AuthResult
from backend.services.tenant_admin_service import TenantValidationError
from backend.services.tenant_theme_service import (
    ThemeNotFoundError,
    get_theme_for_editor_by_id,
    prepare_preview_styles_for,
    save_theme_style,
    store_theme_asset,
)
from backend.services.theme_service import get_theme_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/themes", tags=["admin-themes"])


def _raise_http(exc: TenantValidationError) -> None:
    if isinstance(exc, (ThemeMissingError, ThemeNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ThemeConflictError):
        raise HTTPException(status_code=409, detail=str(exc))
    raise HTTPException(status_code=400, detail=str(exc))


class AdminThemeSummary(BaseModel):
    id: str
    name: str
    description: str = ""
    preview_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    is_default: bool = False
    published: bool = False
    updated_at: Optional[str] = None
    # Set for a tenant portal's own theme (never publishable).
    tenant_name: Optional[str] = None


class AdminThemesListResponse(BaseModel):
    themes: List[AdminThemeSummary]


class CreateThemeRequest(BaseModel):
    name: str = Field(..., max_length=80)
    description: str = Field("", max_length=300)
    # Theme to copy (default: the default theme).
    source_theme_id: Optional[str] = None
    # Optional explicit id (default: derived from the name).
    theme_id: Optional[str] = None


class UpdateThemeRequest(BaseModel):
    name: Optional[str] = Field(None, max_length=80)
    description: Optional[str] = Field(None, max_length=300)
    published: Optional[bool] = None


class AdminThemeEditorResponse(ThemeResponse):
    name: str
    description: str = ""
    published: bool = False
    tenant_name: Optional[str] = None


class AdminSaveResponse(AdminThemeEditorResponse):
    # In-progress portal tracks switched to the saved theme (portal themes only).
    refreshed_jobs: int = 0
    preview_updated: bool = False


class AssetResponse(BaseModel):
    name: str


def _editor_payload(theme_id: str) -> Dict[str, object]:
    meta = get_theme_service().get_metadata(theme_id)
    if meta is None:
        raise ThemeMissingError(f"Theme '{theme_id}' not found.")
    payload = get_theme_for_editor_by_id(theme_id, not_found_message=f"Theme '{theme_id}' has no style.")
    payload.update(
        name=meta.name,
        description=meta.description,
        published=meta.published,
        tenant_name=tenant_theme_owners().get(theme_id),
    )
    return payload


@router.get("", response_model=AdminThemesListResponse)
def list_themes(_: AuthResult = Depends(require_admin)):
    return AdminThemesListResponse(themes=[AdminThemeSummary(**t) for t in list_admin_themes()])


@router.post("", response_model=AdminThemeEditorResponse)
def create(body: CreateThemeRequest, auth: AuthResult = Depends(require_admin)):
    try:
        theme_id = create_theme(
            name=body.name,
            description=body.description,
            source_theme_id=body.source_theme_id,
            theme_id=body.theme_id,
        )
        logger.info(f"Admin {auth.user_email} created theme '{theme_id}'")
        return AdminThemeEditorResponse(**_editor_payload(theme_id))
    except TenantValidationError as exc:
        _raise_http(exc)


@router.get("/{theme_id}", response_model=AdminThemeEditorResponse)
def get_theme(theme_id: str, _: AuthResult = Depends(require_admin)):
    try:
        return AdminThemeEditorResponse(**_editor_payload(theme_id))
    except TenantValidationError as exc:
        _raise_http(exc)


@router.patch("/{theme_id}", response_model=AdminThemeSummary)
def update_theme(theme_id: str, body: UpdateThemeRequest, auth: AuthResult = Depends(require_admin)):
    try:
        update_theme_details(
            theme_id, name=body.name, description=body.description, published=body.published
        )
    except TenantValidationError as exc:
        _raise_http(exc)
    logger.info(f"Admin {auth.user_email} updated theme '{theme_id}': {body.model_dump(exclude_none=True)}")
    match = next((t for t in list_admin_themes() if t["id"] == theme_id), None)
    if match is None:  # pragma: no cover - just updated
        raise HTTPException(status_code=404, detail=f"Theme '{theme_id}' not found.")
    return AdminThemeSummary(**match)


@router.post("/{theme_id}/assets", response_model=AssetResponse)
async def upload_asset(
    theme_id: str,
    file: UploadFile = File(...),
    purpose: Optional[str] = Form(None),
    _: AuthResult = Depends(require_admin),
):
    data = await read_theme_upload(file, purpose)
    try:
        await run_in_threadpool(require_theme, theme_id)
        name = await run_in_threadpool(
            lambda: store_theme_asset(theme_id, file.filename or "asset", data, purpose=purpose or None)
        )
    except TenantValidationError as exc:
        _raise_http(exc)
    return AssetResponse(name=name)


@router.post("/{theme_id}/preview", response_model=PreviewResponse)
async def preview_theme(theme_id: str, body: PreviewRequest, _: AuthResult = Depends(require_admin)):
    try:
        await run_in_threadpool(require_theme, theme_id)
        styles = await run_in_threadpool(prepare_preview_styles_for, theme_id, body.style_params)
    except TenantValidationError as exc:
        _raise_http(exc)
    return await render_preview_response(theme_id, styles, body)


@router.put("/{theme_id}", response_model=AdminSaveResponse)
def save_theme(theme_id: str, body: SaveRequest, auth: AuthResult = Depends(require_admin)):
    try:
        require_theme(theme_id)
        styles = save_theme_style(theme_id, body.style_params)
        payload = _editor_payload(theme_id)
    except TenantValidationError as exc:
        _raise_http(exc)
    # Never fail the save over the follow-up work: the theme is already stored.
    preview_updated = write_preview_images(theme_id, styles)
    refreshed = 0
    tenant_id = theme_id if payload.get("tenant_name") else None
    if tenant_id:
        # A portal's own theme: its in-progress tracks follow, as after a portal save.
        from backend.services.theme_change_service import refresh_inflight_jobs
        try:
            refreshed = refresh_inflight_jobs(tenant_id, theme_id)["updated"]
        except Exception:
            logger.exception(f"Theme '{theme_id}': refreshing in-progress portal tracks after admin save failed")
    logger.info(f"Admin {auth.user_email} saved theme '{theme_id}' (preview_updated={preview_updated})")
    return AdminSaveResponse(**payload, refreshed_jobs=refreshed, preview_updated=preview_updated)
