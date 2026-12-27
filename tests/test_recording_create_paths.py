"""Every path that creates a recording applies the same defaults.

The paths: an upload (the ingestion pipeline behind POST /upload, the share
target, API v1 uploads, sliced uploads and the file monitor), a joined
upload, a merge and a live-session finalize. Each is driven with and
without a typed title, and the new recording is checked against the shared
rules of src/services/recording_create.py: the owner, the upload title rule,
the initial flags, the timestamps, no per-user rows and one recording.created
event. The differences each path keeps on purpose (status, source, file
name, audio-only flag) are listed in EXPECTED.

SHARED-DB: every test uses its own users and removes what it created.
"""

import io
import os
import re
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from flask import g
from flask.testing import FlaskClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import ProcessingJob, Recording, RecordingSession, RecordingTag, User
from src.models.sharing import SharedRecordingState
from src.models.upload_join import UploadJoinPart
from src.models.recording_status import INITIAL_STATUSES
from src.services.recording_create import announce_created, new_recording
from src.utils.titles import is_placeholder_title, placeholder_title

app.config["WTF_CSRF_ENABLED"] = False

TYPED = "  Board review  "


class _Client(FlaskClient):
    def open(self, *args, **kwargs):
        g.pop('_login_user', None)
        return super().open(*args, **kwargs)


_users = []


@pytest.fixture
def ctx(tmp_path):
    folder = app.config.get("UPLOAD_FOLDER")
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    with app.app_context():
        yield tmp_path
        db.session.rollback()
        for uid in _users:
            RecordingSession.query.filter_by(user_id=uid).delete()
            UploadJoinPart.query.filter_by(user_id=uid).delete()
            rec_ids = [r.id for r in Recording.query.filter_by(user_id=uid).all()]
            if rec_ids:
                for model in (RecordingTag, ProcessingJob, SharedRecordingState):
                    model.query.filter(model.recording_id.in_(rec_ids)).delete(synchronize_session=False)
                Recording.query.filter(Recording.id.in_(rec_ids)).delete(synchronize_session=False)
            User.query.filter_by(id=uid).delete()
        db.session.commit()
        _users.clear()
    app.config["UPLOAD_FOLDER"] = folder


def _user():
    s = uuid.uuid4().hex[:8]
    u = User(username=f"rc_{s}", email=f"rc_{s}@local.test", password="x")
    db.session.add(u)
    db.session.commit()
    _users.append(u.id)
    return u


def _client(user):
    c = _Client(app, app.response_class)
    with c.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    return c


class _Stored:
    def __init__(self, locator):
        self.locator = locator
        self.key = locator


class _FakeStorage:
    def __init__(self, staging):
        self.staging = str(staging)

    def get_staging_dir(self):
        os.makedirs(self.staging, exist_ok=True)
        return self.staging

    def build_recording_key(self, original_filename, recording_id=None, *, now=None):
        return f"recordings/test/{recording_id}/{original_filename}"

    def upload_local_file(self, local_path, key, *, content_type=None, delete_source=False):
        return _Stored(f"local://{key}")

    def delete(self, locator, missing_ok=True):
        return True

    def exists(self, locator):
        return True


@contextmanager
def _mocks(tmp_path):
    """Storage, probes and the job queue of the upload pipeline; the webhook sender."""
    def _convert(filepath, **kwargs):
        r = MagicMock()
        r.output_path = filepath
        r.was_converted = r.was_compressed = False
        return r

    with patch("src.services.recording_ingestion.get_storage_service", return_value=_FakeStorage(tmp_path / "staging")), \
         patch("src.services.recording_ingestion.get_codec_info",
               return_value={"has_video": False, "audio_codec": "mp3", "duration": 60.0}), \
         patch("src.services.recording_ingestion.convert_if_needed", side_effect=_convert), \
         patch("src.services.recording_ingestion.get_duration", return_value=60.0), \
         patch("src.services.recording_ingestion.get_creation_date", return_value=None), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as webhook, \
         patch("src.services.job_queue.job_queue.enqueue", return_value=1):
        yield webhook


def _upload(client, name, title, **form):
    data = dict(form)
    if title is not None:
        data["title"] = title
    data["file"] = (io.BytesIO(os.urandom(2048)), name)
    return client.post("/upload", data=data, content_type="multipart/form-data")


