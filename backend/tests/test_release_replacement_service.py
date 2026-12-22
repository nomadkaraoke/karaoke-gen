"""Tests for replacing an old Nomad release with a remake (release_replacement_service).

Origin: NOMAD-0165 "This Is Me Smiling - So Excited to Sleep" (made 2023, no gen job)
remade as NOMAD-1986 in December 2026. The old copies live in GCS, Drive, Dropbox and
YouTube, and must only go when an admin confirms.
"""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.services import release_replacement_service as rrs
from backend.services.release_replacement_service import (
    ReleaseReplacementService,
    ReplacementError,
    normalize_song_key,
    parse_youtube_video_id,
)

ROOT = "files/Nomad Karaoke/"


# ----------------------------------------------------------------- fakes
class FakeBlob:
    def __init__(self, bucket, name, size=1):
        self.bucket, self.name, self.size = bucket, name, size
        self.cache_control = None

    def delete(self):
        if self.name in self.bucket.fail_delete:
            raise RuntimeError("boom")
        self.bucket.objects.pop(self.name, None)
        self.bucket.deleted.append(self.name)

    def upload_from_string(self, data, content_type=None):
        self.bucket.uploads[self.name] = data


class FakeListing(list):
    def __init__(self, items, prefixes=()):
        super().__init__(items)
        self.prefixes = set(prefixes)


class FakeBucket:
    def __init__(self, names):
        self.objects = {n: 1 for n in names}
        self.deleted, self.uploads, self.fail_delete = [], {}, set()

    def list_blobs(self, prefix="", delimiter=None):
        names = sorted(n for n in self.objects if n.startswith(prefix))
        if delimiter:
            subs = {prefix + n[len(prefix):].split(delimiter)[0] + delimiter
                    for n in names if delimiter in n[len(prefix):]}
            return FakeListing([], subs)
        return FakeListing([FakeBlob(self, n) for n in names])

    def blob(self, name):
        return FakeBlob(self, name)


class FakeStorage:
    def __init__(self, bucket):
        self._bucket = bucket

    def bucket(self, _name):
        return self._bucket


class FakeDoc:
    def __init__(self, coll, doc_id):
        self.coll, self.id = coll, doc_id

    def get(self):
        data = self.coll.docs.get(self.id)
        return SimpleNamespace(exists=data is not None, to_dict=lambda: data, id=self.id)

    def set(self, data, merge=False):
        base = dict(self.coll.docs.get(self.id) or {}) if merge else {}
        base.update(data)
        self.coll.docs[self.id] = base


class FakeQuery:
    def __init__(self, coll, field, value):
        self.coll, self.field, self.value = coll, field, value

    def stream(self):
        return [SimpleNamespace(id=k, to_dict=lambda v=v: v) for k, v in self.coll.docs.items()
                if v.get(self.field) == self.value]


class FakeCollection:
    def __init__(self):
        self.docs = {}

    def document(self, doc_id):
        return FakeDoc(self, doc_id)

    def stream(self):
        return [SimpleNamespace(id=k, to_dict=lambda v=v: v) for k, v in self.docs.items()]

    def where(self, filter):
        return FakeQuery(self, filter.field_path, filter.value)


class FakeDb:
    def __init__(self):
        self.collections = {}

    def collection(self, name):
        return self.collections.setdefault(name, FakeCollection())


class FakeDriveFiles:
    """Just enough of Drive v3 ``files()`` for get + copy."""

    def __init__(self, files):
        self.files, self.copies, self.fail_copy = files, [], False

    def get(self, fileId, fields=None, supportsAllDrives=None):
        def run():
            if fileId not in self.files:
                raise RuntimeError("404")
            return dict(self.files[fileId], id=fileId)
        return MagicMock(execute=run)

    def copy(self, fileId, body, fields=None, supportsAllDrives=None):
        def run():
            if self.fail_copy:
                raise RuntimeError("quota")
            new_id = f"copy{len(self.copies) + 1}"
            self.files[new_id] = {"name": body["name"], "parents": body["parents"]}
            self.copies.append((fileId, body))
            return {"id": new_id}
        return MagicMock(execute=run)


def make_youtube(existing=None):
    existing = existing if existing is not None else {}
    yt = MagicMock()
    videos = yt.videos.return_value

    def _list(part, id):
        items = []
        for vid in id.split(","):
            if vid in existing:
                items.append({"id": vid, **existing[vid]})
        return MagicMock(execute=MagicMock(return_value={"items": items}))

    videos.list.side_effect = _list
    return yt


