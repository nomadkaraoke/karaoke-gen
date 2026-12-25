"""
Audio search API routes for artist+title search mode.

This module provides endpoints for:
1. Creating a job with audio search (artist+title without file)
2. Getting search results for a job
3. Selecting an audio source to download

The flow is:
1. POST /api/audio-search/search - Create job and search for audio
2. GET /api/audio-search/{job_id}/results - Get search results
3. POST /api/audio-search/{job_id}/select - Select audio source
"""
import asyncio
import logging
import mimetypes
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, HTTPException, BackgroundTasks, Request, Depends
from pydantic import BaseModel, Field, validator

from backend.models.job import JobCreate, JobStatus
from karaoke_gen.utils import normalize_text
from backend.services.job_manager import JobManager
from backend.services.storage_service import StorageService
from backend.services.worker_service import get_worker_service
from backend.services.credential_manager import get_credential_manager, CredentialStatus
from backend.services.audio_search_service import (
    get_audio_search_service,
    AudioSearchResult,
    AudioSearchError,
    NoResultsError,
    DownloadError,
)
from backend.services.flacfetch_client import get_flacfetch_client, FlacfetchServiceError
from backend.services.youtube_download_service import (
    get_youtube_download_service,
    YouTubeDownloadError,
)
from backend.services.theme_service import get_theme_service
from backend.services.job_defaults_service import resolve_cdg_txt_defaults
from backend.config import get_settings
from backend.version import VERSION
from backend.api.dependencies import require_auth
from backend.services.auth_service import UserType, AuthResult
from backend.middleware.tenant import get_tenant_config_from_request
from backend.exceptions import InsufficientCreditsError
from backend.services.job_credits import credits_error, ensure_can_start_job
from backend.services.tracing import add_span_attribute
from backend.services.firestore_service import FirestoreService
from backend.services.user_service import get_user_service
from backend.services.pricing import duration_to_credits, is_blocked
from pathlib import Path
from backend.i18n import t, get_locale_from_request, get_full_locale_from_request

logger = logging.getLogger(__name__)

# Valid style file types (from file_upload.py)
STYLE_FILE_TYPES = {
    'style_params': {'.json'},
    'style_intro_background': {'.jpg', '.jpeg', '.png'},
    'style_karaoke_background': {'.jpg', '.jpeg', '.png'},
    'style_end_background': {'.jpg', '.jpeg', '.png'},
    'style_font': {'.ttf', '.otf'},
    'style_cdg_instrumental_background': {'.jpg', '.jpeg', '.png'},
    'style_cdg_title_background': {'.jpg', '.jpeg', '.png'},
    'style_cdg_outro_background': {'.jpg', '.jpeg', '.png'},
}
router = APIRouter(tags=["audio-search"])

# Initialize services
job_manager = JobManager()
storage_service = StorageService()
worker_service = get_worker_service()


# ============================================================================
# Pydantic models
# ============================================================================

class StyleFileRequest(BaseModel):
    """Information about a style file to be uploaded."""
    filename: str = Field(..., description="Original filename with extension")
    content_type: str = Field(..., description="MIME type of the file")
    file_type: str = Field(..., description="Type of file: 'style_params', 'style_intro_background', 'style_karaoke_background', 'style_end_background', 'style_font', 'style_cdg_instrumental_background', 'style_cdg_title_background', 'style_cdg_outro_background'")


class StyleUploadUrl(BaseModel):
    """Signed URL for uploading a style file."""
    file_type: str = Field(..., description="Type of file being uploaded")
    gcs_path: str = Field(..., description="Destination path in GCS")
    upload_url: str = Field(..., description="Signed URL to PUT the file to")


class AudioSearchRequest(BaseModel):
    """Request to search for audio by artist and title."""
    artist: str = Field(..., description="Artist name to search for")
    title: str = Field(..., description="Song title to search for")

    # Auto-download mode
    auto_download: bool = Field(False, description="Automatically select best result and download")

    # Theme configuration
    theme_id: Optional[str] = Field(None, description="Theme ID to use (e.g., 'nomad', 'default'). If set, CDG/TXT are enabled by default.")
    color_overrides: Optional[Dict[str, str]] = Field(None, description="Color overrides: artist_color, title_color, sung_lyrics_color, unsung_lyrics_color (hex #RRGGBB)")

    # Processing options (CDG/TXT require style config or theme, disabled by default unless theme is set)
    enable_cdg: Optional[bool] = Field(None, description="Generate CDG+MP3 package. Default: True if theme_id set, False otherwise")
    enable_txt: Optional[bool] = Field(None, description="Generate TXT+MP3 package. Default: True if theme_id set, False otherwise")
    
    # Finalisation options
    brand_prefix: Optional[str] = Field(None, description="Brand code prefix (e.g., NOMAD)")
    enable_youtube_upload: Optional[bool] = Field(None, description="Upload to YouTube. None = use server default")
    youtube_description: Optional[str] = Field(None, description="YouTube video description text")
    discord_webhook_url: Optional[str] = Field(None, description="Discord webhook URL for notifications")
    
    # Distribution options
    dropbox_path: Optional[str] = Field(None, description="Dropbox folder path for organized output")
    gdrive_folder_id: Optional[str] = Field(None, description="Google Drive folder ID for public share uploads")
    
    # Lyrics configuration
    lyrics_artist: Optional[str] = Field(None, description="Override artist name for lyrics search")
    lyrics_title: Optional[str] = Field(None, description="Override title for lyrics search")
    subtitle_offset_ms: int = Field(0, description="Subtitle timing offset in milliseconds")

    # Display overrides (optional - if empty, search values are used for display)
    display_artist: Optional[str] = Field(None, description="Artist name for title screens/filenames. If empty, uses search artist.")
    display_title: Optional[str] = Field(None, description="Title for title screens/filenames. If empty, uses search title.")
    
    # Audio separation model configuration
    clean_instrumental_model: Optional[str] = Field(None, description="Model for clean instrumental separation")
    backing_vocals_models: Optional[List[str]] = Field(None, description="Models for backing vocals separation")
    other_stems_models: Optional[List[str]] = Field(None, description="Models for other stems")
    
    # Style file uploads (optional)
    # Style params JSON and related assets (background images, fonts)
    style_files: Optional[List[StyleFileRequest]] = Field(None, description="Style files to upload (style_params JSON, backgrounds, fonts)")

    # Non-interactive mode
    non_interactive: bool = Field(False, description="Skip interactive steps (lyrics review, instrumental selection)")

    # Review autonomy + backing-vocals preference (full-auto review, workstream C)
    review_mode: str = Field("auto", description="'auto' (skip review when confident) or 'always_review'")
    backing_preference: str = Field("auto", description="'auto' (retain backing where safe), 'clean', or 'review'")
    translation_language: Optional[str] = Field(None, description="Translated lyrics language code (e.g. 'es') shown beneath each line; omit for none")

    # Private (non-published) track mode
    is_private: bool = Field(False, description="Private track: Dropbox only (Tracks-NonPublished/NOMADNP), no YouTube/GDrive")

    @validator('artist', 'title', 'lyrics_artist', 'lyrics_title', 'display_artist', 'display_title')
    def normalize_text_fields(cls, v):
        """Normalize text fields to standardize Unicode characters."""
        if v is not None and isinstance(v, str):
            return normalize_text(v)
        return v