# ------------------------------------------------------------------ the paths

def _create_by_upload(user, tmp_path, title):
    resp = _upload(_client(user), "board.mp3", title)
    assert resp.status_code == 202, resp.get_data(as_text=True)[:300]
    return resp.get_json()["id"]


def _create_by_join(user, tmp_path, title):
    c, group = _client(user), uuid.uuid4().hex
    for i in range(2):
        resp = _upload(c, f"board_part{i + 1}.mp3", title,
                       join_group=group, join_index=str(i), join_count="2")
        assert resp.status_code == 202, resp.get_data(as_text=True)[:300]
    return resp.get_json()["id"]


def _create_by_merge(user, tmp_path, title):
    from src.services import recording_merge
    sources = [Recording(user_id=user.id, title=f"Part {i}", original_filename=f"p{i}.mp3",
                         status="COMPLETED", audio_path=f"local://p{i}.mp3",
                         meeting_date=datetime(2026, 1, 1, 9, i))
               for i in range(2)]
    db.session.add_all(sources)
    db.session.commit()
    with patch.object(recording_merge, "_validate_sources", return_value=sources):
        merged = recording_merge.create_merge_recording(user, [s.id for s in sources], title=title)
    return merged.id


def _create_by_session(user, tmp_path, title):
    c = _client(user)
    sid = c.post("/upload/session", json={"mime_type": "audio/webm"}).get_json()["session_id"]
    c.post(f"/upload/session/{sid}/chunks/1", data=b"\x00" * 100, content_type="application/octet-stream")
    body = {"title": title} if title is not None else {}
    resp = c.post(f"/upload/session/{sid}/finalize", json=body)
    assert resp.status_code == 202, resp.get_data(as_text=True)[:300]
    return resp.get_json()["recording_id"]


def _create_by_recovery(user, tmp_path, title):
    """A session the browser left: the hourly cleanup finishes it."""
    from src.api.recording_sessions import cleanup_expired_sessions
    assert title is None  # nobody types a title for a recovered session
    c = _client(user)
    sid = c.post("/upload/session", json={"mime_type": "audio/webm"}).get_json()["session_id"]
    c.post(f"/upload/session/{sid}/chunks/1", data=b"\x00" * 100, content_type="application/octet-stream")
    session = db.session.get(RecordingSession, sid)
    session.last_seen_at = datetime.utcnow() - timedelta(days=30)
    db.session.commit()
    cleanup_expired_sessions(app)
    db.session.expire_all()
    return db.session.get(RecordingSession, sid).finalized_recording_id


SESSION_NAME = r"\d{4}-\d{2}-\d{2} \d{2}-\d{2}\.webm"

# The differences each path keeps on purpose.
EXPECTED = {
    "upload": dict(create=_create_by_upload, status="PENDING", source="upload",
                   # keep_audio_only: the effective flag of the form and VIDEO_RETENTION
                   filename=re.compile(r"board\.mp3"), keep_audio_only=None, stored=True),
    "join": dict(create=_create_by_join, status="QUEUED", source="upload",
                 filename=re.compile(r"board_part1\.m4a"), keep_audio_only=True, stored=False),
    "merge": dict(create=_create_by_merge, status="QUEUED", source="merge",
                  filename=re.compile(r"(Board review|Part 0 \(merged\))\.m4a"), keep_audio_only=True,
                  stored=False),
    "session": dict(create=_create_by_session, status="STITCHING", source="recording_session",
                    filename=re.compile(r"Recording " + SESSION_NAME), keep_audio_only=False,
                    stored=False),
    "recovered": dict(create=_create_by_recovery, status="STITCHING", source="recording_session",
                      filename=re.compile(r"Recovered recording " + SESSION_NAME), keep_audio_only=False,
                      stored=False, typed=False),
}


@pytest.mark.parametrize("path,typed", [
    pytest.param(path, typed, id=f"{path}-{'typed-title' if typed else 'no-title'}")
    for path in sorted(EXPECTED) for typed in (True, False)
    if not typed or EXPECTED[path].get("typed", True)])
