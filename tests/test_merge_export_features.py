"""Tests for the v0.9.6 export/merge features.

Covers:
  - #322 Markdown transcript export: ?format=md on /download/transcript
  - #321 Bulk export existing recordings to disk: /api/recordings/export-existing
  - #323 Merge recordings: /api/recordings/merge + src.services.recording_merge

External effects (ffmpeg, storage, job queue, file_exporter) are mocked so the
suite touches no real storage and shells out to nothing.

SHARED-DB: every assertion is scoped to the user/recordings the test created.
"""

import os
import sys
import uuid
from contextlib import contextmanager
from unittest.mock import patch, MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from sqlalchemy import or_

from src.models import User, Recording, Tag, RecordingTag
from src.models.audit import AuditEvent

from tests.support import login as _login

app.config["WTF_CSRF_ENABLED"] = False


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

_MADE = {'users': [], 'recordings': []}


@pytest.fixture(autouse=True)
def _drop_made_rows():
    for ids in _MADE.values():
        ids.clear()
    yield
    with app.app_context():
        db.session.rollback()
        uids, rids = _MADE['users'], _MADE['recordings']
        AuditEvent.query.filter(
            or_(AuditEvent.recording_id.in_(rids), AuditEvent.actor_user_id.in_(uids),
                AuditEvent.target_user_id.in_(uids))).delete(synchronize_session=False)
        for uid in uids:
            for rec in Recording.query.filter_by(user_id=uid).all():
                db.session.delete(rec)
        db.session.commit()
        for uid in _MADE['users']:
            row = db.session.get(User, uid)
            if row is not None:
                db.session.delete(row)
        db.session.commit()


def _mk_user(prefix="mx", quota_mb=None):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"{prefix[:11]}_{suffix}", email=f"{prefix}_{suffix}@local.test", password="x",
                storage_quota_mb=quota_mb)
    db.session.add(user)
    db.session.commit()
    _MADE['users'].append(user.id)
    return user


def _mk_recording(user, **kwargs):
    rec = Recording(
        user_id=user.id,
        title=kwargs.pop("title", f"rec_{uuid.uuid4().hex[:8]}"),
        status=kwargs.pop("status", "COMPLETED"),
        audio_path=kwargs.pop("audio_path", "local://recordings/x.mp3"),
        original_filename=kwargs.pop("original_filename", "x.mp3"),
        **kwargs,
    )
    db.session.add(rec)
    db.session.commit()
    _MADE['recordings'].append(rec.id)
    return rec


# --------------------------------------------------------------------------- #
# #322 — Markdown transcript export
# --------------------------------------------------------------------------- #

def test_transcript_download_markdown_format():
    with app.app_context():
        user = _mk_user()
        rec = _mk_recording(user, title="Weekly Sync", transcription="Alice: hello\nBob: hi")
        client = app.test_client()
        _login(client, user)

        resp = client.get(f"/recording/{rec.id}/download/transcript?format=md")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"].startswith("text/markdown")
        assert resp.headers["Content-Disposition"].endswith('.md"')
        body = resp.get_data(as_text=True)
        assert body.startswith("# Weekly Sync")
        assert "Alice: hello" in body


def test_transcript_download_txt_default_unchanged():
    with app.app_context():
        user = _mk_user()
        rec = _mk_recording(user, title="Plain One", transcription="just some text")
        client = app.test_client()
        _login(client, user)

        resp = client.get(f"/recording/{rec.id}/download/transcript")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"].startswith("text/plain")
        assert resp.headers["Content-Disposition"].endswith('.txt"')
        body = resp.get_data(as_text=True)
        # No markdown heading injected in txt mode
        assert not body.startswith("# ")


def test_transcript_download_invalid_format_falls_back_to_txt():
    with app.app_context():
        user = _mk_user()
        rec = _mk_recording(user, title="X", transcription="text")
        client = app.test_client()
        _login(client, user)
        resp = client.get(f"/recording/{rec.id}/download/transcript?format=bogus")
        assert resp.status_code == 200
        assert resp.headers["Content-Type"].startswith("text/plain")


# --------------------------------------------------------------------------- #
# #321 — Bulk export existing recordings
# --------------------------------------------------------------------------- #

def test_bulk_export_disabled_returns_400():
    with app.app_context():
        user = _mk_user()
        client = app.test_client()
        _login(client, user)
        with patch("src.file_exporter.ENABLE_AUTO_EXPORT", False):
            resp = client.post("/api/recordings/export-existing")
        assert resp.status_code == 400


def test_bulk_export_exports_completed_recordings():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, transcription="a", status="COMPLETED")
        r2 = _mk_recording(user, summary="s", status="COMPLETED")
        # Not exportable: no transcription/summary
        _mk_recording(user, status="COMPLETED", transcription=None, summary=None)
        # Not exportable: not completed
        _mk_recording(user, transcription="x", status="PROCESSING")
        client = app.test_client()
        _login(client, user)

        exported_ids = []

        def _fake_export(rid):
            exported_ids.append(rid)
            return f"/data/exports/user/recording_{rid}.md"

        with patch("src.file_exporter.ENABLE_AUTO_EXPORT", True), \
             patch("src.file_exporter.export_recording", side_effect=_fake_export):
            resp = client.post("/api/recordings/export-existing")

        assert resp.status_code == 200
        data = resp.get_json()
        assert data["exported"] == 2
        assert data["total"] == 2
        assert set(exported_ids) == {r1.id, r2.id}


def test_bulk_export_only_touches_own_recordings():
    with app.app_context():
        me = _mk_user()
        other = _mk_user()
        mine = _mk_recording(me, transcription="a", status="COMPLETED")
        _mk_recording(other, transcription="b", status="COMPLETED")
        client = app.test_client()
        _login(client, me)

        seen = []
        with patch("src.file_exporter.ENABLE_AUTO_EXPORT", True), \
             patch("src.file_exporter.export_recording", side_effect=lambda rid: seen.append(rid) or "p"):
            resp = client.post("/api/recordings/export-existing")

        assert resp.status_code == 200
        assert seen == [mine.id]


# --------------------------------------------------------------------------- #
# #323 — Merge recordings
# --------------------------------------------------------------------------- #

class _FakeStoredObject:
    def __init__(self, locator, key):
        self.locator = locator
        self.key = key
        self.size = 1024
        self.content_type = None
        self.etag = None


class _FakeMaterialized:
    def __init__(self, path):
        self.local_path = path


class _FakeStorage:
    def __init__(self):
        self.deleted = []

    def exists(self, locator):
        return True

    @contextmanager
    def materialize(self, locator):
        yield _FakeMaterialized(f"/tmp/{uuid.uuid4().hex}.wav")

    def build_recording_key(self, original_filename, recording_id=None, *, now=None):
        return f"recordings/test/{recording_id}/{original_filename}"

    def upload_local_file(self, local_path, key, *, content_type=None, delete_source=False):
        return _FakeStoredObject(locator=f"local://{key}", key=key)

    def delete(self, locator, missing_ok=True):
        self.deleted.append(locator)
        return True


@contextmanager
def _endpoint_mocks():
    """Mock only the enqueue for the request-phase (create_merge_recording).
    The endpoint does NO ffmpeg — that is deferred to the worker."""
    with patch("src.services.recording_merge.get_storage_service", return_value=_FakeStorage()), \
         patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue_mock:
        yield enqueue_mock


@contextmanager
def _worker_mocks(merged_size=2048):
    """Mock the worker-phase (run_merge_job): storage + ffmpeg concat + enqueue."""
    fake_storage = _FakeStorage()

    def _fake_concat(input_paths, output_path, spans=None):
        with open(output_path, "wb") as f:
            f.write(b"\x00" * merged_size)

    with patch("src.services.recording_merge.get_storage_service", return_value=fake_storage), \
         patch("src.services.recording_merge._concat_audio", side_effect=_fake_concat), \
         patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue_mock:
        yield fake_storage, enqueue_mock