NEW_720 = f"{ROOT}MP4-720p/NOMAD-1986 - This Is Me Smiling - So Excited to Sleep.mp4"
OLD_OBJECTS = [
    f"{ROOT}MP4-720p/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4",
    f"{ROOT}MP4/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4",
    f"{ROOT}CDG/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.zip",
]
UNRELATED = [
    f"{ROOT}MP4-720p/NOMAD-0166 - Someone Else - Other Song.mp4",
    f"{ROOT}MP4-720p/NOMAD-01650 - Another Band - Another Song.mp4",
]


def make_job(**overrides):
    state = {
        "brand_code": "NOMAD-1986",
        "youtube_url": "https://www.youtube.com/watch?v=NEWVIDEO001",
        "gdrive_files": {"mp4": "new_mp4", "cdg": "new_cdg"},
    }
    state.update(overrides.pop("state", {}))
    return SimpleNamespace(
        job_id="f8b4a376", status=overrides.pop("status", "complete"),
        artist="This Is Me Smiling", title="So Excited to Sleep",
        state_data=state, dropbox_path="/Tracks", gdrive_folder_id="root", **overrides,
    )


@pytest.fixture
def env():
    bucket = FakeBucket([NEW_720, *OLD_OBJECTS, *UNRELATED])
    db = FakeDb()
    db.collection("youtube_videos").docs.update({
        "OLDVIDEO001": {"title": "This Is Me Smiling - So Excited to Sleep (Karaoke)",
                        "song_title": "So Excited to Sleep", "artist": "This Is Me Smiling"},
        "NEWVIDEO001": {"title": "This Is Me Smiling - So Excited to Sleep (Karaoke)",
                        "song_title": "So Excited to Sleep", "artist": "This Is Me Smiling"},
        "GONEVIDEO01": {"title": "This Is Me Smiling - So Excited to Sleep (Karaoke)",
                        "song_title": "So Excited to Sleep", "deleted": True},
        "OTHERSONG01": {"title": "This Is Me Smiling - Prettier (Karaoke)",
                        "song_title": "Prettier", "artist": "This Is Me Smiling"},
    })
    gdrive = MagicMock(is_configured=True)
    drive = FakeDriveFiles({
        "new_mp4": {"name": "NOMAD-1986 - This Is Me Smiling - So Excited to Sleep.mp4", "parents": ["MP4"]},
        "new_cdg": {"name": "NOMAD-1986 - This Is Me Smiling - So Excited to Sleep.zip", "parents": ["CDG"]},
    })
    gdrive.service.files.return_value = drive
    drive_files = {"NOMAD-0165": ["d1", "d2"], "NOMAD-1986": ["n1"]}
    gdrive.find_files_by_brand_code.side_effect = lambda root, code: list(drive_files.get(code, []))
    gdrive.delete_files.side_effect = lambda ids: {i: True for i in ids}
    dropbox = MagicMock(is_configured=True)
    dropbox.list_folders.return_value = [
        "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep", "NOMAD-0166 - Someone Else - Other Song",
        "NOMAD-1986 - This Is Me Smiling - So Excited to Sleep",
    ]
    dropbox.delete_folder.return_value = True
    youtube = make_youtube({"OLDVIDEO001": {
        "snippet": {"title": "This Is Me Smiling - So Excited to Sleep (Karaoke)"},
        "statistics": {"viewCount": "1234"},
        "status": {"privacyStatus": "public", "embeddable": True, "license": "youtube",
                   "uploadStatus": "processed", "madeForKids": False},
    }})
    svc = ReleaseReplacementService(db=db, storage_client=FakeStorage(bucket), gdrive=gdrive,
                                    dropbox=dropbox, youtube=youtube)
    return SimpleNamespace(svc=svc, bucket=bucket, drive_files=drive_files, drive=drive, db=db, gdrive=gdrive, dropbox=dropbox, youtube=youtube)


# ----------------------------------------------------------------- helpers
class TestHelpers:
    def test_song_key_ignores_case_accents_and_punctuation(self):
        assert normalize_song_key("Beyoncé - Crazy in Love!") == normalize_song_key("beyonce  crazy IN love")
        assert normalize_song_key("Simon & Garfunkel") == normalize_song_key("Simon and Garfunkel")

    @pytest.mark.parametrize("value,expected", [
        ("https://www.youtube.com/watch?v=QP2lKxkfeqE", "QP2lKxkfeqE"),
        ("https://youtu.be/QP2lKxkfeqE?t=3", "QP2lKxkfeqE"),
        ("QP2lKxkfeqE", "QP2lKxkfeqE"),
        ("not a video", None),
        ("", None),
    ])
    def test_parse_youtube_video_id(self, value, expected):
        assert parse_youtube_video_id(value) == expected