def test_every_creation_path_applies_the_shared_defaults(ctx, path, typed):
    expected = EXPECTED[path]
    user = _user()
    with _mocks(ctx) as webhook:
        rec_id = expected["create"](user, ctx, TYPED if typed else None)
    db.session.expire_all()
    rec = db.session.get(Recording, rec_id)

    # The owner and the title rule of an upload
    assert rec.user_id == user.id
    if typed:
        assert (rec.title, rec.title_source) == ("Board review", "user")
    else:
        assert rec.title == placeholder_title(rec.original_filename)
        assert rec.title_source is None
        assert is_placeholder_title(rec.title, rec.original_filename)
        if path in ("session", "recovered"):
            # A live session's name is already a readable title
            assert rec.title == rec.original_filename[:-len(".webm")]

    # Initial flags and timestamps
    assert rec.status in INITIAL_STATUSES
    assert (rec.is_inbox, rec.is_highlighted, rec.is_archived, rec.deletion_exempt) == (True, False, False, False)
    assert rec.created_at is not None and rec.updated_at is not None and rec.meeting_date is not None
    assert rec.completed_at is None and rec.error_message is None and rec.transcription is None

    # No per-user rows, and one recording.created
    assert SharedRecordingState.query.filter_by(recording_id=rec.id).count() == 0
    created = [c for c in webhook.call_args_list if c.kwargs.get("event_type") == "recording.created"
               and c.kwargs["data"]["recording_id"] == rec.id]
    assert len(created) == 1

    # The deliberate differences
    assert rec.status == expected["status"]
    assert rec.processing_source == expected["source"]
    assert expected["filename"].fullmatch(rec.original_filename), rec.original_filename
    if expected["keep_audio_only"] is not None:
        assert rec.keep_audio_only is expected["keep_audio_only"]
    assert bool(rec.audio_path) is expected["stored"]


# ------------------------------------------------------------------ the factory

def test_the_factory_refuses_a_status_a_recording_does_not_start_in(ctx):
    user = _user()
    for status in ("COMPLETED", "PROCESSING", "FAILED"):
        with pytest.raises(ValueError):
            new_recording(user.id, source="upload", status=status, original_filename="a.mp3",
                          meeting_date=datetime.utcnow())


def test_the_factory_needs_a_file_name_for_the_placeholder(ctx):
    user = _user()
    with pytest.raises(ValueError):
        new_recording(user.id, source="upload", status="PENDING", original_filename=None,
                      meeting_date=datetime.utcnow(), title="Typed")


def test_the_factory_adds_without_flushing(ctx):
    """Callers place the folder before the first flush (folder_assign.assign_folder)."""
    user = _user()
    rec = new_recording(user.id, source="upload", status="PENDING", original_filename="a.mp3",
                        meeting_date=datetime.utcnow())
    assert rec in db.session.new and rec.id is None
    db.session.rollback()


# ------------------------------------------------------------------ the announcement

def test_the_announcement_is_sent_once_the_recording_is_committed(ctx):
    user = _user()
    rec = new_recording(user.id, source="upload", status="PENDING", original_filename="a.mp3",
                        meeting_date=datetime.utcnow())
    with patch("src.services.webhook_dispatch.emit_webhook_event") as webhook:
        with pytest.raises(ValueError):
            announce_created(rec)  # pending
        db.session.flush()
        db.session.commit()
        announce_created(rec)
    assert [c.kwargs["event_type"] for c in webhook.call_args_list] == ["recording.created"]
    assert webhook.call_args.kwargs["data"]["recording_id"] == rec.id


def test_the_announcement_refuses_a_recording_never_added(ctx):
    with pytest.raises(ValueError):
        announce_created(Recording(title="loose"))


# ------------------------------------------------------------------ the title rule

def test_a_session_name_is_its_own_placeholder_and_an_upload_name_is_not():
    for name in ("Recording 2026-12-03 14-05.webm", "Recovered recording 2026-12-03 14-05.mp4"):
        stem = name.rsplit(".", 1)[0]
        assert placeholder_title(name) == stem
        assert is_placeholder_title(stem, name)
        assert is_placeholder_title(f"Recording - {name}", name)
    assert placeholder_title("board.mp3") == "Recording - board.mp3"
    assert not is_placeholder_title("board", "board.mp3")
    assert not is_placeholder_title("Recording 2026-12-03 14-05", "board.mp3")
