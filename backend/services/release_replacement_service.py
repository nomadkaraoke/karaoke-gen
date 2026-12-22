"""
Replace an old Nomad Karaoke release with a newer remake of the same song.

Andrew keeps remaking songs he first made years ago, before karaoke-gen existed.
Most of those old releases have no gen job, so the per-job "delete outputs" action
can't reach them. This service finds every published copy of the old release by its
brand code (and its YouTube video by title), shows them to an admin, and only on the
admin's explicit confirmation removes them:

- YouTube: delete the old video (default) or make it unlisted
- Google Drive public share: CDG / MP4 / MP4-720p files named ``{old} - ...``
- Dropbox: the ``{old} - ...`` folder in the release's Dropbox path
- Divebar GCS bucket: every ``files/Nomad Karaoke/*/{old} - ...`` object (720p master,
  4K MP4, CDG zip, vocals guide). kjbox mirrors the 720p folder and drops the
  deleted master on its next sync.

The old brand code is retired, NOT recycled: copies of the old file live on outside
our control (e.g. the KJ box's 4TB library drive), so the number must never point at a
different song.

Every confirmed replacement is recorded in Firestore ``release_replacements/{old}`` and
in a public manifest the KJ box downloads (``files/Nomad Karaoke/release-replacements.json``)
so it can hide the old copies and move queued singers onto the new version.
"""
import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from backend.config import settings

logger = logging.getLogger(__name__)

REPLACEMENTS_COLLECTION = "release_replacements"
NOMAD_ROOT_PREFIX = "files/Nomad Karaoke/"
MANIFEST_OBJECT = f"{NOMAD_ROOT_PREFIX}release-replacements.json"
YOUTUBE_ACTIONS = ("delete", "unlisted", "keep")

_BRAND_RE = re.compile(r"^NOMAD-(\d{4,})$")
_FILENAME_RE = re.compile(r"^(NOMAD-\d{4,}) - (.+?)(\.[A-Za-z0-9]{2,4})?$")
_YOUTUBE_ID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/))([A-Za-z0-9_-]{6,})")
_BARE_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_KARAOKE_SUFFIX_RE = re.compile(r"\s*\((?:karaoke|instrumental)[^)]*\)\s*$", re.IGNORECASE)


class ReplacementError(ValueError):
    """The request can't be carried out as asked (bad input or unsafe state)."""


def is_public_nomad_code(brand_code: Optional[str]) -> bool:
    return bool(_BRAND_RE.match((brand_code or "").strip()))