# ----------------------------------------------------------------- preview
class TestPreview:
    def test_suggests_the_old_release_and_lists_every_copy(self, env):
        p = env.svc.preview(make_job())
        assert p["candidates"] == [{
            "brand_code": "NOMAD-0165",
            "filename": "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4",
        }]
        assert p["old_brand_code"] == "NOMAD-0165"
        assert sorted(o["name"] for o in p["old"]["gcs"]) == sorted(OLD_OBJECTS)
        assert p["old"]["gdrive"] == ["d1", "d2"]
        assert p["old"]["dropbox"] == ["/Tracks/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep"]
        # The new video and soft-deleted videos are never suggested.
        assert p["candidate_youtube_video_ids"] == ["OLDVIDEO001"]
        assert p["youtube_videos"][0]["view_count"] == 1234
        assert p["new_release_problems"] == []
        env.gdrive.find_files_by_brand_code.assert_any_call("root", "NOMAD-0165")
        assert env.bucket.deleted == [] and env.bucket.uploads == {}

    def test_already_replaced_releases_are_not_suggested(self, env):
        env.db.collection("release_replacements").docs["NOMAD-0165"] = {"new_brand_code": "NOMAD-1986"}
        p = env.svc.preview(make_job())
        assert p["candidates"] == []
        assert p["old_brand_code"] is None and p["old"] is None

    def test_explicit_old_code_and_no_videos(self, env):
        p = env.svc.preview(make_job(), old_brand_code="nomad-0165", youtube_video_ids=[])
        assert p["old_brand_code"] == "NOMAD-0165"
        assert p["youtube_videos"] == []

    @pytest.mark.parametrize("job,msg", [
        (make_job(status="encoding"), "must be complete"),
        (make_job(state={"brand_code": "NOMADNP-0001"}), "Only public"),
        (make_job(state={"brand_code": None}), "Only public"),
    ])
    def test_new_version_must_be_a_finished_public_release(self, env, job, msg):
        with pytest.raises(ReplacementError, match=msg):
            env.svc.preview(job)

    @pytest.mark.parametrize("code", ["NOMAD-1986", "NOMAD", "NOMADNP-0165", "0165"])
    def test_rejects_bad_old_codes(self, env, code):
        with pytest.raises(ReplacementError):
            env.svc.preview(make_job(), old_brand_code=code)

    def test_rejects_the_new_video_as_an_old_one(self, env):
        with pytest.raises(ReplacementError, match="new version itself"):
            env.svc.preview(make_job(), old_brand_code="NOMAD-0165", youtube_video_ids=["NEWVIDEO001"])

    def test_reports_when_new_version_is_not_fully_published(self, env):
        env.bucket.objects.pop(NEW_720)
        p = env.svc.preview(make_job(state={"gdrive_files": None, "youtube_url": None}))
        assert len(p["new_release_problems"]) == 3

    def test_youtube_lookup_failure_still_lists_the_ids(self, env):
        env.svc._youtube = MagicMock()
        env.svc._youtube.videos.return_value.list.side_effect = RuntimeError("quota")
        p = env.svc.preview(make_job())
        assert p["youtube_videos"] == [{
            "video_id": "OLDVIDEO001", "found": None,
            "url": "https://www.youtube.com/watch?v=OLDVIDEO001", "error": "quota",
        }]