def test_merge_requires_two_recordings():
    with app.app_context():
        user = _mk_user()
        client = app.test_client()
        _login(client, user)
        r1 = _mk_recording(user)
        resp = client.post("/api/recordings/merge", json={"recording_ids": [r1.id]})
        assert resp.status_code == 400


def test_merge_rejects_too_many_sources():
    with app.app_context():
        user = _mk_user()
        sources = [_mk_recording(user) for _ in range(21)]
        client = app.test_client()
        _login(client, user)
        before = Recording.query.filter_by(user_id=user.id).count()
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r.id for r in sources]})
        assert resp.status_code == 400
        assert "20" in resp.get_json()["error"]
        enqueue.assert_not_called()
        assert Recording.query.filter_by(user_id=user.id).count() == before


def test_merge_accepts_cap():
    with app.app_context():
        user = _mk_user()
        sources = [_mk_recording(user) for _ in range(20)]
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r.id for r in sources]})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        enqueue.assert_called_once()
        assert enqueue.call_args.kwargs["params"]["source_ids"] == [r.id for r in sources]


def test_create_merge_recording_rejects_too_many_sources():
    import pytest
    from src.services.recording_merge import MAX_MERGE_SOURCES, MergeError, create_merge_recording
    with app.app_context():
        user = _mk_user()
        sources = [_mk_recording(user) for _ in range(MAX_MERGE_SOURCES + 1)]
        before = Recording.query.filter_by(user_id=user.id).count()
        with _endpoint_mocks():
            with pytest.raises(MergeError, match=str(MAX_MERGE_SOURCES)):
                create_merge_recording(user, [r.id for r in sources])
        assert Recording.query.filter_by(user_id=user.id).count() == before


def test_merge_endpoint_creates_processing_recording_and_enqueues_merge_job():
    with app.app_context():
        user = _mk_user()
        tag = Tag(name=f"t_{uuid.uuid4().hex[:6]}", user_id=user.id)
        db.session.add(tag)
        db.session.commit()
        r1 = _mk_recording(user, title="Part 1")
        db.session.add(RecordingTag(recording_id=r1.id, tag_id=tag.id, order=1))
        db.session.commit()
        r2 = _mk_recording(user, title="Part 2")
        client = app.test_client()
        _login(client, user)

        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id]})

        assert resp.status_code == 200, resp.get_data(as_text=True)
        data = resp.get_json()
        new_id = data["recording_id"]
        assert new_id not in (r1.id, r2.id)

        merged = db.session.get(Recording, new_id)
        assert merged.processing_source == "merge"
        # Non-terminal: enqueue() would set QUEUED; create sets it too.
        assert merged.status == "QUEUED"
        assert merged.mime_type == "audio/mp4"
        # No audio yet — concat happens on the worker
        assert merged.audio_path is None
        # Inherited the first source's tag
        assert tag.id in [t.id for t in merged.tags]
        # Sources preserved and untouched at request time
        assert db.session.get(Recording, r1.id) is not None
        assert db.session.get(Recording, r2.id) is not None
        # A 'merge' job was enqueued carrying the ordered source ids
        enqueue.assert_called_once()
        kwargs = enqueue.call_args.kwargs
        assert kwargs["job_type"] == "merge"
        assert kwargs["params"]["source_ids"] == [r1.id, r2.id]


def test_merge_endpoint_rejects_processing_source():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="Done", status="COMPLETED")
        r2 = _mk_recording(user, title="Busy", status="PROCESSING")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 400
        assert "processing" in resp.get_json()["error"].lower()


def test_merge_endpoint_rejects_other_users_recording():
    with app.app_context():
        me = _mk_user()
        other = _mk_user()
        mine = _mk_recording(me, title="Mine")
        theirs = _mk_recording(other, title="Theirs")
        client = app.test_client()
        _login(client, me)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [mine.id, theirs.id]})
        assert resp.status_code == 400


def test_merge_delete_originals_requires_deletion_permission():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        before = Recording.query.count()
        with patch("src.services.recording_deletion.users_can_delete", return_value=False), \
             _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "delete_originals": True})
        assert resp.status_code == 403
        assert resp.get_json()["code"] == "recording_delete_admin_only"
        enqueue.assert_not_called()
        assert Recording.query.count() == before
        assert db.session.get(Recording, r1.id) is not None
        assert db.session.get(Recording, r2.id) is not None


def test_merge_remove_original_audio_requires_deletion_permission():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        before = Recording.query.count()
        with patch("src.services.recording_deletion.users_can_delete", return_value=False), \
             _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "remove_original_audio": True})
        assert resp.status_code == 403
        assert resp.get_json()["code"] == "recording_delete_admin_only"
        enqueue.assert_not_called()
        assert Recording.query.count() == before


def test_merge_without_deletion_flags_works_when_deletion_disabled():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with patch("src.services.recording_deletion.users_can_delete", return_value=False), \
             _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id],
                                     "delete_originals": False, "remove_original_audio": False})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        enqueue.assert_called_once()


def test_merge_delete_originals_succeeds_with_permission():
    from src.services.recording_merge import run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with patch("src.services.recording_deletion.users_can_delete", return_value=True), \
             _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "delete_originals": True})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        merged_id = resp.get_json()["recording_id"]
        with patch("src.services.recording_deletion.users_can_delete", return_value=True), \
             _worker_mocks():
            run_merge_job(db.session.get(Recording, merged_id),
                          {"source_ids": [r1.id, r2.id], "delete_originals": True})
        assert db.session.get(Recording, r1.id) is None
        assert db.session.get(Recording, r2.id) is None
        assert db.session.get(Recording, merged_id) is not None


def test_try_kickoff_merge_with_delete_originals_requires_deletion_permission():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        existing = _mk_recording(user, title="Existing", status="COMPLETED")
        clip = _mk_recording(user, title="Clip", status="PROCESSING")
        metadata = {"merge_intent": {"order": [existing.id, "__self__"], "delete_originals": True}}
        with patch("src.services.recording_deletion.users_can_delete", return_value=False), \
             _endpoint_mocks() as enqueue:
            handled = _try_kickoff_merge(clip, user.id, metadata)
        assert handled is False
        enqueue.assert_not_called()


def test_merge_endpoint_custom_title_applied():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "title": "Combined Call"})
        assert resp.status_code == 200
        merged = db.session.get(Recording, resp.get_json()["recording_id"])
        assert merged.title == "Combined Call"


def test_merge_rejects_non_string_title():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "title": 123})
        assert resp.status_code == 400
        assert resp.get_json()["code"] == "field_must_be_string"


def test_merge_accepts_string_title():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "title": "Combined Call"})
        assert resp.status_code == 200
        merged = db.session.get(Recording, resp.get_json()["recording_id"])
        assert merged.title == "Combined Call"


def test_merge_accepts_missing_title():
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 200
        assert resp.get_json()["recording_id"] not in (r1.id, r2.id)


def test_run_merge_job_concats_uploads_and_enqueues_transcribe():
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1.id, r2.id])

        params = {"source_ids": [r1.id, r2.id], "delete_originals": False}
        with _worker_mocks() as (storage, enqueue):
            run_merge_job(merged, params)

        db.session.refresh(merged)
        assert merged.audio_path.startswith("local://")
        assert merged.file_size and merged.file_size > 0
        # Sources kept
        assert db.session.get(Recording, r1.id) is not None
        # Transcription queued
        enqueue.assert_called_once()
        assert enqueue.call_args.kwargs["job_type"] == "transcribe"


def test_run_merge_job_delete_originals_removes_sources_after_concat():
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1.id, r2.id], delete_originals=True)

        params = {"source_ids": [r1.id, r2.id], "delete_originals": True}
        with _worker_mocks():
            run_merge_job(merged, params)

        assert db.session.get(Recording, r1.id) is None
        assert db.session.get(Recording, r2.id) is None
        # Merged recording itself survives
        assert db.session.get(Recording, merged.id) is not None