class AudioSearchResultResponse(BaseModel):
    """A single audio search result.
    
    Contains all fields needed for rich display using flacfetch's
    shared formatting functions.
    """
    index: int
    title: str
    artist: str
    provider: str  # Maps to source_name in Release
    url: Optional[str] = None  # Maps to download_url in Release (may be None for remote)
    duration: Optional[int] = None  # Maps to duration_seconds in Release
    quality: Optional[str] = None  # Stringified quality
    source_id: Optional[str] = None  # Maps to info_hash in Release
    seeders: Optional[int] = None
    target_file: Optional[str] = None
    # Additional fields for rich display (from Release.to_dict())
    year: Optional[int] = None
    label: Optional[str] = None
    edition_info: Optional[str] = None
    release_type: Optional[str] = None
    channel: Optional[str] = None  # For YouTube
    view_count: Optional[int] = None  # For YouTube
    size_bytes: Optional[int] = None
    target_file_size: Optional[int] = None
    track_pattern: Optional[str] = None
    match_score: Optional[float] = None
    # Pre-computed display fields
    formatted_size: Optional[str] = None
    formatted_duration: Optional[str] = None
    formatted_views: Optional[str] = None
    is_lossless: Optional[bool] = None
    quality_str: Optional[str] = None
    # Full quality object for Release.from_dict()
    quality_data: Optional[Dict[str, Any]] = None


class AudioSearchResponse(BaseModel):
    """Response from audio search."""
    status: str
    job_id: str
    message: str
    results: Optional[List[AudioSearchResultResponse]] = None
    results_count: int = 0
    auto_download: bool = False
    server_version: str
    # Style file upload URLs (when style_files are specified in request)
    style_upload_urls: Optional[List[StyleUploadUrl]] = None


class StandaloneSearchRequest(BaseModel):
    """Request for standalone audio search (no job created)."""
    artist: str = Field(..., description="Artist name to search for")
    title: str = Field(..., description="Song title to search for")

    @validator('artist', 'title')
    def normalize_text_fields(cls, v):
        if v is not None and isinstance(v, str):
            return normalize_text(v)
        return v


class StandaloneSearchResponse(BaseModel):
    """Response from standalone audio search."""
    search_session_id: str
    results: List[AudioSearchResultResponse]
    results_count: int


class AudioSelectRequest(BaseModel):
    """Request to select an audio source."""
    selection_index: int = Field(..., description="Index of the selected audio source from search results")
    # Optional overrides — sent from the guided flow's Customize step (Step 3)
    is_private: Optional[bool] = Field(None, description="Override privacy flag (guided flow Step 3)")
    display_artist: Optional[str] = Field(None, description="Override display artist name")
    display_title: Optional[str] = Field(None, description="Override display title")
    # Anti-mismatch guard: client may send the expected credit total it observed.
    # If the server's computed target_total differs, we return 409 so the UI can refresh.
    acknowledged_credits: Optional[int] = Field(None, description="Expected total credits after this selection (anti-mismatch guard)")


class ProvideUrlRequest(BaseModel):
    """Request to attach a YouTube/yt-dlp URL to an existing parked job."""
    url: str = Field(..., description="Audio source URL (YouTube, SoundCloud, or other yt-dlp supported site)")


class AttachUploadUrlsRequest(BaseModel):
    """Request for a signed upload URL to attach a file to an existing parked job."""
    filename: str = Field(..., description="Original filename with extension")
    content_type: str = Field("application/octet-stream", description="MIME type of the file")


class AttachUploadUrlsResponse(BaseModel):
    """Signed URL to upload an audio file for an existing job."""
    job_id: str
    gcs_path: str
    upload_url: str


class AttachUploadCompleteRequest(BaseModel):
    """Finalise an upload; gcs_path (from attach-upload-url) pins the exact file."""
    gcs_path: Optional[str] = Field(None, description="The gcs_path returned by attach-upload-url")


class AttachResponse(BaseModel):
    """Response after attaching a URL/file source to a parked job."""
    status: str
    job_id: str
    message: str


class ResearchRequest(BaseModel):
    """Request to re-run the audio search for an existing parked job.

    Both fields are optional: when a caller edits the artist/title (e.g. to fix
    a typo or shorten an over-long title that returned nothing), the corrected
    values are used for the search AND applied to the job. When omitted, the
    job's existing search terms are re-used (a plain retry of a failed search).
    """
    artist: Optional[str] = Field(None, description="Corrected artist to search + apply (blank = keep existing)")
    title: Optional[str] = Field(None, description="Corrected title to search + apply (blank = keep existing)")

    @validator('artist', 'title')
    def normalize_text_fields(cls, v):
        if v is not None and isinstance(v, str):
            return normalize_text(v)
        return v


class AudioSelectResponse(BaseModel):
    """Response from audio source selection."""
    status: str
    job_id: str
    message: str
    selected_index: int
    selected_title: str
    selected_artist: str
    selected_provider: str


def extract_request_metadata(request: Request, created_from: str = "audio_search", auth_result=None) -> Dict[str, Any]:
    """Extract metadata from request for job tracking."""
    headers = dict(request.headers)

    client_ip = headers.get('x-forwarded-for', '').split(',')[0].strip()
    if not client_ip and request.client:
        client_ip = request.client.host

    user_agent = headers.get('user-agent', '')
    environment = headers.get('x-environment', '')
    client_id = headers.get('x-client-id', '')

    # Secret-bearing headers are redacted: custom_headers is visible to the job owner.
    from backend.utils.request_helpers import collect_custom_headers
    custom_headers = collect_custom_headers(headers)

    metadata = {
        'client_ip': client_ip,
        'user_agent': user_agent,
        'environment': environment,
        'client_id': client_id,
        'server_version': VERSION,
        'created_from': created_from,
        'custom_headers': custom_headers,
    }

    # Add auth context for abuse investigation and analytics
    if auth_result is not None:
        metadata['auth_method'] = getattr(auth_result, 'auth_method', None)
        user_type = getattr(auth_result, 'user_type', None)
        metadata['user_type'] = user_type.value if hasattr(user_type, 'value') else str(user_type) if user_type else None
        remaining = getattr(auth_result, 'remaining_uses', None)
        if remaining is not None:
            metadata['credits_at_creation'] = remaining

    return metadata


def _extract_gcs_path(filepath: str) -> str:
    """
    Extract the path portion from a GCS path or gs:// URL.

    Args:
        filepath: Either a gs:// URL or a plain path

    Returns:
        The path portion (e.g., "uploads/job123/audio/file.flac")
    """
    if filepath.startswith("gs://"):
        # Format: gs://bucket/path/to/file
        parts = filepath.replace("gs://", "").split("/", 1)
        if len(parts) == 2:
            return parts[1]
    return filepath


def _validate_and_prepare_selection(
    job_id: str,
    selection_index: int,
) -> Dict[str, Any]:
    """
    Validate selection and transition job to DOWNLOADING_AUDIO state.

    Returns selection info dict with the selected result details.
    Raises HTTPException on validation errors.
    """
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=t("en", "audioSearch.jobNotFound", job_id=job_id))

    # Get search results from state_data
    search_results = job.state_data.get('audio_search_results', [])
    if not search_results:
        raise HTTPException(status_code=400, detail=t("en", "audioSearch.noSearchResults"))

    if selection_index < 0 or selection_index >= len(search_results):
        raise HTTPException(
            status_code=400,
            detail=t("en", "audioSearch.invalidSelectionIndex", selection_index=selection_index, max=len(search_results)-1)
        )

    selected = search_results[selection_index]

    # Transition to downloading state
    job_manager.transition_to_state(
        job_id=job_id,
        new_status=JobStatus.DOWNLOADING_AUDIO,
        progress=10,
        message=f"Downloading from {selected['provider']}: {selected['artist']} - {selected['title']}",
        state_data_updates={
            'selected_audio_index': selection_index,
            'selected_audio_provider': selected['provider'],
        }
    )

    # Save download params to job BEFORE attempting download
    # This enables retry even if download fails
    source_name = selected.get('provider')
    source_id = selected.get('source_id')
    target_file = selected.get('target_file')
    download_url = selected.get('url')

    job_manager.update_job(job_id, {
        'audio_source_type': 'audio_search',
        'source_name': source_name,
        'source_id': source_id,
        'target_file': target_file,
        'download_url': download_url,
    })
    logger.info(
        f"Job {job_id}: Saved download params before attempt: "
        f"source_name={source_name}, source_id={source_id}"
    )

    return {
        'selected_index': selection_index,
        'selected_title': selected['title'],
        'selected_artist': selected['artist'],
        'selected_provider': selected['provider'],
    }