# ----------------------------------------------------------------- execute
class TestExecute:
    def test_removes_every_copy_records_and_publishes_manifest(self, env):
        r = env.svc.execute(make_job(), "NOMAD-0165", ["OLDVIDEO001"], "delete", "admin@x")
        assert r["status"] == "complete"
        assert sorted(env.bucket.deleted) == sorted(OLD_OBJECTS)
        assert NEW_720 in env.bucket.objects and all(u in env.bucket.objects for u in UNRELATED)
        env.youtube.videos.return_value.delete.assert_called_once_with(id="OLDVIDEO001")
        env.gdrive.delete_files.assert_called_once_with(["d1", "d2"])
        env.dropbox.delete_folder.assert_called_once_with(
            "/Tracks/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep")

        doc = env.db.collection("release_replacements").docs["NOMAD-0165"]
        assert doc["new_brand_code"] == "NOMAD-1986" and doc["confirmed_by"] == "admin@x"
        assert doc["status"] == "complete" and "created_at" in doc

        manifest = json.loads(env.bucket.uploads[rrs.MANIFEST_OBJECT])
        assert manifest["replacements"] == [{
            "old": "NOMAD-0165", "new": "NOMAD-1986",
            "artist": "This Is Me Smiling", "title": "So Excited to Sleep",
        }]
        assert r["manifest"] == {"status": "success", "count": 1}

    def test_rerun_is_safe_and_keeps_created_at(self, env):
        env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        created = env.db.collection("release_replacements").docs["NOMAD-0165"]["created_at"]
        env.drive_files["NOMAD-0165"] = []
        env.dropbox.list_folders.return_value = ["NOMAD-1986 - This Is Me Smiling - So Excited to Sleep"]
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["status"] == "complete"
        assert r["results"]["gcs"]["status"] == "skipped"
        assert env.db.collection("release_replacements").docs["NOMAD-0165"]["created_at"] == created

    def test_unlisted_keeps_the_other_status_fields(self, env):
        r = env.svc.execute(make_job(), "NOMAD-0165", ["OLDVIDEO001"], "unlisted", "admin@x")
        assert r["results"]["youtube"][0] == {"video_id": "OLDVIDEO001", "status": "success", "action": "unlisted"}
        body = env.youtube.videos.return_value.update.call_args.kwargs["body"]
        assert body == {"id": "OLDVIDEO001",
                        "status": {"privacyStatus": "unlisted", "embeddable": True, "license": "youtube"}}
        env.youtube.videos.return_value.delete.assert_not_called()

    def test_keep_leaves_youtube_alone(self, env):
        r = env.svc.execute(make_job(), "NOMAD-0165", ["OLDVIDEO001"], "keep", "admin@x")
        assert r["results"]["youtube"][0]["status"] == "skipped"
        env.youtube.videos.return_value.delete.assert_not_called()

    def test_youtube_404_counts_as_deleted(self, env):
        err = Exception("gone")
        err.resp = SimpleNamespace(status=404)
        env.youtube.videos.return_value.delete.return_value.execute.side_effect = err
        r = env.svc.execute(make_job(), "NOMAD-0165", ["OLDVIDEO001"], "delete", "admin@x")
        assert r["results"]["youtube"][0]["status"] == "success"

    def test_failures_mark_the_replacement_partial(self, env):
        env.bucket.fail_delete.add(OLD_OBJECTS[1])
        env.dropbox.delete_folder.return_value = False
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["status"] == "partial"
        assert r["results"]["gcs"]["status"] == "partial"
        assert r["results"]["dropbox"][0]["status"] == "failed"

    def test_refuses_on_an_incomplete_inventory(self, env):
        env.gdrive.find_files_by_brand_code.side_effect = RuntimeError("Drive down")
        with pytest.raises(ReplacementError, match="Couldn't list every copy"):
            env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert env.bucket.deleted == []
        assert "NOMAD-0165" not in env.db.collection("release_replacements").docs

    def test_refuses_until_the_new_version_is_published(self, env):
        env.bucket.objects.pop(NEW_720)
        with pytest.raises(ReplacementError, match="720p master"):
            env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert env.bucket.deleted == []

    def test_rejects_unknown_youtube_action(self, env):
        with pytest.raises(ReplacementError, match="youtube_action"):
            env.svc.execute(make_job(), "NOMAD-0165", [], "archive", "admin@x")

    def test_requires_an_old_code(self, env):
        with pytest.raises(ReplacementError, match="Choose"):
            env.svc.execute(make_job(), "  ", [], "delete", "admin@x")

    def test_manifest_failure_is_reported_not_raised(self, env):
        env.bucket.uploads = None  # upload_from_string will raise TypeError
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["manifest"]["status"] == "error"
        assert r["status"] == "complete"