def _attach(recording, name, size, minute):
    from datetime import datetime
    from src.models import RecordingAttachment
    item = RecordingAttachment(recording_id=recording.id, filename=name, file_size=size,
                               locator=f"local://recordings/files/{uuid.uuid4().hex}",
                               created_at=datetime(2026, 5, 1, 9, minute))
    db.session.add(item)
    db.session.commit()
    return item.id, item.locator


def test_merge_is_refused_when_the_sources_hold_more_files_than_one_recording_may():
    """A merge that deletes its sources moves their files to the merged
    recording. With more files in total than the limit of one recording, the
    merge is refused before a recording or a job is created; exactly at the
    limit it is accepted, and a merge that keeps its sources is not checked."""
    import pytest
    from src.models import SystemSetting
    from src.services.recording_merge import MergeError, create_merge_recording
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A", file_size=100)
        r2 = _mk_recording(user, title="B", file_size=200)
        for i in range(3):
            _attach(r1, f"a{i}.txt", 1, i)
        for i in range(2):
            _attach(r2, f"b{i}.txt", 1, 10 + i)
        r1_id, r2_id = r1.id, r2.id
        SystemSetting.set_setting('max_attachments_per_recording', '4', setting_type='integer')
        db.session.commit()
        try:
            before = Recording.query.count()
            with _endpoint_mocks():
                with pytest.raises(MergeError) as refused:
                    create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
            message = str(refused.value)
            assert "5 files in total" in message and "limit is 4 files" in message and "Remove 1 file," in message
            assert Recording.query.count() == before, "a recording was created for a refused merge"
            # The sources are kept: nothing is moved and nothing is checked
            with _endpoint_mocks():
                kept = create_merge_recording(user, [r1_id, r2_id], delete_originals=False)
            assert kept.id
            # Exactly at the limit
            SystemSetting.set_setting('max_attachments_per_recording', '5', setting_type='integer')
            db.session.commit()
            with _endpoint_mocks():
                merged = create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
            assert merged.id
        finally:
            SystemSetting.query.filter_by(key='max_attachments_per_recording').delete()
            db.session.commit()


def test_merge_moves_the_files_of_deleted_sources_to_the_merged_recording():
    """The sources are deleted after the merge, and a deleted recording takes
    its files with it. Their attachments are given to the merged recording
    first: the rows, the stored objects and the storage in use all stay."""
    from src.models import RecordingAttachment
    from src.services.recording_merge import create_merge_recording, run_merge_job
    from src.services.storage_quota import storage_used
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A", file_size=100)
        r2 = _mk_recording(user, title="B", file_size=200)
        slides = _attach(r1, "slides.pdf", 10, 1)
        agenda = _attach(r2, "agenda.txt", 20, 2)
        budget = _attach(r1, "budget.xlsx", 30, 3)
        r1_id, r2_id = r1.id, r2.id
        assert storage_used(user.id) == 360
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
        merged_id = merged.id

        with _worker_mocks() as (storage, _enqueue):
            run_merge_job(merged, {"source_ids": [r1_id, r2_id], "delete_originals": True})

        assert db.session.get(Recording, r1_id) is None and db.session.get(Recording, r2_id) is None
        # Every row is kept, with its id and its stored object, on the merged recording
        rows = RecordingAttachment.query.filter(RecordingAttachment.id.in_([slides[0], agenda[0], budget[0]])).all()
        assert {row.id: (row.recording_id, row.locator) for row in rows} == {
            slides[0]: (merged_id, slides[1]), agenda[0]: (merged_id, agenda[1]), budget[0]: (merged_id, budget[1])}
        # No stored object of a file was deleted with its source: only the audio of the two sources
        assert not {slides[1], agenda[1], budget[1]} & set(storage.deleted)
        assert len(storage.deleted) == 2
        db.session.expire_all()
        merged = db.session.get(Recording, merged_id)
        # In the order they were attached, across the sources
        assert [a.filename for a in merged.attachments] == ["slides.pdf", "agenda.txt", "budget.xlsx"]
        # The files count as before: 60 bytes, beside the merged audio (2048 bytes)
        assert storage_used(user.id) == 2048 + 60


def _mk_group_folder(owner, member):
    from src.models import Folder, Group, GroupMembership
    group = Group(name=f"g_{uuid.uuid4().hex[:8]}")
    db.session.add(group)
    db.session.commit()
    db.session.add_all([
        GroupMembership(user_id=owner.id, group_id=group.id, role="admin"),
        GroupMembership(user_id=member.id, group_id=group.id, role="member"),
    ])
    db.session.commit()
    folder = Folder(name=f"f_{uuid.uuid4().hex[:8]}", user_id=owner.id, group_id=group.id,
                    auto_share_on_apply=True, share_with_group_lead=False)
    db.session.add(folder)
    db.session.commit()
    return group, folder


def test_private_attachment_moves_with_its_recording_into_a_group_folder(monkeypatch):
    """A private source merged (with delete_originals) into a recording that
    lands in a group folder keeps its files: they move to the merged recording
    like its audio does, and are never deleted with the source."""
    from src.models import InternalShare, RecordingAttachment, SystemSetting
    from src.services.recording_merge import create_merge_recording, run_merge_job
    monkeypatch.setattr(sys.modules["src.app"], "ENABLE_INTERNAL_SHARING", True)
    with app.app_context():
        SystemSetting.set_setting('enable_folders', 'true', setting_type='boolean')
        db.session.commit()
        try:
            owner = _mk_user("gp")
            member = _mk_user("gm")
            _group, folder = _mk_group_folder(owner, member)
            group_rec = _mk_recording(owner, title="Group part", folder_id=folder.id)
            private_rec = _mk_recording(owner, title="Private part")
            group_file = _attach(group_rec, "group-slides.pdf", 10, 1)
            private_file = _attach(private_rec, "private-notes.txt", 20, 2)
            group_rec_id, private_rec_id = group_rec.id, private_rec.id
            with _endpoint_mocks():
                merged = create_merge_recording(owner, [group_rec_id, private_rec_id],
                                                delete_originals=True)
            merged_id = merged.id
            # The merged recording inherits the first source's group folder and
            # is shared with the group member, with the audio of both sources.
            assert merged.folder_id == folder.id
            assert {s.shared_with_user_id for s in
                    InternalShare.query.filter_by(recording_id=merged_id)} == {member.id}

            with _worker_mocks() as (storage, _enqueue):
                run_merge_job(merged, {"source_ids": [group_rec_id, private_rec_id],
                                       "delete_originals": True})

            assert db.session.get(Recording, group_rec_id) is None
            assert db.session.get(Recording, private_rec_id) is None
            db.session.expire_all()
            merged = db.session.get(Recording, merged_id)
            assert [a.filename for a in merged.attachments] == ["group-slides.pdf", "private-notes.txt"]
            assert db.session.get(RecordingAttachment, group_file[0]).recording_id == merged_id
            assert db.session.get(RecordingAttachment, private_file[0]).recording_id == merged_id
            # No stored file of either source is deleted.
            assert not {group_file[1], private_file[1]} & set(storage.deleted)
        finally:
            SystemSetting.query.filter_by(key='enable_folders').delete(synchronize_session=False)
            db.session.commit()