async def _download_audio_and_trigger_workers(
    job_id: str,
    selection_index: int,
    audio_search_service,
) -> None:
    """
    Download audio and trigger processing workers.

    This runs as a background task after the select endpoint returns.
    Also called synchronously from the auto_download path during search.

    For remote flacfetch downloads (torrent sources), the file is downloaded
    on the flacfetch VM and uploaded directly to GCS. For local downloads
    (YouTube), the file is downloaded locally and then uploaded to GCS.
    """
    try:
        job = job_manager.get_job(job_id)
        if not job:
            logger.error(f"Job {job_id} not found during background download")
            return

        search_results = job.state_data.get('audio_search_results', [])
        selected = search_results[selection_index]
        remote_search_id = job.state_data.get('remote_search_id')

        # Get source info from selected result
        source_name = selected.get('provider')
        source_id = selected.get('source_id')
        target_file = selected.get('target_file')
        download_url = selected.get('url')

        # Route to appropriate download handler based on source type
        if source_name == 'YouTube':
            # Use YouTubeDownloadService for all YouTube downloads
            # This ensures consistent handling whether remote is configured or not
            youtube_service = get_youtube_download_service()

            if not source_id and download_url:
                # Extract video ID from URL if not in source_id
                source_id = youtube_service._extract_video_id(download_url)

            if not source_id:
                raise DownloadError(f"No video ID available for YouTube download")

            logger.info(f"YouTube download via YouTubeDownloadService: video_id={source_id}")

            try:
                audio_gcs_path = await youtube_service.download_by_id(
                    video_id=source_id,
                    job_id=job_id,
                    artist=selected.get('artist'),
                    title=selected.get('title'),
                )
                filename = os.path.basename(audio_gcs_path)
            except YouTubeDownloadError as e:
                raise DownloadError(f"YouTube download failed: {e}")

        elif source_name in ['RED', 'OPS']:
            # Torrent sources - must use remote flacfetch (async, no event loop blocking)
            flacfetch_client = get_flacfetch_client()
            if not flacfetch_client:
                raise DownloadError(
                    f"Cannot download from {source_name} without remote flacfetch service. "
                    "Configure FLACFETCH_API_URL."
                )

            gcs_destination = f"uploads/{job_id}/audio/"

            if source_id:
                logger.info(f"Torrent download via download_by_id: {source_name} ID={source_id}")
                download_id = await flacfetch_client.download_by_id(
                    source_name=source_name,
                    source_id=source_id,
                    target_file=target_file,
                    download_url=download_url,
                    gcs_path=gcs_destination,
                )
            else:
                if not remote_search_id:
                    raise DownloadError(
                        f"No source_id or remote_search_id available for {source_name} download"
                    )
                logger.info(f"Torrent download via search-based download")
                download_id = await flacfetch_client.download(
                    search_id=remote_search_id,
                    result_index=selection_index,
                    gcs_path=gcs_destination,
                )

            def log_progress(status):
                progress = status.get("progress", 0)
                speed = status.get("download_speed_kbps", 0)
                logger.debug(f"Download progress: {progress:.1f}% ({speed:.1f} KB/s)")

            final_status = await flacfetch_client.wait_for_download(
                download_id,
                timeout=600,
                progress_callback=log_progress,
            )

            filepath = final_status.get("gcs_path") or final_status.get("output_path")
            if not filepath:
                raise DownloadError("Remote download completed but no file path returned")

            audio_gcs_path = _extract_gcs_path(filepath)
            filename = os.path.basename(filepath)
            logger.info(f"Torrent download complete: {audio_gcs_path}")

        elif source_name == 'Spotify':
            # Spotify downloads - use async FlacfetchClient directly (no event loop blocking)
            flacfetch_client = get_flacfetch_client()
            if not flacfetch_client:
                raise DownloadError(
                    f"Cannot download from Spotify without remote flacfetch service. "
                    "Configure FLACFETCH_API_URL."
                )

            gcs_destination = f"uploads/{job_id}/audio/"
            logger.info(f"Spotify download: source_id={source_id}")

            download_id = await flacfetch_client.download_by_id(
                source_name=source_name,
                source_id=source_id,
                download_url=download_url,
                gcs_path=gcs_destination,
            )

            def log_progress(status):
                progress = status.get("progress", 0)
                speed = status.get("download_speed_kbps", 0)
                logger.debug(f"Download progress: {progress:.1f}% ({speed:.1f} KB/s)")

            final_status = await flacfetch_client.wait_for_download(
                download_id,
                timeout=600,
                progress_callback=log_progress,
            )

            filepath = final_status.get("gcs_path") or final_status.get("output_path")
            if not filepath:
                raise DownloadError("Remote download completed but no file path returned")

            audio_gcs_path = _extract_gcs_path(filepath)
            filename = os.path.basename(filepath)
            logger.info(f"Spotify download complete: {audio_gcs_path}")

        else:
            # Unknown source - try generic download (run sync code in thread to avoid blocking)
            logger.warning(f"Unknown source type: {source_name}, attempting generic download")
            temp_dir = tempfile.mkdtemp(prefix=f"audio_download_{job_id}_")

            try:
                result = await asyncio.to_thread(
                    audio_search_service.download,
                    result_index=selection_index,
                    output_dir=temp_dir,
                    remote_search_id=remote_search_id,
                )

                filename = os.path.basename(result.filepath)
                audio_gcs_path = f"uploads/{job_id}/audio/{filename}"

                content_type, _ = mimetypes.guess_type(result.filepath)
                with open(result.filepath, 'rb') as f:
                    storage_service.upload_fileobj(
                        f,
                        audio_gcs_path,
                        content_type=content_type or 'application/octet-stream'
                    )

                logger.info(f"Generic download uploaded to GCS: {audio_gcs_path}")
            finally:
                # Clean up temp files
                try:
                    if os.path.exists(temp_dir):
                        import shutil
                        shutil.rmtree(temp_dir)
                except Exception as e:
                    logger.warning(f"Failed to clean up temp files: {e}")

        # Update job with GCS path
        job_manager.update_job(job_id, {
            'input_media_gcs_path': audio_gcs_path,
            'filename': filename,
        })

        # Transition from DOWNLOADING_AUDIO to DOWNLOADING and trigger workers
        # Note: Can't use start_job_processing() here because that expects PENDING status,
        # but we're in DOWNLOADING_AUDIO state from the audio search flow.
        job_manager.transition_to_state(
            job_id=job_id,
            new_status=JobStatus.DOWNLOADING,
            progress=15,
            message="Audio downloaded, starting processing"
        )

        # Trigger workers directly
        worker_service = get_worker_service()
        await asyncio.gather(
            worker_service.trigger_audio_worker(job_id),
            worker_service.trigger_lyrics_worker(job_id)
        )

    except (DownloadError, FlacfetchServiceError) as e:
        logger.error(f"Download failed for job {job_id}: {e}")
        job_manager.fail_job(job_id, f"Audio download failed: {e}")
    except Exception as e:
        logger.error(f"Download failed for job {job_id}: {e}", exc_info=True)
        job_manager.fail_job(job_id, f"Audio download failed: {e}")