def normalize_song_key(text: Optional[str]) -> str:
    """Loose 'artist - title' key: case, accents, punctuation and spacing ignored."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def parse_youtube_video_id(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    if not value:
        return None
    match = _YOUTUBE_ID_RE.search(value)
    if match:
        return match.group(1)
    return value if _BARE_YOUTUBE_ID_RE.match(value) else None


def _parse_release_filename(name: str):
    """``NOMAD-0165 - Artist - Title.mp4`` -> (``NOMAD-0165``, ``Artist - Title``)."""
    match = _FILENAME_RE.match(name)
    if not match:
        return None, None
    return match.group(1), match.group(2)


class ReleaseReplacementService:
    def __init__(self, db=None, storage_client=None, gdrive=None, dropbox=None, youtube=None):
        self._db = db
        self._storage = storage_client
        self._gdrive = gdrive
        self._dropbox = dropbox
        self._youtube = youtube  # an authorised youtube v3 client, built lazily
        self._dropbox_listing: Dict[str, List[str]] = {}

    # ------------------------------------------------------------------ clients
    @property
    def db(self):
        if self._db is None:
            from google.cloud import firestore
            self._db = firestore.Client(project=settings.google_cloud_project)
        return self._db

    @property
    def bucket(self):
        if self._storage is None:
            from google.cloud import storage
            self._storage = storage.Client(project=settings.google_cloud_project)
        return self._storage.bucket(settings.divebar_files_bucket)

    @property
    def gdrive(self):
        if self._gdrive is None:
            from backend.services.gdrive_service import get_gdrive_service
            self._gdrive = get_gdrive_service()
        return self._gdrive

    @property
    def dropbox(self):
        if self._dropbox is None:
            from backend.services.dropbox_service import get_dropbox_service
            self._dropbox = get_dropbox_service()
        return self._dropbox

    @property
    def youtube(self):
        if self._youtube is None:
            from backend.services.youtube_backfill import build_youtube
            from backend.services.youtube_service import get_youtube_service
            creds = get_youtube_service().get_credentials_dict()
            if not creds:
                raise RuntimeError("YouTube credentials not configured")
            self._youtube = build_youtube(creds)
        return self._youtube

    # ------------------------------------------------------------- new release
    def new_release_info(self, job) -> Dict[str, Any]:
        """The replacement (this job). Raises if it isn't a finished public Nomad release."""
        state = job.state_data or {}
        brand_code = state.get("brand_code")
        if job.status != "complete":
            raise ReplacementError(f"The new version must be complete first (status: {job.status}).")
        if not is_public_nomad_code(brand_code):
            raise ReplacementError("Only public Nomad Karaoke releases (NOMAD-####) can replace an older version.")
        return {
            "job_id": job.job_id,
            "brand_code": brand_code,
            "artist": job.artist,
            "title": job.title,
            "youtube_url": state.get("youtube_url"),
            "youtube_video_id": parse_youtube_video_id(state.get("youtube_url")),
            "song_key": normalize_song_key(f"{job.artist} - {job.title}"),
        }

    def _new_release_problems(self, new: Dict[str, Any], job) -> List[str]:
        """Reasons the new version isn't fully published yet (empty = ready)."""
        state = job.state_data or {}
        problems = []
        if not new.get("youtube_video_id"):
            problems.append("The new version has no YouTube video yet.")
        if not state.get("gdrive_files"):
            problems.append("The new version isn't on Google Drive yet.")
        if not self._gcs_objects_for(new["brand_code"], subfolders=["MP4-720p"]):
            problems.append("The new version's 720p master hasn't reached the KJ box mirror yet.")
        return problems

    # -------------------------------------------------------------- inventory
    def _gcs_subfolders(self) -> List[str]:
        it = self.bucket.list_blobs(prefix=NOMAD_ROOT_PREFIX, delimiter="/")
        list(it)  # prefixes are only populated once the page is consumed
        return sorted(p[len(NOMAD_ROOT_PREFIX):].rstrip("/") for p in it.prefixes)

    def _gcs_objects_for(self, brand_code: str, subfolders: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        found = []
        for sub in subfolders if subfolders is not None else self._gcs_subfolders():
            for blob in self.bucket.list_blobs(prefix=f"{NOMAD_ROOT_PREFIX}{sub}/{brand_code} - "):
                found.append({"name": blob.name, "size": blob.size})
        return found

    def _dropbox_root(self, job) -> Optional[str]:
        return getattr(job, "dropbox_path", None) or settings.default_dropbox_path

    def _gdrive_root(self, job) -> Optional[str]:
        return getattr(job, "gdrive_folder_id", None) or settings.default_gdrive_folder_id

    def _dropbox_folders_for(self, root: str, brand_code: str) -> List[str]:
        if root not in self._dropbox_listing:
            self._dropbox_listing[root] = self.dropbox.list_folders(root)
        prefix = f"{brand_code} - "
        return [f"{root.rstrip('/')}/{name}" for name in self._dropbox_listing[root] if name.startswith(prefix)]

    def _youtube_details(self, video_ids: List[str]) -> List[Dict[str, Any]]:
        if not video_ids:
            return []
        resp = self.youtube.videos().list(part="snippet,statistics,status", id=",".join(video_ids)).execute()
        by_id = {item["id"]: item for item in resp.get("items", [])}
        out = []
        for vid in video_ids:
            item = by_id.get(vid)
            if not item:
                out.append({"video_id": vid, "found": False, "url": f"https://www.youtube.com/watch?v={vid}"})
                continue
            out.append({
                "video_id": vid,
                "found": True,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "title": item.get("snippet", {}).get("title"),
                "published_at": item.get("snippet", {}).get("publishedAt"),
                "privacy_status": item.get("status", {}).get("privacyStatus"),
                "view_count": int(item.get("statistics", {}).get("viewCount", 0) or 0),
                "comment_count": int(item.get("statistics", {}).get("commentCount", 0) or 0),
            })
        return out

    def inventory(self, job, old_brand_code: str) -> Dict[str, Any]:
        """Every copy of ``old_brand_code`` we can delete (nothing is changed).

        A search that can't run, or that looks in the wrong place, is an error, never
        "nothing there": each store must also find the NEW release, which proves the
        search reached the folder the releases live in.
        """
        result: Dict[str, Any] = {"gcs": [], "gdrive": [], "dropbox": [], "errors": []}
        self._dropbox_listing = {}  # one fresh listing per inventory
        new_code = (job.state_data or {}).get("brand_code")
        result["gcs"] = self._gcs_objects_for(old_brand_code)
        try:
            root = self._gdrive_root(job)
            if not root or not self.gdrive.is_configured:
                result["errors"].append("Google Drive isn't set up for this release, so it can't be searched.")
            else:
                result["gdrive"] = self.gdrive.find_files_by_brand_code(root, old_brand_code)
                if new_code and not self.gdrive.find_files_by_brand_code(root, new_code):
                    result["errors"].append(
                        f"Google Drive search didn't find {new_code} either, so it's looking in the wrong place.")
        except Exception as e:  # noqa: BLE001 - shown to the admin and blocks the delete
            result["errors"].append(f"Google Drive search failed: {e}")
        try:
            root = self._dropbox_root(job)
            if not root or not self.dropbox.is_configured:
                result["errors"].append("Dropbox isn't set up for this release, so it can't be searched.")
            else:
                result["dropbox"] = self._dropbox_folders_for(root, old_brand_code)
                if new_code and not self._dropbox_folders_for(root, new_code):
                    result["errors"].append(
                        f"Dropbox search didn't find {new_code} either, so it's looking in the wrong place.")
        except Exception as e:  # noqa: BLE001
            result["errors"].append(f"Dropbox search failed: {e}")
        return result

    def old_release_titles(self, inv: Dict[str, Any]) -> List[str]:
        """``Artist - Title`` of the old release, from its file names."""
        titles = []
        for obj in inv.get("gcs") or []:
            _code, rest = _parse_release_filename(obj["name"].rsplit("/", 1)[-1])
            if rest and rest not in titles:
                titles.append(rest)
        return titles

    # ------------------------------------------------------------- candidates
    def find_candidate_brand_codes(self, new: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Older public Nomad releases of the same song, from the 720p mirror listing."""
        replaced = self._replaced_codes()
        seen: Dict[str, Dict[str, Any]] = {}
        for blob in self.bucket.list_blobs(prefix=f"{settings.nomad_master_gcs_prefix.strip('/')}/"):
            base = blob.name.rsplit("/", 1)[-1]
            code, rest = _parse_release_filename(base)
            if not code or code == new["brand_code"] or code in replaced:
                continue
            if normalize_song_key(rest) == new["song_key"]:
                seen.setdefault(code, {"brand_code": code, "filename": base})
        return sorted(seen.values(), key=lambda c: c["brand_code"])

    def find_candidate_videos(self, new: Dict[str, Any]) -> List[str]:
        """Channel videos (from the Firestore catalogue) of the same song, newest excluded."""
        ids = set()
        for field, value in (("song_title", new["title"]), ("artist", new["artist"])):
            if not value:
                continue
            from google.cloud.firestore_v1.base_query import FieldFilter
            query = self.db.collection("youtube_videos").where(filter=FieldFilter(field, "==", value))
            for doc in query.stream():
                data = doc.to_dict() or {}
                if data.get("deleted") or doc.id == new.get("youtube_video_id"):
                    continue
                title = _KARAOKE_SUFFIX_RE.sub("", data.get("title") or "")
                if normalize_song_key(title) == new["song_key"]:
                    ids.add(doc.id)
        return sorted(ids)

    def _replaced_codes(self) -> set:
        try:
            return {doc.id for doc in self.db.collection(REPLACEMENTS_COLLECTION).stream()}
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not read {REPLACEMENTS_COLLECTION}: {e}")
            return set()

    # ---------------------------------------------------------------- preview
    def preview(self, job, old_brand_code: Optional[str] = None,
                youtube_video_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        new = self.new_release_info(job)
        candidates = self.find_candidate_brand_codes(new)
        candidate_videos = self.find_candidate_videos(new)

        old = (old_brand_code or "").strip().upper()
        if not old and len(candidates) == 1:
            old = candidates[0]["brand_code"]
        if old:
            self._validate_old_code(old, new)
        video_ids = self._clean_video_ids(
            candidate_videos if youtube_video_ids is None else youtube_video_ids, new
        )

        existing = None
        if old:
            snap = self.db.collection(REPLACEMENTS_COLLECTION).document(old).get()
            existing = snap.to_dict() if snap.exists else None

        return {
            "new": {k: v for k, v in new.items() if k != "song_key"},
            "new_release_problems": self._new_release_problems(new, job),
            "candidates": candidates,
            "candidate_youtube_video_ids": candidate_videos,
            "old_brand_code": old or None,
            "old": self._preview_inventory(job, old, existing) if old else None,
            "youtube_videos": self._safe_youtube_details(video_ids),
            "existing_replacement": _json_safe(existing),
            "drive_fill": self._safe_fill_plan(job, old) if old else {},
        }

    def _preview_inventory(self, job, old: str, existing: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        inv = self.inventory(job, old)
        filled = {f.get("file_id") for f in ((existing or {}).get("drive_fill") or {}).values()
                  if isinstance(f, dict)}
        inv["gdrive"] = [fid for fid in inv["gdrive"] if fid not in filled]
        return inv

    def _safe_fill_plan(self, job, old: str) -> Dict[str, str]:
        try:
            return self.drive_fill_plan(job, old)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Drive fill plan failed: {e}")
            return {}

    def _safe_youtube_details(self, video_ids: List[str]) -> List[Dict[str, Any]]:
        try:
            return self._youtube_details(video_ids)
        except Exception as e:  # noqa: BLE001 - still show the ids so the admin can act
            logger.warning(f"YouTube lookup failed for {video_ids}: {e}")
            return [{"video_id": v, "found": None, "url": f"https://www.youtube.com/watch?v={v}",
                     "error": str(e)} for v in video_ids]

    def _validate_old_code(self, old: str, new: Dict[str, Any]) -> None:
        if not is_public_nomad_code(old):
            raise ReplacementError(f"{old!r} isn't a public Nomad brand code (NOMAD-####).")
        if old == new["brand_code"]:
            raise ReplacementError("The old version can't be the new version itself.")

    def _clean_video_ids(self, raw: Iterable[str], new: Dict[str, Any]) -> List[str]:
        out = []
        for value in raw or []:
            vid = parse_youtube_video_id(value)
            if not vid:
                raise ReplacementError(f"{value!r} isn't a YouTube video link or ID.")
            if vid == new.get("youtube_video_id"):
                raise ReplacementError("That YouTube video is the new version itself.")
            if vid not in out:
                out.append(vid)
        return out

    # ---------------------------------------------------------------- execute
    def execute(self, job, old_brand_code: str, youtube_video_ids: List[str],
                youtube_action: str, admin_email: str) -> Dict[str, Any]:
        """Remove the old release's copies. Safe to re-run: it re-inventories each time."""
        new = self.new_release_info(job)
        old = (old_brand_code or "").strip().upper()
        if not old:
            raise ReplacementError("Choose the old version's brand code.")
        self._validate_old_code(old, new)
        if youtube_action not in YOUTUBE_ACTIONS:
            raise ReplacementError(f"youtube_action must be one of {', '.join(YOUTUBE_ACTIONS)}.")
        video_ids = self._clean_video_ids(youtube_video_ids, new)
        problems = self._new_release_problems(new, job)
        if problems:
            raise ReplacementError(" ".join(problems))

        ref = self.db.collection(REPLACEMENTS_COLLECTION).document(old)
        snap = ref.get()
        previous = (snap.to_dict() or {}) if snap.exists else {}
        filled_ids = {f.get("file_id") for f in (previous.get("drive_fill") or {}).values()
                      if isinstance(f, dict) and f.get("file_id")}

        inv = self.inventory(job, old)
        # Our own copies of the remake under the old number are not "old copies".
        inv["gdrive"] = [fid for fid in inv["gdrive"] if fid not in filled_ids]
        if inv["errors"]:
            # Never half-delete on a partial picture: fix the lookup and retry.
            raise ReplacementError("Couldn't list every copy of the old version: " + "; ".join(inv["errors"]))
        titles = self.old_release_titles(inv)
        if titles and not any(normalize_song_key(t) == new["song_key"] for t in titles):
            # A typo'd code would otherwise delete a different song.
            raise ReplacementError(
                f"{old} is {titles[0]}, not {new['artist']} - {new['title']}. Check the brand code.")
        if not (inv["gcs"] or inv["gdrive"] or inv["dropbox"] or (video_ids and youtube_action != "keep")):
            if not snap.exists:
                raise ReplacementError(f"Nothing published was found for {old}. Check the brand code.")

        # Fill the old number's Drive slot with copies of the remake BEFORE deleting the
        # old files, so the public share never has a gap (the validator flags gaps).
        drive_fill = self.fill_drive_slot(job, old, previous.get("drive_fill") or {})
        results: Dict[str, Any] = {
            "drive_fill": drive_fill,
            "youtube": [self._apply_youtube(vid, youtube_action) for vid in video_ids],
            "gdrive": self._delete_gdrive(inv["gdrive"]),
            "dropbox": [self._delete_dropbox(path) for path in inv["dropbox"]],
            "gcs": self._delete_gcs(inv["gcs"]),
        }
        ok = (
            all(r["status"] in ("success", "skipped") for r in results["youtube"])
            and all(r["status"] == "success" for r in results["dropbox"])
            and results["gdrive"]["status"] in ("success", "skipped")
            and results["gcs"]["status"] in ("success", "skipped")
            and all(f.get("status") in ("success", "skipped") for f in drive_fill.values())
        )
        now = datetime.now(timezone.utc)
        record = {
            "old_brand_code": old,
            "new_brand_code": new["brand_code"],
            "new_job_id": new["job_id"],
            "artist": new["artist"],
            "title": new["title"],
            "new_youtube_url": new["youtube_url"],
            "youtube_action": youtube_action,
            "youtube_video_ids": video_ids,
            "status": "complete" if ok else "partial",
            "results": results,
            "removed": {"gcs": [o["name"] for o in inv["gcs"]], "gdrive": inv["gdrive"], "dropbox": inv["dropbox"]},
            "confirmed_by": admin_email,
            "updated_at": now,
            "drive_fill": {kind: f for kind, f in drive_fill.items() if f.get("file_id")},
        }
        if not snap.exists:
            record["created_at"] = now
        # Keep every run (a re-run after a partial one only sees the leftovers).
        record["runs"] = list(previous.get("runs") or []) + [{
            "at": now, "confirmed_by": admin_email, "status": record["status"],
            "removed": record["removed"], "youtube_video_ids": video_ids, "youtube_action": youtube_action,
        }]
        ref.set(record, merge=True)
        record["manifest"] = self.publish_manifest()
        return _json_safe(record)

    def _new_drive_files(self, job) -> Dict[str, Dict[str, Any]]:
        """The remake's public-share files: ``{kind: {"id", "name", "parents"}}``."""
        out = {}
        for kind, file_id in ((job.state_data or {}).get("gdrive_files") or {}).items():
            meta = self.gdrive.service.files().get(
                fileId=file_id, fields="id,name,parents", supportsAllDrives=True).execute()
            out[kind] = {"id": file_id, "name": meta.get("name") or "", "parents": meta.get("parents") or []}
        return out

    def drive_fill_plan(self, job, old: str) -> Dict[str, str]:
        """``{kind: "NOMAD-0165 - Artist - Title.ext"}``: the copies that will hold the old number."""
        new_code = (job.state_data or {}).get("brand_code") or ""
        plan = {}
        for kind, f in self._new_drive_files(job).items():
            if f["name"].startswith(f"{new_code} - ") and f["parents"]:
                plan[kind] = old + f["name"][len(new_code):]
        return plan

    def fill_drive_slot(self, job, old: str, previous_fill: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Copy each of the remake's Drive files under the old number (server-side copy).

        Andrew can't have gaps in the public share's numbering, so a retired number keeps
        a copy of the song's new version. Idempotent: a copy made by an earlier run that
        still exists is kept.
        """
        new_code = (job.state_data or {}).get("brand_code") or ""
        results: Dict[str, Dict[str, Any]] = {}
        try:
            files = self._new_drive_files(job)
        except Exception as e:  # noqa: BLE001
            return {"_lookup": {"status": "error", "error": f"Couldn't read the new version's Drive files: {e}"}}
        for kind, f in files.items():
            if not f["name"].startswith(f"{new_code} - ") or not f["parents"]:
                results[kind] = {"status": "skipped", "reason": f"unexpected name {f['name']!r}"}
                continue
            target = old + f["name"][len(new_code):]
            earlier = (previous_fill or {}).get(kind) or {}
            if earlier.get("file_id"):
                try:
                    meta = self.gdrive.service.files().get(
                        fileId=earlier["file_id"], fields="id,name,trashed", supportsAllDrives=True).execute()
                    if not meta.get("trashed") and meta.get("name") == target:
                        results[kind] = {"status": "skipped", "reason": "already filled",
                                         "file_id": earlier["file_id"], "name": target}
                        continue
                except Exception:  # noqa: BLE001 - gone or unreadable: copy again
                    pass
            try:
                copied = self.gdrive.service.files().copy(
                    fileId=f["id"], body={"name": target, "parents": f["parents"][:1]},
                    fields="id", supportsAllDrives=True).execute()
                results[kind] = {"status": "success", "file_id": copied["id"], "name": target,
                                 "copied_from": f["id"]}
            except Exception as e:  # noqa: BLE001
                logger.error(f"Drive copy of {f['name']} as {target} failed: {e}", exc_info=True)
                results[kind] = {"status": "error", "error": str(e), "name": target}
        return results

    def _apply_youtube(self, video_id: str, action: str) -> Dict[str, Any]:
        if action == "keep":
            return {"video_id": video_id, "status": "skipped", "reason": "kept"}
        try:
            if action == "delete":
                try:
                    self.youtube.videos().delete(id=video_id).execute()
                except Exception as e:  # noqa: BLE001
                    if getattr(getattr(e, "resp", None), "status", None) != 404:
                        raise
                return {"video_id": video_id, "status": "success", "action": "deleted"}
            # Unlisted: send the whole current status back so other fields aren't reset.
            items = self.youtube.videos().list(part="status", id=video_id).execute().get("items", [])
            if not items:
                return {"video_id": video_id, "status": "skipped", "reason": "video not found"}
            status = dict(items[0].get("status") or {})
            if status.get("privacyStatus") in ("private", "unlisted"):
                # Never widen a private video's audience.
                return {"video_id": video_id, "status": "skipped",
                        "reason": f"already {status.get('privacyStatus')}"}
            status["privacyStatus"] = "unlisted"
            for read_only in ("uploadStatus", "failureReason", "rejectionReason", "madeForKids", "publishAt"):
                status.pop(read_only, None)
            self.youtube.videos().update(part="status", body={"id": video_id, "status": status}).execute()
            return {"video_id": video_id, "status": "success", "action": "unlisted"}
        except Exception as e:  # noqa: BLE001
            logger.error(f"YouTube {action} failed for {video_id}: {e}", exc_info=True)
            return {"video_id": video_id, "status": "error", "error": str(e)}

    def _delete_gdrive(self, file_ids: List[str]) -> Dict[str, Any]:
        if not file_ids:
            return {"status": "skipped", "reason": "no files"}
        try:
            files = self.gdrive.delete_files(file_ids)
            return {"status": "success" if all(files.values()) else "partial", "files": files}
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": str(e)}

    def _delete_dropbox(self, path: str) -> Dict[str, Any]:
        try:
            return {"path": path, "status": "success" if self.dropbox.delete_folder(path) else "failed"}
        except Exception as e:  # noqa: BLE001
            return {"path": path, "status": "error", "error": str(e)}

    def _delete_gcs(self, objects: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not objects:
            return {"status": "skipped", "reason": "no objects"}
        deleted, failed = [], []
        for obj in objects:
            try:
                self.bucket.blob(obj["name"]).delete()
                deleted.append(obj["name"])
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "NotFound":
                    deleted.append(obj["name"])
                else:
                    failed.append({"name": obj["name"], "error": str(e)})
        return {"status": "success" if not failed else "partial", "deleted": deleted, "failed": failed}

    # --------------------------------------------------------------- manifest
    def publish_manifest(self) -> Dict[str, Any]:
        """Write every replacement to the GCS manifest the KJ box downloads."""
        try:
            entries = []
            for doc in self.db.collection(REPLACEMENTS_COLLECTION).stream():
                data = doc.to_dict() or {}
                if not data.get("new_brand_code"):
                    continue
                entries.append({
                    "old": doc.id,
                    "new": data["new_brand_code"],
                    "artist": data.get("artist"),
                    "title": data.get("title"),
                })
            entries.sort(key=lambda e: e["old"])
            body = {
                "version": 1,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "replacements": entries,
            }
            blob = self.bucket.blob(MANIFEST_OBJECT)
            blob.cache_control = "no-cache"
            blob.upload_from_string(json.dumps(body, indent=1), content_type="application/json")
            return {"status": "success", "count": len(entries)}
        except Exception as e:  # noqa: BLE001
            logger.error(f"Publishing the replacements manifest failed: {e}", exc_info=True)
            return {"status": "error", "error": str(e)}


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value