def test_attachment_moved_when_scopes_match(monkeypatch):
    """Sources already in the merged recording's group folder keep their
    files on the merged recording."""
    from src.models import InternalShare, RecordingAttachment, SystemSetting
    from src.services.recording_merge import create_merge_recording, run_merge_job
    monkeypatch.setattr(sys.modules["src.app"], "ENABLE_INTERNAL_SHARING", True)
    with app.app_context():
        SystemSetting.set_setting('enable_folders', 'true', setting_type='boolean')
        db.session.commit()
        try:
            owner = _mk_user("gp")
            member = _mk_user("gm")
            _group, folder = _mk_group_folder(owner, member)
            r1 = _mk_recording(owner, title="A", folder_id=folder.id)
            r2 = _mk_recording(owner, title="B", folder_id=folder.id)
            first = _attach(r1, "slides.pdf", 10, 1)
            second = _attach(r2, "agenda.txt", 20, 2)
            r1_id, r2_id = r1.id, r2.id
            with _endpoint_mocks():
                merged = create_merge_recording(owner, [r1_id, r2_id], delete_originals=True)
            merged_id = merged.id
            assert {s.shared_with_user_id for s in
                    InternalShare.query.filter_by(recording_id=merged_id)} == {member.id}

            with _worker_mocks() as (storage, _enqueue):
                run_merge_job(merged, {"source_ids": [r1_id, r2_id], "delete_originals": True})

            assert db.session.get(RecordingAttachment, first[0]).recording_id == merged_id
            assert db.session.get(RecordingAttachment, second[0]).recording_id == merged_id
            assert not {first[1], second[1]} & set(storage.deleted)
            db.session.expire_all()
            merged = db.session.get(Recording, merged_id)
            assert [a.filename for a in merged.attachments] == ["slides.pdf", "agenda.txt"]
        finally:
            SystemSetting.query.filter_by(key='enable_folders').delete(synchronize_session=False)
            db.session.commit()


def test_attachment_move_rolls_back_on_failure():
    """A failure at the commit that follows the move leaves the row on its
    source (the caller rolls back), so no file is half-moved and the source
    is not deleted. The move itself no longer commits: it lands with the
    deletion's commit in delete_recording_completely."""
    import pytest
    from sqlalchemy.orm import Session
    from src.models import RecordingAttachment
    from src.services.recording_merge import _move_attachments, create_merge_recording
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        slides = _attach(r1, "slides.pdf", 10, 1)
        r1_id, r2_id = r1.id, r2.id
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
        merged_id = merged.id
        source = db.session.get(Recording, r1_id)
        _move_attachments(source, merged)
        with patch.object(Session, "commit", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError):
                db.session.commit()
        db.session.rollback()
        db.session.expire_all()
        assert db.session.get(Recording, r1_id) is not None
        assert db.session.get(RecordingAttachment, slides[0]).recording_id == r1_id
        assert RecordingAttachment.query.filter_by(recording_id=merged_id).count() == 0


def test_merge_deletion_failure_rolls_back_the_attachment_move():
    """Moving a source's files and deleting the source commit together: when
    the deletion fails, the caller's rollback also undoes the move, so each
    source keeps its files and nothing is left on the merged recording."""
    from src.models import RecordingAttachment
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        slides = _attach(r1, "slides.pdf", 10, 1)
        agenda = _attach(r2, "agenda.txt", 20, 2)
        r1_id, r2_id = r1.id, r2.id
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
        merged_id = merged.id

        def _fail_delete(recording, **kwargs):
            raise RuntimeError("delete failed")

        with _worker_mocks() as (storage, _enqueue), \
             patch("src.services.recording_merge.delete_recording_completely", side_effect=_fail_delete):
            run_merge_job(merged, {"source_ids": [r1_id, r2_id], "delete_originals": True})

        assert db.session.get(Recording, r1_id) is not None
        assert db.session.get(Recording, r2_id) is not None
        assert db.session.get(RecordingAttachment, slides[0]).recording_id == r1_id
        assert db.session.get(RecordingAttachment, agenda[0]).recording_id == r2_id
        assert RecordingAttachment.query.filter_by(recording_id=merged_id).count() == 0
        assert not {slides[1], agenda[1]} & set(storage.deleted)


def test_merge_deletion_failure_keeps_only_the_failed_source():
    """The commit boundary is per source: a source deleted before the failure
    stays deleted with its files on the merged recording; the source whose
    deletion failed keeps its files."""
    from src.models import RecordingAttachment
    from src.services import recording_merge
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        slides = _attach(r1, "slides.pdf", 10, 1)
        agenda = _attach(r2, "agenda.txt", 20, 2)
        r1_id, r2_id = r1.id, r2.id
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1_id, r2_id], delete_originals=True)
        merged_id = merged.id

        real_delete = recording_merge.delete_recording_completely
        calls = []

        def _fail_second(recording, **kwargs):
            calls.append(recording.id)
            if len(calls) == 1:
                return real_delete(recording, **kwargs)
            raise RuntimeError("delete failed")

        with _worker_mocks() as (_storage, _enqueue), \
             patch("src.services.recording_merge.delete_recording_completely", side_effect=_fail_second):
            run_merge_job(merged, {"source_ids": [r1_id, r2_id], "delete_originals": True})

        assert db.session.get(Recording, r1_id) is None
        assert db.session.get(RecordingAttachment, slides[0]).recording_id == merged_id
        assert db.session.get(Recording, r2_id) is not None
        assert db.session.get(RecordingAttachment, agenda[0]).recording_id == r2_id


def test_merge_leaves_the_files_on_sources_that_are_kept():
    from src.models import RecordingAttachment
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        slides = _attach(r1, "slides.pdf", 10, 1)
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1.id, r2.id])
        with _worker_mocks() as (storage, _enqueue):
            run_merge_job(merged, {"source_ids": [r1.id, r2.id]})
        assert db.session.get(RecordingAttachment, slides[0]).recording_id == r1.id
        assert RecordingAttachment.query.filter_by(recording_id=merged.id).count() == 0
        assert storage.deleted == []


def test_run_merge_job_can_keep_the_originals_without_their_audio():
    """#413: the sources stay with their transcripts; their audio is removed
    only after the merged file is stored, so the audio is never lost."""
    from src.services.recording_merge import create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        r1.transcription = "kept words"
        db.session.commit()
        with _endpoint_mocks() as enqueue:
            merged = create_merge_recording(user, [r1.id, r2.id], remove_original_audio=True)
        assert enqueue.call_args.kwargs["params"]["remove_original_audio"] is True

        params = {"source_ids": [r1.id, r2.id], "remove_original_audio": True}
        removed = []
        fake_retention_storage = MagicMock()
        fake_retention_storage.exists.return_value = True
        fake_retention_storage.delete.side_effect = lambda path, **kw: removed.append(path)
        with _worker_mocks(), patch("src.services.retention.get_storage_service", return_value=fake_retention_storage):
            run_merge_job(merged, params)

        for rid in (r1.id, r2.id):
            rec = db.session.get(Recording, rid)
            assert rec is not None and rec.audio_deleted_at is not None
        assert db.session.get(Recording, r1.id).transcription == "kept words"
        assert len(removed) == 2
        assert db.session.get(Recording, merged.id).audio_path.startswith("local://")


def test_a_failed_merge_leaves_the_originals_audio():
    from src.services.recording_merge import create_merge_recording, run_merge_job, MergeError
    import pytest
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1.id, r2.id], remove_original_audio=True)
        params = {"source_ids": [r1.id, r2.id], "remove_original_audio": True}
        with _worker_mocks() as (storage, _enqueue):
            storage.upload_local_file = MagicMock(side_effect=OSError("disk full"))
            with pytest.raises(MergeError):
                run_merge_job(merged, params)
        for rid in (r1.id, r2.id):
            assert db.session.get(Recording, rid).audio_deleted_at is None


def _sized_concat(size):
    def _concat(input_paths, output_path, spans=None):
        with open(output_path, "wb") as f:
            f.write(b"\x00" * size)
    return _concat


def _quota_merge_setup(file_size, duration):
    """A user with a 1 MiB storage quota and two completed sources."""
    user = _mk_user()
    user.storage_quota_mb = 1
    db.session.commit()
    r1 = _mk_recording(user, title="A", file_size=file_size, audio_duration_seconds=duration)
    r2 = _mk_recording(user, title="B", file_size=file_size, audio_duration_seconds=duration)
    client = app.test_client()
    _login(client, user)
    return user, r1, r2, client