def _build_result_response(r: AudioSearchResult) -> AudioSearchResultResponse:
    """Serialize an AudioSearchResult into the rich API response shape.

    raw_result may be a dict (remote flacfetch API) or a Release object
    (local flacfetch); both expose the same enriched display fields.
    Shared by the search, standalone-search, and re-search endpoints so the
    result shape stays identical across all three.
    """
    raw_dict: Dict[str, Any] = {}
    if r.raw_result:
        if isinstance(r.raw_result, dict):
            raw_dict = r.raw_result
        else:
            try:
                raw_dict = r.raw_result.to_dict()
            except AttributeError:
                pass  # Not a Release object

    return AudioSearchResultResponse(
        index=r.index,
        title=r.title,
        artist=r.artist,
        provider=r.provider,
        url=r.url,
        duration=r.duration,
        quality=r.quality,
        source_id=r.source_id,
        seeders=raw_dict.get('seeders') or r.seeders,
        target_file=raw_dict.get('target_file') or r.target_file,
        year=raw_dict.get('year'),
        label=raw_dict.get('label'),
        edition_info=raw_dict.get('edition_info'),
        release_type=raw_dict.get('release_type'),
        channel=raw_dict.get('channel'),
        view_count=raw_dict.get('view_count'),
        size_bytes=raw_dict.get('size_bytes'),
        target_file_size=raw_dict.get('target_file_size'),
        track_pattern=raw_dict.get('track_pattern'),
        match_score=raw_dict.get('match_score'),
        formatted_size=raw_dict.get('formatted_size'),
        formatted_duration=raw_dict.get('formatted_duration'),
        formatted_views=raw_dict.get('formatted_views'),
        is_lossless=raw_dict.get('is_lossless'),
        quality_str=raw_dict.get('quality_str'),
        # Remote API uses 'quality_data', local uses 'quality' for the dict
        quality_data=raw_dict.get('quality_data') or raw_dict.get('quality'),
    )