class TestReviewFixes:
    """Guards added after code review: a search that can't run, or looks in the wrong
    place, must block the delete instead of reading as "nothing there"."""

    def test_drive_search_in_the_wrong_place_blocks(self, env):
        env.drive_files["NOMAD-1986"] = []
        p = env.svc.preview(make_job())
        assert any("Google Drive search didn't find NOMAD-1986" in e for e in p["old"]["errors"])
        with pytest.raises(ReplacementError, match="Couldn't list every copy"):
            env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert env.bucket.deleted == []

    def test_dropbox_missing_root_blocks(self, env):
        env.dropbox.list_folders.return_value = []
        with pytest.raises(ReplacementError, match="Dropbox search didn't find NOMAD-1986"):
            env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")

    def test_unconfigured_services_block(self, env):
        env.gdrive.is_configured = False
        env.dropbox.is_configured = False
        errors = env.svc.preview(make_job())["old"]["errors"]
        assert len(errors) == 2 and all("isn't set up" in e for e in errors)

    def test_a_different_song_is_refused(self, env):
        env.bucket.objects[f"{ROOT}MP4-720p/NOMAD-0166 - Someone Else - Other Song.mp4"] = 1
        with pytest.raises(ReplacementError, match="NOMAD-0166 is Someone Else - Other Song"):
            env.svc.execute(make_job(), "NOMAD-0166", [], "delete", "admin@x")
        assert env.bucket.deleted == []

    def test_a_code_with_nothing_published_is_refused(self, env):
        with pytest.raises(ReplacementError, match="Nothing published was found for NOMAD-0999"):
            env.svc.execute(make_job(), "NOMAD-0999", [], "delete", "admin@x")
        assert "NOMAD-0999" not in env.db.collection("release_replacements").docs

    def test_unlisted_never_widens_a_private_video(self, env):
        env.svc._youtube = make_youtube({"OLDVIDEO001": {"status": {"privacyStatus": "private"}}})
        r = env.svc.execute(make_job(), "NOMAD-0165", ["OLDVIDEO001"], "unlisted", "admin@x")
        assert r["results"]["youtube"][0] == {"video_id": "OLDVIDEO001", "status": "skipped", "reason": "already private"}
        env.svc._youtube.videos.return_value.update.assert_not_called()

    def test_every_run_is_kept(self, env):
        env.bucket.fail_delete.add(OLD_OBJECTS[1])
        env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        env.bucket.fail_delete.clear()
        env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@y")
        runs = env.db.collection("release_replacements").docs["NOMAD-0165"]["runs"]
        assert [r["status"] for r in runs] == ["partial", "complete"]
        assert len(runs[0]["removed"]["gcs"]) == 3 and runs[1]["removed"]["gcs"] == [OLD_OBJECTS[1]]


class TestDriveFill:
    """The public share must never have a numbering gap: the retired number keeps a copy
    of the remake (2026-12-22, after the validator flagged NOMAD-0165 as missing)."""

    def test_copies_the_remake_under_the_old_number(self, env):
        order = []
        env.gdrive.delete_files.side_effect = lambda ids: order.append("delete") or {i: True for i in ids}
        real_copy = env.drive.copy
        env.drive.copy = lambda **kw: order.append("copy") or real_copy(**kw)
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["status"] == "complete"
        assert sorted((src, body["name"], tuple(body["parents"])) for src, body in env.drive.copies) == [
            ("new_cdg", "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.zip", ("CDG",)),
            ("new_mp4", "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4", ("MP4",)),
        ]
        assert order == ["copy", "copy", "delete"]  # filled before the old files go
        doc = env.db.collection("release_replacements").docs["NOMAD-0165"]
        assert {k: v["file_id"] for k, v in doc["drive_fill"].items()} == {"mp4": "copy1", "cdg": "copy2"}

    def test_preview_shows_the_plan(self, env):
        p = env.svc.preview(make_job())
        assert p["drive_fill"] == {
            "mp4": "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4",
            "cdg": "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.zip",
        }
        assert env.drive.copies == []

    def test_rerun_keeps_the_copies_and_never_deletes_them(self, env):
        env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        # Drive now finds our copies under the old number.
        env.drive_files["NOMAD-0165"] = ["copy1", "copy2"]
        env.gdrive.delete_files.reset_mock()
        p = env.svc.preview(make_job(), old_brand_code="NOMAD-0165")
        assert p["old"]["gdrive"] == []
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["status"] == "complete"
        env.gdrive.delete_files.assert_not_called()
        assert len(env.drive.copies) == 2
        assert {f["status"] for f in r["results"]["drive_fill"].values()} == {"skipped"}

    def test_a_lost_copy_is_made_again(self, env):
        env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        del env.drive.files["copy1"]
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["results"]["drive_fill"]["mp4"]["status"] == "success"
        assert len(env.drive.copies) == 3

    def test_copy_failure_marks_partial(self, env):
        env.drive.fail_copy = True
        r = env.svc.execute(make_job(), "NOMAD-0165", [], "delete", "admin@x")
        assert r["status"] == "partial"
        assert r["results"]["drive_fill"]["mp4"]["status"] == "error"