def test_merge_delete_originals_rejects_over_quota():
    """Deleting the sources frees their bytes, but the merged audio is
    re-encoded at 192 kbps: when that upper bound goes over the quota the
    merge is refused with 507 and no merged recording is created."""
    with app.app_context():
        # Two 30-second sources of 300,000 bytes at near-full quota: the
        # 192 kbps merged bound (about 1.44 MB) exceeds the sum freed.
        user, r1, r2, client = _quota_merge_setup(300_000, 30)
        before = Recording.query.filter_by(user_id=user.id).count()
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "delete_originals": True})
        assert resp.status_code == 507
        assert resp.get_json()["code"] == "storage_quota_exceeded"
        assert Recording.query.filter_by(user_id=user.id).count() == before
        enqueue.assert_not_called()


def test_merge_remove_original_audio_rejects_over_quota():
    """The same net check applies when only the sources' audio is removed."""
    with app.app_context():
        user, r1, r2, client = _quota_merge_setup(300_000, 30)
        before = Recording.query.filter_by(user_id=user.id).count()
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id], "remove_original_audio": True})
        assert resp.status_code == 507
        assert resp.get_json()["code"] == "storage_quota_exceeded"
        assert Recording.query.filter_by(user_id=user.id).count() == before
        enqueue.assert_not_called()


def test_merge_delete_originals_succeeds_within_quota():
    """When the merged bound fits in the bytes the deletion frees, the merge
    proceeds and the final usage stays within the quota."""
    from src.services.recording_merge import run_merge_job
    from src.services.storage_quota import storage_used
    with app.app_context():
        user, r1, r2, client = _quota_merge_setup(300_000, 10)
        r1_id, r2_id = r1.id, r2.id
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1_id, r2_id], "delete_originals": True})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        merged_id = resp.get_json()["recording_id"]
        merged = db.session.get(Recording, merged_id)

        fake_storage = _FakeStorage()
        with patch("src.services.recording_merge.get_storage_service", return_value=fake_storage), \
             patch("src.services.recording_merge._concat_audio", side_effect=_sized_concat(500_000)), \
             patch("src.services.recording_merge.job_queue.enqueue", return_value=1):
            run_merge_job(merged, {"source_ids": [r1_id, r2_id], "delete_originals": True})

        assert db.session.get(Recording, r1_id) is None
        assert db.session.get(Recording, r2_id) is None
        assert storage_used(user.id) == 500_000 <= 1024 * 1024


def test_run_merge_job_refuses_merged_audio_over_quota_after_deletion():
    """The worker checks the exact net (merged size minus the source audio
    that will be freed) before storing: a merged file that lands over the
    quota is refused, nothing is stored, and the sources keep their audio."""
    from src.services.recording_merge import MergeError, create_merge_recording, run_merge_job
    import pytest
    with app.app_context():
        for create_kwargs, params in (
            ({"delete_originals": True}, {"delete_originals": True}),
            ({"remove_original_audio": True}, {"remove_original_audio": True}),
        ):
            user = _mk_user()
            user.storage_quota_mb = 1
            db.session.commit()
            r1 = _mk_recording(user, title="A", file_size=400_000)
            r2 = _mk_recording(user, title="B", file_size=400_000)
            r1_id, r2_id = r1.id, r2.id
            with _endpoint_mocks():
                merged = create_merge_recording(user, [r1_id, r2_id], **create_kwargs)
            merged_id = merged.id

            fake_storage = _FakeStorage()
            upload = MagicMock(side_effect=fake_storage.upload_local_file)
            fake_storage.upload_local_file = upload
            with patch("src.services.recording_merge.get_storage_service", return_value=fake_storage), \
                 patch("src.services.recording_merge._concat_audio", side_effect=_sized_concat(1_100_000)), \
                 patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue:
                with pytest.raises(MergeError, match="storage quota"):
                    run_merge_job(merged, {"source_ids": [r1_id, r2_id], **params})

            upload.assert_not_called()
            enqueue.assert_not_called()
            db.session.expire_all()
            merged = db.session.get(Recording, merged_id)
            assert merged.audio_path is None and merged.file_size is None
            for rid in (r1_id, r2_id):
                source = db.session.get(Recording, rid)
                assert source is not None and source.audio_deleted_at is None


def test_run_merge_job_empty_output_raises():
    from src.services.recording_merge import create_merge_recording, run_merge_job, MergeError
    import pytest
    with app.app_context():
        user = _mk_user()
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1.id, r2.id])

        def _empty_concat(input_paths, output_path, spans=None):
            open(output_path, "wb").close()  # zero-byte

        with patch("src.services.recording_merge.get_storage_service", return_value=_FakeStorage()), \
             patch("src.services.recording_merge._concat_audio", side_effect=_empty_concat), \
             patch("src.services.recording_merge.job_queue.enqueue", return_value=1):
            with pytest.raises(MergeError):
                run_merge_job(merged, {"source_ids": [r1.id, r2.id]})


def test_merge_over_quota_returns_507():
    with app.app_context():
        user = _mk_user(quota_mb=1)
        r1 = _mk_recording(user, title="A", file_size=400_000)
        r2 = _mk_recording(user, title="B", file_size=400_000)
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 507
        body = resp.get_json()
        assert body["code"] == "storage_quota_exceeded"
        assert body["merge_options"] == ["remove_original_audio", "delete_originals"]
        assert Recording.query.filter_by(user_id=user.id).count() == 2
        enqueue.assert_not_called()


def test_single_merge_within_quota_succeeds():
    from src.services.recording_merge import run_merge_job
    from src.services.storage_quota import storage_used
    with app.app_context():
        user = _mk_user(quota_mb=3)
        r1 = _mk_recording(user, title="A", file_size=600_000)
        r2 = _mk_recording(user, title="B", file_size=600_000)
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        merged = db.session.get(Recording, resp.get_json()["recording_id"])
        with _worker_mocks(merged_size=700_000) as (_storage, enqueue):
            run_merge_job(merged, {"source_ids": [r1.id, r2.id]})
        db.session.expire_all()
        merged = db.session.get(Recording, merged.id)
        assert merged.file_size == 700_000
        assert merged.audio_path.startswith("local://")
        assert enqueue.call_args.kwargs["job_type"] == "transcribe"
        assert storage_used(user.id) == 1_900_000


def test_concurrent_merges_cannot_both_exceed_quota():
    """Two merges queued before either stores its audio: both pass the
    request-time estimate (the placeholders hold no bytes), so the worker
    re-checks the exact merged size when storing. Simulated in sequence, as
    the workers serialize: the first stores, the second refuses."""
    import pytest
    from src.services.recording_merge import MergeError, run_merge_job
    from src.services.storage_quota import storage_used
    with app.app_context():
        user = _mk_user(quota_mb=3)
        a1 = _mk_recording(user, title="A1", file_size=400_000)
        a2 = _mk_recording(user, title="A2", file_size=400_000)
        b1 = _mk_recording(user, title="B1", file_size=400_000)
        b2 = _mk_recording(user, title="B2", file_size=400_000)
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp_a = client.post("/api/recordings/merge",
                                 json={"recording_ids": [a1.id, a2.id]})
            resp_b = client.post("/api/recordings/merge",
                                 json={"recording_ids": [b1.id, b2.id]})
        assert resp_a.status_code == 200 and resp_b.status_code == 200
        merged_a = db.session.get(Recording, resp_a.get_json()["recording_id"])
        merged_b = db.session.get(Recording, resp_b.get_json()["recording_id"])
        assert merged_a.audio_path is None and merged_a.file_size is None
        assert merged_b.audio_path is None and merged_b.file_size is None

        with _worker_mocks(merged_size=900_000):
            run_merge_job(merged_a, {"source_ids": [a1.id, a2.id]})

        with _worker_mocks(merged_size=900_000) as (_storage, enqueue_b):
            with pytest.raises(MergeError) as refused:
                run_merge_job(merged_b, {"source_ids": [b1.id, b2.id]})
        assert "quota" in str(refused.value).lower()
        enqueue_b.assert_not_called()

        db.session.expire_all()
        assert db.session.get(Recording, merged_a.id).file_size == 900_000
        refused_row = db.session.get(Recording, merged_b.id)
        assert refused_row.audio_path is None and refused_row.file_size is None
        assert storage_used(user.id) == 2_500_000
        for rid in (b1.id, b2.id):
            source = db.session.get(Recording, rid)
            assert source is not None and source.audio_deleted_at is None