@router.post("/audio-search/search", response_model=AudioSearchResponse)
async def search_audio(
    request: Request,
    background_tasks: BackgroundTasks,
    body: AudioSearchRequest,
    auth_result: AuthResult = Depends(require_auth)
):
    """
    Search for audio by artist and title, creating a new job.

    This endpoint:
    1. Creates a job in PENDING state
    2. Searches for audio using flacfetch
    3. Either returns search results for user selection, or
    4. If auto_download=True, automatically selects best and starts processing

    Use cases:
    - Interactive mode (default): Returns results, user calls /select endpoint
    - Auto mode (auto_download=True): Automatically selects and downloads best
    """
    locale = get_locale_from_request(request)

    # Check tenant feature flag
    tenant_config = get_tenant_config_from_request(request)
    if tenant_config and not tenant_config.features.audio_search:
        raise HTTPException(
            status_code=403,
            detail=t(locale, "audioSearch.notEnabled")
        )

    try:
        # Apply default distribution settings
        settings = get_settings()
        effective_dropbox_path = body.dropbox_path or settings.default_dropbox_path
        effective_gdrive_folder_id = body.gdrive_folder_id or settings.default_gdrive_folder_id
        effective_discord_webhook_url = body.discord_webhook_url or settings.default_discord_webhook_url

        # Apply defaults for YouTube/Dropbox distribution (for web service)
        # Use explicit value if provided, otherwise fall back to server default
        effective_enable_youtube_upload = body.enable_youtube_upload if body.enable_youtube_upload is not None else settings.default_enable_youtube_upload
        effective_brand_prefix = body.brand_prefix or settings.default_brand_prefix
        effective_youtube_description = body.youtube_description or settings.default_youtube_description

        # Validate credentials if distribution services are requested
        invalid_services = []
        credential_manager = get_credential_manager()

        if effective_enable_youtube_upload:
            result = await asyncio.to_thread(credential_manager.check_youtube_credentials)
            if result.status != CredentialStatus.VALID:
                invalid_services.append(f"youtube ({result.message})")
        
        if effective_dropbox_path:
            result = await asyncio.to_thread(credential_manager.check_dropbox_credentials)
            if result.status != CredentialStatus.VALID:
                invalid_services.append(f"dropbox ({result.message})")
        
        if effective_gdrive_folder_id:
            result = await asyncio.to_thread(credential_manager.check_gdrive_credentials)
            if result.status != CredentialStatus.VALID:
                invalid_services.append(f"gdrive ({result.message})")
        
        if invalid_services:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "credentials_invalid",
                    "message": f"Distribution services need re-authorization: {', '.join(invalid_services)}",
                    "invalid_services": invalid_services,
                }
            )
        
        # Extract request metadata (includes auth context + search query info)
        request_metadata = extract_request_metadata(request, created_from="audio_search", auth_result=auth_result)
        request_metadata['search_query'] = {'artist': body.artist, 'title': body.title}

        # Apply default theme if none specified
        # This ensures all karaoke videos use the Nomad theme by default
        effective_theme_id = body.theme_id
        if effective_theme_id is None:
            theme_service = get_theme_service()
            effective_theme_id = theme_service.get_default_theme_id()
            if effective_theme_id:
                logger.info(f"Applying default theme: {effective_theme_id}")

        # Resolve CDG/TXT defaults based on theme
        resolved_cdg, resolved_txt = resolve_cdg_txt_defaults(
            effective_theme_id, body.enable_cdg, body.enable_txt
        )

        # Use authenticated user's email
        effective_user_email = auth_result.user_email

        # Determine display values - use display_* if provided, otherwise fall back to search values
        # Display values are used for title screens, filenames, YouTube, etc.
        # Search values (body.artist, body.title) are used for audio search
        effective_display_artist = body.display_artist.strip() if body.display_artist else body.artist
        effective_display_title = body.display_title.strip() if body.display_title else body.title

        # Create job
        job_create = JobCreate(
            artist=effective_display_artist,  # Display value for title screens, filenames
            title=effective_display_title,    # Display value for title screens, filenames
            theme_id=effective_theme_id,
            color_overrides=body.color_overrides or {},
            enable_cdg=resolved_cdg,
            enable_txt=resolved_txt,
            brand_prefix=effective_brand_prefix,
            enable_youtube_upload=effective_enable_youtube_upload,
            youtube_description=effective_youtube_description,
            youtube_description_template=effective_youtube_description,  # video_worker reads this field
            discord_webhook_url=effective_discord_webhook_url,
            dropbox_path=effective_dropbox_path,
            gdrive_folder_id=effective_gdrive_folder_id,
            user_email=effective_user_email,
            lyrics_artist=body.lyrics_artist,
            lyrics_title=body.lyrics_title,
            subtitle_offset_ms=body.subtitle_offset_ms,
            clean_instrumental_model=body.clean_instrumental_model,
            backing_vocals_models=body.backing_vocals_models,
            other_stems_models=body.other_stems_models,
            audio_search_artist=body.artist,
            audio_search_title=body.title,
            auto_download=body.auto_download,
            request_metadata=request_metadata,
            non_interactive=body.non_interactive,
            review_mode=body.review_mode,
            backing_preference=body.backing_preference,
            translation_language=body.translation_language,
            is_private=body.is_private,
            # Tenant scoping
            tenant_id=tenant_config.id if tenant_config else "",
            locale=get_full_locale_from_request(request),
        )
        from backend.api.routes.file_upload import _require_theme_exists
        _require_theme_exists(
            effective_theme_id, locale, tenant_config=tenant_config, is_admin=auth_result.is_admin
        )
        job = job_manager.create_job(job_create, is_admin=auth_result.is_admin)
        job_id = job.job_id

        # Trace attributes for observability
        add_span_attribute("job_id", job_id)
        add_span_attribute("job.source", "audio_search")
        add_span_attribute("job.is_private", body.is_private)

        logger.info(f"Created job {job_id} for audio search: {body.artist} - {body.title}")
        
        # Update job with audio search fields
        job_manager.update_job(job_id, {
            'audio_search_artist': body.artist,
            'audio_search_title': body.title,
            'auto_download': body.auto_download,
        })

        # If theme is set and no custom style files are being uploaded, prepare theme style now
        # This copies the theme's style_params.json to the job folder so LyricsTranscriber
        # can access the style configuration for preview videos
        if effective_theme_id and not body.style_files:
            from backend.api.routes.file_upload import _prepare_theme_for_job
            try:
                style_params_path, theme_style_assets, youtube_desc = await asyncio.to_thread(
                    _prepare_theme_for_job, job_id, effective_theme_id, body.color_overrides
                )
                theme_update = {
                    'style_params_gcs_path': style_params_path,
                    'style_assets': theme_style_assets,
                }
                if youtube_desc and not effective_youtube_description:
                    theme_update['youtube_description_template'] = youtube_desc
                job_manager.update_job(job_id, theme_update)
                logger.info(f"Applied theme '{effective_theme_id}' to job {job_id}")
            except Exception as e:
                logger.warning(f"Failed to prepare theme '{effective_theme_id}' for job {job_id}: {e}")
                # Continue without theme - job can still be processed with defaults

        # Handle style file uploads if provided
        style_upload_urls: List[StyleUploadUrl] = []
        style_assets = {}
        
        if body.style_files:
            logger.info(f"Processing {len(body.style_files)} style file uploads for job {job_id}")
            
            for file_info in body.style_files:
                # Validate file type
                if file_info.file_type not in STYLE_FILE_TYPES:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid file type '{file_info.file_type}'. Must be one of: {', '.join(STYLE_FILE_TYPES.keys())}"
                    )
                
                # Validate extension
                ext = Path(file_info.filename).suffix.lower()
                allowed_exts = STYLE_FILE_TYPES[file_info.file_type]
                if ext not in allowed_exts:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid extension '{ext}' for {file_info.file_type}. Allowed: {', '.join(allowed_exts)}"
                    )
                
                # Generate GCS path
                if file_info.file_type == 'style_params':
                    gcs_path = f"jobs/{job_id}/style/style_params.json"
                else:
                    # style_intro_background -> intro_background, etc.
                    asset_key = file_info.file_type.replace('style_', '')
                    gcs_path = f"jobs/{job_id}/style/{asset_key}{ext}"
                
                # Generate signed upload URL
                signed_url = storage_service.generate_signed_upload_url(
                    gcs_path,
                    content_type=file_info.content_type,
                    expiration_minutes=60
                )
                
                style_upload_urls.append(StyleUploadUrl(
                    file_type=file_info.file_type,
                    gcs_path=gcs_path,
                    upload_url=signed_url
                ))
                
                # Track the expected asset paths
                if file_info.file_type == 'style_params':
                    style_assets['style_params'] = gcs_path
                else:
                    asset_key = file_info.file_type.replace('style_', '')
                    style_assets[asset_key] = gcs_path
            
            # Update job with style asset expectations
            style_update = {'style_assets': style_assets}
            if 'style_params' in style_assets:
                style_update['style_params_gcs_path'] = style_assets['style_params']
            job_manager.update_job(job_id, style_update)
            
            logger.info(f"Generated {len(style_upload_urls)} style upload URLs for job {job_id}")
        
        # Transition to searching state
        job_manager.transition_to_state(
            job_id=job_id,
            new_status=JobStatus.SEARCHING_AUDIO,
            progress=5,
            message=f"Searching for: {body.artist} - {body.title}"
        )
        
        # Perform search
        audio_search_service = get_audio_search_service()
        
        try:
            search_results = await audio_search_service.search_async(body.artist, body.title)
        except NoResultsError as e:
            job_manager.fail_job(job_id, f"No audio sources found for: {body.artist} - {body.title}")
            raise HTTPException(
                status_code=404,
                detail={
                    "error": "no_results",
                    "message": str(e),
                    "job_id": job_id,
                }
            )
        except AudioSearchError as e:
            job_manager.fail_job(job_id, f"Audio search failed: {e}")
            raise HTTPException(status_code=500, detail=f"Search failed: {e}")
        
        # Store results in job state_data, including remote_search_id if available
        results_dicts = [r.to_dict() for r in search_results]
        # Dotted paths MERGE into state_data (keeps create_job's credits_charged /
        # payment_bypassed — never replace the whole map after create_job).
        state_data_update = {
            'state_data.audio_search_results': results_dicts,
            'state_data.audio_search_count': len(results_dicts),
        }
        # Store remote_search_id for use during download (important for concurrent requests)
        if audio_search_service.last_remote_search_id:
            state_data_update['state_data.remote_search_id'] = audio_search_service.last_remote_search_id
        job_manager.update_job(job_id, state_data_update)
        
        # If auto_download, select best and start processing
        if body.auto_download:
            # select_best can lazily import flacfetch.core.manager -> yt_dlp (~11s on
            # a fresh instance): keep it off the loop.
            best_index = await asyncio.to_thread(audio_search_service.select_best, search_results)

            logger.info(f"Auto-download enabled, selecting result {best_index}")

            selection_info = _validate_and_prepare_selection(
                job_id=job_id,
                selection_index=best_index,
            )

            # Trigger audio download as a Cloud Run Job (survives instance shutdown)
            worker_service = get_worker_service()
            triggered = await worker_service.trigger_audio_download_worker(job_id)
            if not triggered:
                job_manager.fail_job(job_id, "Failed to trigger audio download worker")
                raise HTTPException(status_code=500, detail="Failed to trigger audio download worker")

            return AudioSearchResponse(
                status="success",
                job_id=job_id,
                message=f"Audio found and download started: {selection_info['selected_artist']} - {selection_info['selected_title']} ({selection_info['selected_provider']})",
                results=None,  # Don't return results in auto mode
                results_count=len(search_results),
                auto_download=True,
                server_version=VERSION,
                style_upload_urls=style_upload_urls if style_upload_urls else None,
            )
        
        # Interactive mode: return results for user selection
        job_manager.transition_to_state(
            job_id=job_id,
            new_status=JobStatus.AWAITING_AUDIO_SELECTION,
            progress=10,
            message=f"Found {len(search_results)} audio sources. Waiting for selection."
        )
        
        # Convert to response format with full Release data for rich display
        result_responses = [_build_result_response(r) for r in search_results]

        return AudioSearchResponse(
            status="awaiting_selection",
            job_id=job_id,
            message=f"Found {len(search_results)} audio sources. Call /api/audio-search/{job_id}/select to choose one.",
            results=result_responses,
            results_count=len(search_results),
            auto_download=False,
            server_version=VERSION,
            style_upload_urls=style_upload_urls if style_upload_urls else None,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        if isinstance(e, InsufficientCreditsError):
            raise
        logger.error(f"Error in audio search: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/audio-search/search-standalone", response_model=StandaloneSearchResponse)
async def search_audio_standalone(
    request: Request,
    body: StandaloneSearchRequest,
    auth_result: AuthResult = Depends(require_auth)
):
    """
    Search for audio by artist and title WITHOUT creating a job.

    Returns a search session ID and results. Call POST /api/jobs/create-from-search
    with the session ID and selected result index to create the actual job.

    Credits are checked here (early feedback) but NOT deducted — deduction
    happens when the job is created via create-from-search.
    """
    locale = get_locale_from_request(request)

    # Check tenant feature flag
    tenant_config = get_tenant_config_from_request(request)
    if tenant_config and not tenant_config.features.audio_search:
        raise HTTPException(
            status_code=403,
            detail=t(locale, "audioSearch.notEnabled")
        )

    try:
        user_email = auth_result.user_email
        if not user_email:
            raise HTTPException(status_code=401, detail="Authentication required")

        # Credit check — give early feedback but do NOT deduct here
        if not auth_result.is_admin:
            from backend.services.user_service import get_user_service
            user_service = get_user_service()
            if not user_service.has_credits(user_email):
                raise credits_error(user_service.check_credits(user_email))

        # Perform the search (runs in thread to avoid blocking the event loop)
        audio_search_service = get_audio_search_service()
        try:
            search_results = await audio_search_service.search_async(body.artist, body.title)
        except NoResultsError:
            # No results is a normal outcome — return empty list, not an error
            search_results = []
        except AudioSearchError as e:
            raise HTTPException(status_code=500, detail=f"Search failed: {e}")

        # Build result response objects
        result_responses: List[AudioSearchResultResponse] = [
            _build_result_response(r) for r in search_results
        ]
        results_dicts: List[Dict[str, Any]] = [r.to_dict() for r in search_results]

        # Store session in Firestore (TTL: 7 days)
        # Long TTL so users who leave a tab open mid-flow don't hit "Search expired".
        # Sessions are tiny docs (~2 KB) and cleaned up by Firestore TTL policy.
        session_id = str(uuid.uuid4())
        now = datetime.utcnow()
        session_data = {
            'session_id': session_id,
            'user_email': user_email,
            'tenant_id': tenant_config.id if tenant_config else None,
            'artist': body.artist,
            'title': body.title,
            'results': results_dicts,
            'remote_search_id': audio_search_service.last_remote_search_id,
            'created_at': now.isoformat(),
            'ttl_expiry': now + timedelta(days=7),
        }
        firestore_service = FirestoreService()
        firestore_service.create_search_session(session_data)

        logger.info(
            f"Standalone search complete for {body.artist} - {body.title}: "
            f"{len(search_results)} results, session={session_id}"
        )

        return StandaloneSearchResponse(
            search_session_id=session_id,
            results=result_responses,
            results_count=len(result_responses),
        )

    except HTTPException:
        raise
    except InsufficientCreditsError:
        raise
    except Exception as e:
        logger.error(f"Error in standalone audio search: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/audio-search/{job_id}/results")
def get_audio_search_results(
    job_id: str,
    auth_result: AuthResult = Depends(require_auth)
):
    """
    Get audio search results for a job.
    
    Returns the cached search results so user can select one.
    """
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=t("en", "audioSearch.jobNotFound", job_id=job_id))

    search_results = job.state_data.get('audio_search_results', [])

    if not search_results:
        raise HTTPException(
            status_code=400,
            detail=t("en", "audioSearch.noSearchResults")
        )
    
    return {
        "status": "success",
        "job_id": job_id,
        "job_status": job.status,
        "artist": job.audio_search_artist or job.artist,
        "title": job.audio_search_title or job.title,
        "results": search_results,
        "results_count": len(search_results),
    }


@router.post("/audio-search/{job_id}/research", response_model=AudioSearchResponse)
async def research_audio(
    job_id: str,
    request: Request,
    body: ResearchRequest,
    auth_result: AuthResult = Depends(require_auth),
):
    """
    Re-run the audio search for an existing job that is awaiting selection.

    Handles the dead-end where a search returned nothing (or a transient
    failure parked the job with no sources): the user can retry, or edit the
    artist/title and search again. The job stays in AWAITING_AUDIO_SELECTION;
    its cached results are replaced with the fresh ones (which may be empty —
    that is a normal outcome, returned as a 200 with an empty list, not an
    error, so the UI can offer the manual fallback).

    Editing the artist/title also applies the correction to the job's display
    artist/title (used for title screens, filenames, lyrics), so the whole
    pipeline runs on the corrected metadata.
    """
    locale = get_locale_from_request(request)
    _require_audio_search_enabled(request, locale)

    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=t(locale, "audioSearch.jobNotFound", job_id=job_id))

    if job.status != JobStatus.AWAITING_AUDIO_SELECTION:
        raise HTTPException(
            status_code=400,
            detail=f"Job is not awaiting audio selection (status: {job.status})"
        )

    # Resolve the terms to search. A non-blank edited value overrides; otherwise
    # fall back to the job's existing search terms (then its display fields).
    edited_artist = (body.artist or "").strip()
    edited_title = (body.title or "").strip()
    artist = edited_artist or job.audio_search_artist or job.artist or ""
    title = edited_title or job.audio_search_title or job.title or ""

    if not artist or not title:
        raise HTTPException(status_code=400, detail="Both artist and title are required to search")

    # Apply the edit to the job before searching so a corrected typo/title flows
    # through the rest of the pipeline (search terms + display metadata).
    prev_artist = job.audio_search_artist or job.artist
    prev_title = job.audio_search_title or job.title
    if artist != prev_artist or title != prev_title:
        job_manager.update_job(job_id, {
            'audio_search_artist': artist,
            'audio_search_title': title,
            'artist': artist,
            'title': title,
        })
        logger.info(f"[job:{job_id}] Re-search with edited terms: {artist} - {title}")

    # No status writes: the job stays in AWAITING_AUDIO_SELECTION for the whole
    # re-search. (It used to transition -> SEARCHING_AUDIO and back, which isn't
    # a valid transition, so every re-search logged two "Invalid state
    # transition" ERRORs. Not writing status also means a crashed request can't
    # strand the job in SEARCHING_AUDIO.)
    logger.info(f"[job:{job_id}] Re-searching audio: {artist} - {title}")

    audio_search_service = get_audio_search_service()
    try:
        search_results = await audio_search_service.search_async(artist, title)
    except NoResultsError:
        search_results = []
    except AudioSearchError as e:
        # Job is still awaiting selection (never left it); surface the error.
        logger.warning(f"[job:{job_id}] Re-search failed: {e}")
        raise HTTPException(status_code=502, detail=f"Search failed: {e}")

    # The search can take seconds; a selection may have landed meanwhile. Don't
    # swap the cached results out from under it (the download worker indexes
    # them by selected_audio_index).
    latest = job_manager.get_job(job_id)
    if not latest or latest.status != JobStatus.AWAITING_AUDIO_SELECTION:
        logger.info(
            f"[job:{job_id}] Job left awaiting_audio_selection during re-search "
            f"(status={latest.status if latest else 'missing'}); discarding results"
        )
        raise HTTPException(
            status_code=409,
            detail="Job is no longer awaiting audio selection",
        )

    # Replace cached results (empty is fine — the UI offers the manual fallback).
    results_dicts = [r.to_dict() for r in search_results]
    remote_id = getattr(audio_search_service, "last_remote_search_id", None)
    job_manager.update_job(job_id, {
        'state_data.audio_search_results': results_dicts,
        'state_data.audio_search_count': len(results_dicts),
        # Overwrite (or clear) the stale remote_search_id from the prior search.
        'state_data.remote_search_id': remote_id,
    })

    logger.info(f"[job:{job_id}] Re-search found {len(results_dicts)} audio sources")

    return AudioSearchResponse(
        status="awaiting_selection",
        job_id=job_id,
        message=f"Re-search complete: {len(results_dicts)} audio sources.",
        results=[_build_result_response(r) for r in search_results],
        results_count=len(results_dicts),
        auto_download=False,
        server_version=VERSION,
    )


# Audio formats accepted by the manual file-upload fallback (case-insensitive).
_AUDIO_UPLOAD_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".ogg"}

# Upper bound on an inline (non-YouTube) URL download so a hung yt-dlp fetch can
# never leave a parked job stuck in DOWNLOADING_AUDIO. Kept under typical proxy
# request timeouts; YouTube URLs bypass this via the async download worker.
URL_DOWNLOAD_TIMEOUT_SECONDS = 240


def _require_audio_search_enabled(request: Request, locale: str) -> None:
    """Apply the tenant `audio_search` feature gate (mirrors /search).

    White-label portals that don't offer audio search must not be able to drive
    the recovery endpoints (re-search / provide-url / upload) either.
    """
    tenant_config = get_tenant_config_from_request(request)
    if tenant_config and not tenant_config.features.audio_search:
        raise HTTPException(status_code=403, detail=t(locale, "audioSearch.notEnabled"))


def _require_awaiting_selection(job_id: str, locale: str):
    """Load a job and assert it is parked awaiting audio selection.

    Shared guard for the manual-fallback endpoints (URL / file upload). Returns
    the job or raises 404 (missing) / 400 (wrong state).

    Note: like the sibling /select endpoint (which Bulk Mode already relies on),
    this does not enforce per-user job ownership — bulk jobs are owned by a
    service account, so a per-user check here would lock the real submitter out
    of recovering their own parked job. Ownership hardening, if desired, must be
    applied uniformly across the whole audio-search surface, not just here.
    """
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=t(locale, "audioSearch.jobNotFound", job_id=job_id))
    if job.status != JobStatus.AWAITING_AUDIO_SELECTION:
        raise HTTPException(
            status_code=400,
            detail=f"Job is not awaiting audio selection (status: {job.status})"
        )
    return job