def test_merge_worker_rechecks_quota_under_lock_after_upload():
    """The interleaving the sequential test cannot reach: this merge passes
    the pre-upload check, another merge stores its file while this one is
    uploading, and the definitive reserve under the quota lock refuses it
    and removes the uploaded object. Simulated by committing the concurrent
    recording inside the fake upload, with no threads or sleeps."""
    import pytest
    from src.services.recording_merge import MergeError, run_merge_job
    from src.services.storage_quota import storage_used
    with app.app_context():
        user = _mk_user(quota_mb=3)
        b1 = _mk_recording(user, title="B1", file_size=400_000)
        b2 = _mk_recording(user, title="B2", file_size=400_000)
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [b1.id, b2.id]})
        assert resp.status_code == 200
        merged = db.session.get(Recording, resp.get_json()["recording_id"])

        def _store_concurrently(local_path, key, *, content_type=None, delete_source=False):
            _mk_recording(user, title="Concurrent", file_size=1_600_000)
            return _FakeStoredObject(locator=f"local://{key}", key=key)

        with _worker_mocks(merged_size=900_000) as (storage, enqueue):
            storage.upload_local_file = MagicMock(side_effect=_store_concurrently)
            with pytest.raises(MergeError) as refused:
                run_merge_job(merged, {"source_ids": [b1.id, b2.id]})
        assert "quota" in str(refused.value).lower()
        enqueue.assert_not_called()
        assert len(storage.deleted) == 1
        db.session.expire_all()
        refused_row = db.session.get(Recording, merged.id)
        assert refused_row.audio_path is None and refused_row.file_size is None
        assert storage_used(user.id) == 2_400_000


# --------------------------------------------------------------------------- #
# #323 — Merge-from-recording (stitch straight into a merge, no double transcribe)
# --------------------------------------------------------------------------- #

def test_create_merge_recording_require_settled_false_accepts_processing_source():
    from src.services.recording_merge import create_merge_recording, MergeError
    with app.app_context():
        user = _mk_user()
        done = _mk_recording(user, title="Existing", status="COMPLETED")
        # The freshly-stitched clip is NOT completed yet, but its audio is ready.
        clip = _mk_recording(user, title="Clip", status="PROCESSING")
        # With the guard on, the clip is rejected...
        with _endpoint_mocks():
            import pytest
            with pytest.raises(MergeError):
                create_merge_recording(user, [done.id, clip.id])
        # ...with require_settled off (trusted stitch path), it is accepted.
        with _endpoint_mocks() as enqueue:
            merged = create_merge_recording(user, [done.id, clip.id], require_settled=False)
        assert merged.processing_source == "merge"
        assert enqueue.call_args.kwargs["job_type"] == "merge"
        assert enqueue.call_args.kwargs["params"]["source_ids"] == [done.id, clip.id]


def test_try_kickoff_merge_substitutes_self_and_enqueues():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        existing = _mk_recording(user, title="Existing", status="COMPLETED")
        clip = _mk_recording(user, title="Clip", status="PROCESSING")  # just stitched
        metadata = {"merge_intent": {"order": [existing.id, "__self__"], "delete_originals": True, "title": "Combined"}}
        with _endpoint_mocks() as enqueue:
            handled = _try_kickoff_merge(clip, user.id, metadata)
        assert handled is True
        # A merge job was enqueued with the clip's real id substituted for __self__
        assert enqueue.call_args.kwargs["job_type"] == "merge"
        assert enqueue.call_args.kwargs["params"]["source_ids"] == [existing.id, clip.id]
        assert enqueue.call_args.kwargs["params"]["delete_originals"] is True


def test_try_kickoff_merge_no_intent_falls_through():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        clip = _mk_recording(user, title="Clip", status="PROCESSING")
        assert _try_kickoff_merge(clip, user.id, {}) is False
        # order without the __self__ placeholder is ignored (falls through)
        assert _try_kickoff_merge(clip, user.id, {"merge_intent": {"order": [1, 2]}}) is False


def test_try_kickoff_merge_other_users_source_falls_through():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        me = _mk_user()
        other = _mk_user()
        clip = _mk_recording(me, title="Clip", status="PROCESSING")
        theirs = _mk_recording(other, title="Theirs", status="COMPLETED")
        metadata = {"merge_intent": {"order": [theirs.id, "__self__"], "delete_originals": True}}
        with _endpoint_mocks():
            # create_merge_recording raises MergeError (not owned) -> falls through
            assert _try_kickoff_merge(clip, me.id, metadata) is False


def test_stitch_rejects_processing_source():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        existing = _mk_recording(user, title="Busy", status="PROCESSING")
        clip = _mk_recording(user, title="Clip", status="PENDING")
        metadata = {"merge_intent": {"order": [existing.id, "__self__"]}}
        with _endpoint_mocks() as enqueue:
            assert _try_kickoff_merge(clip, user.id, metadata) is False
        enqueue.assert_not_called()


def test_stitch_accepts_settled_sources():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        existing = _mk_recording(user, title="Done", status="COMPLETED")
        clip = _mk_recording(user, title="Clip", status="COMPLETED")
        metadata = {"merge_intent": {"order": [existing.id, "__self__"]}}
        with _endpoint_mocks() as enqueue:
            assert _try_kickoff_merge(clip, user.id, metadata) is True
        assert enqueue.call_args.kwargs["params"]["source_ids"] == [existing.id, clip.id]


def test_stitch_allows_just_produced_clip():
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        user = _mk_user()
        existing = _mk_recording(user, title="Done", status="COMPLETED")
        # The just-stitched clip is not settled yet, but its audio is final.
        clip = _mk_recording(user, title="Clip", status="PENDING")
        metadata = {"merge_intent": {"order": ["__self__", existing.id]}}
        with _endpoint_mocks() as enqueue:
            assert _try_kickoff_merge(clip, user.id, metadata) is True
        assert enqueue.call_args.kwargs["params"]["source_ids"] == [clip.id, existing.id]


def test_create_merge_recording_settled_exempt_ids_only_exempts_listed():
    import pytest
    from src.services.recording_merge import create_merge_recording, MergeError
    with app.app_context():
        user = _mk_user()
        busy = _mk_recording(user, title="Busy", status="PROCESSING")
        clip = _mk_recording(user, title="Clip", status="PENDING")
        done = _mk_recording(user, title="Done", status="COMPLETED")
        with _endpoint_mocks():
            with pytest.raises(MergeError):
                create_merge_recording(user, [busy.id, clip.id], settled_exempt_ids={clip.id})
            merged = create_merge_recording(user, [done.id, clip.id], settled_exempt_ids={clip.id})
        assert merged.processing_source == "merge"


# --------------------------------------------------------------------------- #
# #323 — Merge metadata preservation (notes pick, participants/tags union)
# --------------------------------------------------------------------------- #

def test_merge_notes_default_is_first_source():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", notes="alpha notes")
        b = _mk_recording(user, title="B", notes="beta notes")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])
        assert merged.notes == "alpha notes"


def test_merge_notes_explicit_source():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", notes="alpha notes")
        b = _mk_recording(user, title="B", notes="beta notes")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id], notes_source_id=b.id)
        assert merged.notes == "beta notes"


def test_merge_notes_none_keeps_no_notes():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", notes="alpha notes")
        b = _mk_recording(user, title="B", notes="beta notes")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id], notes_source_id=None)
        assert merged.notes is None


def test_merge_participants_unioned_dedup_case_insensitive():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", participants="Alice, Bob")
        b = _mk_recording(user, title="B", participants="bob, Carol")
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])
        parts = [p.strip() for p in (merged.participants or "").split(",") if p.strip()]
        assert parts == ["Alice", "Bob", "Carol"]