@router.post("/audio-search/{job_id}/provide-url", response_model=AttachResponse)
async def provide_url_for_job(
    job_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    body: ProvideUrlRequest,
    auth_result: AuthResult = Depends(require_auth),
):
    """
    Attach a YouTube/yt-dlp URL to a parked job and start processing.

    The manual escape hatch when audio search finds nothing usable: the user
    pastes a source URL for a job already in AWAITING_AUDIO_SELECTION. The job
    was already created and charged, so we do NOT create a new job or deduct
    base credits — the post-download duration reconcile handles final billing.

    YouTube URLs are handed to the async audio-download Cloud Run Job (survives
    request/instance shutdown, no long-blocking request). Generic yt-dlp URLs are
    downloaded inline (the worker has no generic path) but bounded by a timeout so
    a slow/hung download can never strand the job in DOWNLOADING_AUDIO.
    """
    locale = get_locale_from_request(request)
    _require_audio_search_enabled(request, locale)
    # Validation helpers live in file_upload; import lazily to avoid a heavy
    # import at module load (and any import cycle).
    from backend.api.routes.file_upload import (
        _is_youtube_url,
        _validate_url,
        _unsupported_url_platform,
        _drm_unsupported_detail,
    )

    job = _require_awaiting_selection(job_id, locale)
    await asyncio.to_thread(ensure_can_start_job, job, is_admin=auth_result.is_admin)

    url = (body.url or "").strip()

    # Reject DRM-protected streaming links (Apple Music, Spotify, Tidal, …) upfront.
    unsupported_platform = _unsupported_url_platform(url)
    if unsupported_platform:
        raise HTTPException(status_code=400, detail=_drm_unsupported_detail(locale, unsupported_platform))

    if not _validate_url(url):
        raise HTTPException(
            status_code=400,
            detail="Invalid URL. Please provide a valid YouTube, Vimeo, SoundCloud, or other supported video URL."
        )

    youtube_service = get_youtube_download_service()
    is_youtube = _is_youtube_url(url)

    # For YouTube URLs, check availability early (geo/private/removed/bot/age).
    if is_youtube:
        availability = await youtube_service.check_availability(url)
        if availability and not availability.get("available"):
            if availability.get("is_geo_restricted"):
                detail = ("This YouTube video is not available in our server's region. "
                          "Try using a different source for this song.")
            elif availability.get("is_private"):
                detail = "This YouTube video is private and cannot be downloaded."
            elif availability.get("is_removed"):
                detail = "This YouTube video has been removed and cannot be downloaded."
            elif availability.get("is_bot_blocked"):
                detail = ("We're temporarily unable to access YouTube to download this video. "
                          "Please try again in a few minutes, or search for this song from another source.")
            elif availability.get("is_age_restricted"):
                detail = "This YouTube video is age-restricted and cannot be downloaded."
            else:
                detail = f"This YouTube video is unavailable: {availability.get('error', 'unknown error')}"
            raise HTTPException(status_code=400, detail=detail)

    # Point the job at the URL source and enter the download state. The
    # audio-download worker (and generic inline path below) read these fields
    # when selected_audio_index is unset (which it is for a parked job).
    job_manager.update_job(job_id, {
        'audio_source_type': 'url',
        'url': url,
        'source_name': 'YouTube' if is_youtube else 'url',
        'source_id': youtube_service._extract_video_id(url) if is_youtube else None,
        'download_url': url,
        # a stale earlier selection would otherwise win over the pasted URL in the worker
        'state_data.selected_audio_index': None,
    })
    job_manager.transition_to_state(
        job_id=job_id,
        new_status=JobStatus.DOWNLOADING_AUDIO,
        progress=10,
        message=f"Downloading from provided URL: {job.artist} - {job.title}",
        raise_on_invalid=False,
    )

    def _requeue(msg: str) -> None:
        job_manager.transition_to_state(
            job_id=job_id,
            new_status=JobStatus.AWAITING_AUDIO_SELECTION,
            progress=10,
            message=msg,
            raise_on_invalid=False,
        )

    if is_youtube:
        # Async: the Cloud Run download job downloads + reconciles + triggers
        # workers itself, so the request returns immediately.
        worker_service = get_worker_service()
        triggered = await worker_service.trigger_audio_download_worker(job_id)
        if not triggered:
            _requeue("Couldn't start the download. Please try again.")
            raise HTTPException(status_code=502, detail="Failed to trigger audio download worker")
        return AttachResponse(status="success", job_id=job_id, message="URL accepted, download started")

    # Generic yt-dlp URL: no async worker path exists, so download inline —
    # bounded so a hung download can't strand the job in DOWNLOADING_AUDIO.
    try:
        audio_gcs_path = await asyncio.wait_for(
            youtube_service.download(url=url, job_id=job_id, artist=job.artist, title=job.title),
            timeout=URL_DOWNLOAD_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        _requeue("That download took too long. Try another URL or search again.")
        raise HTTPException(status_code=504, detail="Download timed out")
    except YouTubeDownloadError as e:
        _requeue("Download from that URL failed. Try another URL or search again.")
        raise HTTPException(status_code=502, detail=f"Download failed: {e}")

    job_manager.update_job(job_id, {
        'input_media_gcs_path': audio_gcs_path,
        'filename': os.path.basename(audio_gcs_path),
    })

    # start_job_processing transitions DOWNLOADING_AUDIO → DOWNLOADING, runs the
    # duration reconcile (final billing), and triggers audio + lyrics workers.
    background_tasks.add_task(
        job_manager.start_job_processing, job_id, 15,
        "Audio downloaded, starting processing",
    )

    return AttachResponse(status="success", job_id=job_id, message="URL accepted, download complete, processing started")


@router.post("/audio-search/{job_id}/attach-upload-url", response_model=AttachUploadUrlsResponse)
def attach_upload_url(
    job_id: str,
    request: Request,
    body: AttachUploadUrlsRequest,
    auth_result: AuthResult = Depends(require_auth),
):
    """
    Issue a signed GCS upload URL to attach an audio file to a parked job.

    Step 1 of the manual file-upload fallback: the client PUTs the file to the
    returned URL, then calls /attach-upload-complete. No job is created here.
    """
    locale = get_locale_from_request(request)
    _require_audio_search_enabled(request, locale)
    job = _require_awaiting_selection(job_id, locale)
    ensure_can_start_job(job, is_admin=auth_result.is_admin)

    # Normalise Windows separators before basename so "..\\evil.exe" can't be
    # stored verbatim, then validate the extension against the audio allow-list.
    raw = (body.filename or "").strip().replace("\\", "/")
    filename = os.path.basename(raw) or "audio"
    ext = os.path.splitext(filename)[1].lower()
    if ext not in _AUDIO_UPLOAD_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported audio format. Use MP3, WAV, FLAC, M4A, or OGG.",
        )

    gcs_path = f"uploads/{job_id}/audio/{filename}"
    upload_url = storage_service.generate_signed_upload_url(
        gcs_path, content_type=body.content_type or "application/octet-stream", expiration_minutes=60,
    )
    return AttachUploadUrlsResponse(job_id=job_id, gcs_path=gcs_path, upload_url=upload_url)