def test_merge_tags_unioned_first_source_first():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        t1 = Tag(name=f"t1_{uuid.uuid4().hex[:6]}", user_id=user.id)
        t2 = Tag(name=f"t2_{uuid.uuid4().hex[:6]}", user_id=user.id)
        db.session.add_all([t1, t2])
        db.session.commit()
        a = _mk_recording(user, title="A")
        db.session.add(RecordingTag(recording_id=a.id, tag_id=t1.id, order=1))
        b = _mk_recording(user, title="B")
        db.session.add(RecordingTag(recording_id=b.id, tag_id=t2.id, order=1))
        db.session.add(RecordingTag(recording_id=b.id, tag_id=t1.id, order=2))  # dup of a's tag
        db.session.commit()
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])
        assert [t.id for t in merged.tags] == [t1.id, t2.id]


def test_merge_copies_only_the_tags_the_user_may_apply():
    # A recipient's personal tag on a source, and a tag of a group the
    # merging user is not in, stay behind (src/services/tag_apply.py)
    from src.models import Group, GroupMembership, InternalShare
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user, other = _mk_user(), _mk_user("mo")
        mine_group, their_group = Group(name=f"mg_{uuid.uuid4().hex[:6]}"), Group(name=f"tg_{uuid.uuid4().hex[:6]}")
        db.session.add_all([mine_group, their_group])
        db.session.commit()
        db.session.add_all([GroupMembership(group_id=mine_group.id, user_id=user.id, role="member"),
                            GroupMembership(group_id=their_group.id, user_id=other.id, role="admin")])
        own = Tag(name=f"own_{uuid.uuid4().hex[:6]}", user_id=user.id)
        foreign = Tag(name=f"foreign_{uuid.uuid4().hex[:6]}", user_id=other.id)
        team = Tag(name=f"team_{uuid.uuid4().hex[:6]}", user_id=user.id, group_id=mine_group.id)
        theirs = Tag(name=f"theirs_{uuid.uuid4().hex[:6]}", user_id=other.id, group_id=their_group.id)
        db.session.add_all([own, foreign, team, theirs])
        db.session.commit()
        a = _mk_recording(user, title="A")
        b = _mk_recording(user, title="B")
        db.session.add(InternalShare(recording_id=b.id, owner_id=user.id, shared_with_user_id=other.id,
                                     can_edit=True))
        db.session.add(RecordingTag(recording_id=a.id, tag_id=own.id, order=1))
        for order, tag in enumerate((foreign, team, theirs), 1):
            db.session.add(RecordingTag(recording_id=b.id, tag_id=tag.id, order=order))
        db.session.commit()
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])
        assert [t.id for t in merged.tags] == [own.id, team.id]
        # The sources keep their tags
        assert [t.id for t in db.session.get(Recording, b.id).tags] == [foreign.id, team.id, theirs.id]


def test_merge_endpoint_passes_notes_source_id():
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", notes="alpha")
        b = _mk_recording(user, title="B", notes="beta")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge",
                               json={"recording_ids": [a.id, b.id], "notes_source_id": b.id})
        assert resp.status_code == 200
        merged = db.session.get(Recording, resp.get_json()["recording_id"])
        assert merged.notes == "beta"


def test_merge_prompt_variables_union_keeps_all_keys():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", prompt_variables={"agenda": "AAA"})
        b = _mk_recording(user, title="B", prompt_variables={"attendees": "BBB"})
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])
        assert merged.prompt_variables == {"agenda": "AAA", "attendees": "BBB"}


def test_merge_prompt_variables_conflict_reference_wins():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", prompt_variables={"agenda": "AAA"})
        b = _mk_recording(user, title="B", prompt_variables={"agenda": "BBB"})
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id], notes_source_id=b.id)
        assert merged.prompt_variables == {"agenda": "BBB"}


def test_merge_prompt_variables_conflict_default_reference_is_first():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", prompt_variables={"agenda": "AAA"})
        b = _mk_recording(user, title="B", prompt_variables={"agenda": "BBB"})
        with _endpoint_mocks():
            merged = create_merge_recording(user, [a.id, b.id])  # default reference = first
        assert merged.prompt_variables == {"agenda": "AAA"}


def test_merge_prompt_variables_kept_even_when_notes_dropped():
    from src.services.recording_merge import create_merge_recording
    with app.app_context():
        user = _mk_user()
        a = _mk_recording(user, title="A", notes="a", prompt_variables={"agenda": "AAA"})
        b = _mk_recording(user, title="B")
        with _endpoint_mocks():
            # "keep no notes" still unions prompt variables (they ride with tags).
            merged = create_merge_recording(user, [a.id, b.id], notes_source_id=None)
        assert merged.notes is None
        assert merged.prompt_variables == {"agenda": "AAA"}


# --------------------------------------------------------------------------- #
# Merge hardening: audit event, OWN authorization, quota source sum
# --------------------------------------------------------------------------- #

def test_merge_creation_emits_audit_event():
    import json as _json

    from src.models import AuditEvent
    with app.app_context():
        user = _mk_user("ma")
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        client = app.test_client()
        _login(client, user)
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge", json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        merged_id = resp.get_json()["recording_id"]
        rows = AuditEvent.query.filter_by(
            event="recording.merged", recording_id=merged_id).order_by(AuditEvent.id).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.actor_user_id == user.id
        assert row.recording_owner_id == user.id
        details = row.details if isinstance(row.details, dict) else _json.loads(row.details)
        assert details == {"count": 2}


def test_merge_owner_check_is_owner_only():
    """Merging is an OWN action: the owner may, a user with edit permission
    on another user's recording may not, and the worker re-checks ownership
    when the job runs."""
    import pytest

    from src.models import InternalShare
    from src.services.recording_merge import MergeError, create_merge_recording, run_merge_job
    with app.app_context():
        owner = _mk_user("ow")
        editor = _mk_user("ed")
        a = _mk_recording(owner, title="A")
        b = _mk_recording(owner, title="B")
        own = _mk_recording(editor, title="Own")
        db.session.add(InternalShare(recording_id=b.id, owner_id=owner.id,
                                     shared_with_user_id=editor.id, can_edit=True))
        db.session.commit()
        with _endpoint_mocks():
            with pytest.raises(MergeError):
                create_merge_recording(editor, [own.id, b.id])
            merged = create_merge_recording(owner, [a.id, b.id])
        # The source changes owner before the worker runs: the job refuses it.
        b_id = b.id
        source = db.session.get(Recording, b_id)
        source.user_id = editor.id
        db.session.commit()
        with _worker_mocks():
            with pytest.raises(MergeError):
                run_merge_job(merged, {"source_ids": [a.id, b_id]})


def test_merge_quota_sums_the_owned_sources():
    """The storage-quota pre-check sums the file sizes of the owned sources
    the merge would duplicate (originals kept with their audio)."""
    with app.app_context():
        user = _mk_user("qu")
        other = _mk_user("qo")
        r1 = _mk_recording(user, title="A", file_size=100)
        r2 = _mk_recording(user, title="B", file_size=200)
        _mk_recording(other, title="Theirs", file_size=999)
        client = app.test_client()
        _login(client, user)
        seen = []

        def _fake_check_room(u, needed=0):
            seen.append((u.id, needed))

        with _endpoint_mocks(), patch("src.services.storage_quota.check_room",
                                      side_effect=_fake_check_room):
            resp = client.post("/api/recordings/merge", json={"recording_ids": [r1.id, r2.id]})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert seen == [(user.id, 300)]


# --------------------------------------------------------------------------- #
# Merge follow-ups: the quota sentence, the worker quota check, the audit actor
# and the file count of the list
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("flags", [{}, {"delete_originals": True}, {"remove_original_audio": True}])
def test_merge_quota_refusal_has_a_sentence_about_the_merge(flags):
    """A merge refused for the storage quota says so in a sentence about the
    merge. The code, the status and the byte fields are those of every quota
    refusal, so API clients are unaffected."""
    with app.app_context():
        user, r1, r2, client = _quota_merge_setup(400_000, 30)
        with _endpoint_mocks() as enqueue:
            resp = client.post("/api/recordings/merge", json={"recording_ids": [r1.id, r2.id], **flags})
        assert resp.status_code == 507
        body = resp.get_json()
        assert body["code"] == "storage_quota_exceeded"
        assert body["used_bytes"] == 800_000 and body["quota_bytes"] == 1024 * 1024
        assert body["available_bytes"] == 1024 * 1024 - 800_000
        assert body["file_bytes"] > 0
        assert body["error"].startswith("This merge would exceed your storage quota: 781.3 KB of 1 MB used")
        assert "upload" not in body["error"].lower()
        assert ("merge_options" in body) == (not flags)
        enqueue.assert_not_called()


def test_merge_quota_sentence_is_translated():
    with app.app_context():
        user, r1, r2, client = _quota_merge_setup(400_000, 30)
        user.ui_language = "de"
        db.session.commit()
        with _endpoint_mocks():
            resp = client.post("/api/recordings/merge", json={"recording_ids": [r1.id, r2.id]},
                               headers={"Accept-Language": "de"})
        body = resp.get_json()
        assert resp.status_code == 507 and body["code"] == "storage_quota_exceeded"
        assert body["error"].startswith("Diese Zusammenführung würde Ihr Speicherkontingent überschreiten")


def test_v1_merge_quota_refusal_has_the_same_body():
    """POST /api/v1/recordings/merge is the same view: the same sentence."""
    from src.models import APIToken
    from src.utils.token_auth import hash_token
    with app.app_context():
        user, r1, r2, _client = _quota_merge_setup(400_000, 30)
        plain = f"tok-{uuid.uuid4().hex}"
        db.session.add(APIToken(user_id=user.id, token_hash=hash_token(plain), name="mq"))
        db.session.commit()
        with _endpoint_mocks():
            resp = app.test_client().post("/api/v1/recordings/merge",
                                          json={"recording_ids": [r1.id, r2.id], "delete_originals": True},
                                          headers={"Authorization": f"Bearer {plain}"})
        assert resp.status_code == 507, resp.get_data(as_text=True)
        body = resp.get_json()
        assert body["code"] == "storage_quota_exceeded" and "merge_options" not in body
        assert body["error"].startswith("This merge would exceed your storage quota")


@pytest.mark.parametrize("flags", [{}, {"delete_originals": True}, {"remove_original_audio": True}])
def test_merge_worker_refuses_before_storing_in_every_mode(flags):
    """The worker checks the exact merged size once before the upload, for a
    merge that keeps its sources and for one that deletes them or removes
    their audio: nothing is uploaded and the sources stay as they are."""
    from src.services.recording_merge import MergeError, create_merge_recording, run_merge_job
    with app.app_context():
        user = _mk_user(quota_mb=1)
        r1 = _mk_recording(user, title="A", file_size=100_000)
        r2 = _mk_recording(user, title="B", file_size=100_000)
        r1_id, r2_id = r1.id, r2.id
        with _endpoint_mocks():
            merged = create_merge_recording(user, [r1_id, r2_id], **flags)
        merged_id = merged.id

        fake_storage = _FakeStorage()
        upload = MagicMock(side_effect=fake_storage.upload_local_file)
        fake_storage.upload_local_file = upload
        # Keeping the sources needs the whole merged file, the other two modes
        # the growth over the 200,000 bytes they free: 1,300,000 fits neither.
        with patch("src.services.recording_merge.get_storage_service", return_value=fake_storage), \
             patch("src.services.recording_merge._concat_audio", side_effect=_sized_concat(1_300_000)), \
             patch("src.services.storage_quota.reserve_room") as reserve, \
             patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue:
            with pytest.raises(MergeError, match="storage quota"):
                run_merge_job(merged, {"source_ids": [r1_id, r2_id], **flags})

        upload.assert_not_called()
        reserve.assert_not_called()
        enqueue.assert_not_called()
        assert fake_storage.deleted == []
        db.session.expire_all()
        merged = db.session.get(Recording, merged_id)
        assert merged.audio_path is None and merged.file_size is None
        for rid in (r1_id, r2_id):
            source = db.session.get(Recording, rid)
            assert source is not None and source.audio_deleted_at is None


def test_merge_started_from_a_recording_is_audited_with_its_user():
    """The stitch worker creates such a merge outside a request. The audit
    row names the user who started it, not the actor "system"."""
    from flask import has_request_context
    from src.models import AuditEvent
    from src.services.recording_stitch import _try_kickoff_merge
    with app.app_context():
        assert not has_request_context()
        user = _mk_user("mk")
        existing = _mk_recording(user, title="Existing", status="COMPLETED")
        clip = _mk_recording(user, title="Clip", status="PROCESSING")
        metadata = {"merge_intent": {"order": [existing.id, "__self__"], "title": "Combined"}}
        with _endpoint_mocks():
            assert _try_kickoff_merge(clip, user.id, metadata) is True
        merged = Recording.query.filter_by(user_id=user.id, title="Combined").one()
        row = AuditEvent.query.filter_by(event="recording.merged", recording_id=merged.id).one()
        assert (row.actor_kind, row.actor_user_id, row.actor_token_id) == ("session", user.id, None)
        assert row.recording_owner_id == user.id
        assert row.ip is None and row.user_agent is None


def test_merge_from_a_request_keeps_the_actor_of_the_request():
    """An API token that merges is recorded as that token, as before."""
    from src.models import APIToken, AuditEvent
    from src.utils.token_auth import hash_token
    with app.app_context():
        user = _mk_user("mt")
        r1 = _mk_recording(user, title="A")
        r2 = _mk_recording(user, title="B")
        plain = f"tok-{uuid.uuid4().hex}"
        token = APIToken(user_id=user.id, token_hash=hash_token(plain), name="mt")
        db.session.add(token)
        db.session.commit()
        with _endpoint_mocks():
            resp = app.test_client().post("/api/v1/recordings/merge", json={"recording_ids": [r1.id, r2.id]},
                                          headers={"Authorization": f"Bearer {plain}"})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        row = AuditEvent.query.filter_by(event="recording.merged",
                                         recording_id=resp.get_json()["recording_id"]).one()
        assert (row.actor_kind, row.actor_user_id, row.actor_token_id) == ("api_token", user.id, token.id)


def test_recording_list_has_the_file_count_for_the_merge_dialog():
    """The merge dialog reads attachment_count from the list rows: the number
    of files of each recording, and 0 while files are turned off."""
    from src.models import SystemSetting
    from src.utils import system_settings
    with app.app_context():
        row = SystemSetting.query.filter_by(key="enable_attachments").first()
        before = row.value if row else None
        user = _mk_user("fc")
        with_files = _mk_recording(user, title="With files")
        without = _mk_recording(user, title="Without files")
        _attach(with_files, "a.pdf", 10, 1)
        _attach(with_files, "b.pdf", 10, 2)
        client = app.test_client()
        _login(client, user)
        try:
            system_settings.save("enable_attachments", "true")
            rows = {r["id"]: r for r in client.get("/api/recordings?per_page=100").get_json()["recordings"]}
            assert rows[with_files.id]["attachment_count"] == 2
            assert rows[without.id]["attachment_count"] == 0
            # The per-row path of single-row callers gives the same number.
            assert db.session.get(Recording, with_files.id).to_list_dict(viewer_user=user)["attachment_count"] == 2
            system_settings.save("enable_attachments", "false")
            rows = {r["id"]: r for r in client.get("/api/recordings?per_page=100").get_json()["recordings"]}
            assert rows[with_files.id]["attachment_count"] == 0
            assert db.session.get(Recording, with_files.id).to_list_dict(viewer_user=user)["attachment_count"] == 0
        finally:
            system_settings.save("enable_attachments", before)