@router.post("/audio-search/{job_id}/attach-upload-complete", response_model=AttachResponse)
def attach_upload_complete(
    job_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    body: AttachUploadCompleteRequest = AttachUploadCompleteRequest(),
    auth_result: AuthResult = Depends(require_auth),
):
    """
    Finalise a file upload attached to a parked job and start processing.

    Step 2 of the manual file-upload fallback: verifies the uploaded audio landed
    in GCS, points the job at it, and starts processing. Like the URL path, the
    job was already created/charged, so no new job and no base-credit deduction.
    """
    locale = get_locale_from_request(request)
    _require_audio_search_enabled(request, locale)
    from backend.api.routes.file_upload import _select_mixed_audio_files

    job = _require_awaiting_selection(job_id, locale)
    ensure_can_start_job(job, is_admin=auth_result.is_admin)

    prefix = f"uploads/{job_id}/audio/"
    files = storage_service.list_files(prefix)
    audio_files = [f for f in files if not f.rstrip("/").endswith("/")]
    if not audio_files:
        raise HTTPException(status_code=400, detail="No uploaded audio file found. Upload the file first.")

    # Prefer the exact object the client uploaded to (from attach-upload-url),
    # validated to live under this job's prefix and to actually exist — never
    # trust an arbitrary client path, and don't depend on list ordering.
    requested = (body.gcs_path or "").strip()
    if requested:
        if not requested.startswith(prefix) or requested not in audio_files:
            raise HTTPException(status_code=400, detail="Uploaded file not found for this job.")
        audio_gcs_path = requested
    else:
        selected = _select_mixed_audio_files(audio_files)
        audio_gcs_path = selected[0] if isinstance(selected, list) and selected else (selected or audio_files[0])

    job_manager.update_job(job_id, {
        'audio_source_type': 'upload',
        'input_media_gcs_path': audio_gcs_path,
        'filename': os.path.basename(audio_gcs_path),
    })

    job_manager.transition_to_state(
        job_id=job_id,
        new_status=JobStatus.DOWNLOADING_AUDIO,
        progress=10,
        message=f"File uploaded: {job.artist} - {job.title}",
        raise_on_invalid=False,
    )

    background_tasks.add_task(
        job_manager.start_job_processing, job_id, 15,
        "File uploaded, starting processing",
    )

    return AttachResponse(status="success", job_id=job_id, message="Upload accepted, processing started")


@router.post("/audio-search/{job_id}/select", response_model=AudioSelectResponse)
async def select_audio_source(
    job_id: str,
    background_tasks: BackgroundTasks,
    body: AudioSelectRequest,
    auth_result: AuthResult = Depends(require_auth)
):
    """
    Select an audio source and start job processing.

    This endpoint returns immediately after validating the selection and
    transitioning the job to DOWNLOADING_AUDIO state. The actual download
    runs as a background task so the UI can close the selection dialog
    without waiting for the download to complete.
    """
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=t("en", "audioSearch.jobNotFound", job_id=job_id))

    # Verify job is awaiting selection
    if job.status != JobStatus.AWAITING_AUDIO_SELECTION:
        raise HTTPException(
            status_code=400,
            detail=f"Job is not awaiting audio selection (status: {job.status})"
        )

    # Charged at creation, so a short track owes nothing below: check here that a
    # refund hasn't taken the owner's balance below zero since.
    await asyncio.to_thread(ensure_can_start_job, job, is_admin=auth_result.is_admin)

    # Get search service instance
    # Note: With download_by_id, we no longer need to re-search to populate the cache.
    # The source_id stored in job.state_data['audio_search_results'] is sufficient.
    audio_search_service = get_audio_search_service()

    # Apply optional overrides from guided flow Step 3 (Customize)
    # These fields are set AFTER the job is created (Step 2), so they must be
    # patched here before the pipeline starts.
    overrides = {}
    if body.is_private is not None:
        overrides["is_private"] = body.is_private
    if body.display_artist is not None:
        overrides["display_artist"] = body.display_artist
    if body.display_title is not None:
        overrides["display_title"] = body.display_title
    if overrides:
        job_manager.update_job(job_id, overrides)
        logger.info(f"[job:{job_id}] Applied selection overrides: {list(overrides.keys())}")

    # Validate search results exist in job state_data
    search_results = job.state_data.get('audio_search_results', [])
    if not search_results:
        raise HTTPException(status_code=400, detail="No search results cached for this job")

    # -------------------------------------------------------------------------
    # Duration-based pricing: charge the DELTA before triggering any download.
    # -------------------------------------------------------------------------
    # The selected result may carry a duration field (seconds as int).
    selected_result = search_results[body.selection_index] if 0 <= body.selection_index < len(search_results) else {}
    duration = selected_result.get('duration')  # int seconds, or None

    # Hard ceiling: reject inputs over 60 minutes immediately (before any state change).
    if duration is not None and is_blocked(duration):
        raise HTTPException(status_code=422, detail="Inputs over 60 minutes aren't supported")

    # Idempotency guard: if a previous /select call already applied the delta charge,
    # skip re-charging entirely.  This makes double-click / rapid-retry safe.
    # Residual race: two *truly simultaneous* requests can both read the flag as False
    # and both charge before either writes it True.  The atomic status transition in
    # _validate_and_prepare_selection() causes the second request to fail with 400,
    # so the window is tiny; any rare double-charge is recoverable via support refund.
    select_charge_applied = bool((job.state_data or {}).get('select_charge_applied', False))

    # Compute how many credits this job should total after selecting this result.
    # If duration is unknown, keep target_total == credits_charged so owed = 0.
    from backend.services.job_credits import get_credits_charged, is_payment_bypassed
    credits_charged = get_credits_charged(job)
    target_total = duration_to_credits(duration) if duration is not None else credits_charged
    # Admin / made-for-you / tenant / no-email jobs are never billed consumer
    # credits: owe nothing, and keep credits_charged at 0 so no later refund
    # pays out credits that were never debited.
    payment_bypassed = is_payment_bypassed(job)
    owed = 0 if payment_bypassed else max(0, target_total - credits_charged)

    # Anti-mismatch guard: if the client sent an expected total, verify it still matches.
    if body.acknowledged_credits is not None and body.acknowledged_credits != target_total:
        raise HTTPException(status_code=409, detail="Credit figure changed; please refresh")

    # Deduct the owed delta (or just persist duration metadata if owed == 0).
    user_email = job.user_email
    if not select_charge_applied:
        if owed > 0:
            if not user_email:
                raise HTTPException(status_code=500, detail="Job has no associated user email")
            ok, _, _ = get_user_service().deduct_credits(
                user_email,
                job_id,
                amount=owed,
                reason="job_creation",
                count_as_job_creation=False,  # job was already counted at create_job()
            )
            if not ok:
                raise HTTPException(status_code=402, detail="Insufficient credits")

        # Persist updated credit total, duration estimate, and idempotency flag.
        state_update: dict = {
            "state_data.credits_charged": 0 if payment_bypassed else target_total,
            "state_data.select_charge_applied": True,
        }
        if payment_bypassed:
            # Make legacy (flag-wiped) bypassed jobs explicit from here on.
            state_update["state_data.payment_bypassed"] = True
        if duration is not None:
            state_update["state_data.duration_estimate_seconds"] = duration
            state_update["state_data.duration_estimate_source"] = "search_metadata"
        job_manager.update_job(job_id, state_update)
    # -------------------------------------------------------------------------

    # Validate selection and transition to DOWNLOADING_AUDIO (returns immediately)
    selection_info = _validate_and_prepare_selection(
        job_id=job_id,
        selection_index=body.selection_index,
    )

    # Trigger audio download as a Cloud Run Job (survives instance shutdown)
    worker_service = get_worker_service()
    triggered = await worker_service.trigger_audio_download_worker(job_id)
    if not triggered:
        job_manager.fail_job(job_id, "Failed to trigger audio download worker")
        raise HTTPException(status_code=500, detail="Failed to trigger audio download worker")

    return AudioSelectResponse(
        status="success",
        job_id=job_id,
        message="Audio selected, download starting",
        selected_index=selection_info['selected_index'],
        selected_title=selection_info['selected_title'],
        selected_artist=selection_info['selected_artist'],
        selected_provider=selection_info['selected_provider'],
    )


