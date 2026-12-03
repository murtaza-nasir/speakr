"""Every path that asks "is it still processing" gives the owner's answers.

The owner's decisions on the status sets (src/models/recording_status.py):

- A STITCHING recording is not idle: the "needs" filters leave it out.
- A STITCHING recording may be reset. A waiting stitch job is retired, a
  running one is left to finish, and the live session keeps its chunks.
- The inbox list and the processing count of the account page count every
  recording in progress, QUEUED and STITCHING included.
- The admin and API v1 statistics count QUEUED as pending and STITCHING as
  processing, and the API v1 status filter matches the same way.

SHARED-DB: users, recordings, sessions, jobs and tokens are removed afterwards.
"""
import os
import re
import secrets
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, ProcessingJob, Recording, RecordingSession, User
from src.models.recording_status import IN_PROGRESS_STATUSES, RECORDING_STATUSES

app.config["WTF_CSRF_ENABLED"] = False


@pytest.fixture
def world():
    from src.utils.token_auth import hash_token
    with app.app_context():
        n = f"sts_{secrets.token_hex(4)}"
        u = User(username=n, email=f"{n}@local.test", password="x", is_admin=True)
        db.session.add(u)
        db.session.commit()
        recs = {}
        for status in RECORDING_STATUSES:
            r = Recording(user_id=u.id, title=status, status=status, original_filename="a.wav",
                          is_inbox=True, transcription=None, summary=None)
            db.session.add(r)
            db.session.commit()
            recs[status] = r.id
        plain = f"tok-{secrets.token_urlsafe(16)}"
        t = APIToken(user_id=u.id, token_hash=hash_token(plain), name="t")
        db.session.add(t)
        db.session.commit()
        ids = dict(user=u.id, recs=recs, token=plain, token_id=t.id)
    yield ids
    with app.app_context():
        db.session.rollback()
        RecordingSession.query.filter_by(user_id=ids["user"]).delete()
        ProcessingJob.query.filter(ProcessingJob.recording_id.in_(ids["recs"].values())).delete(
            synchronize_session=False)
        APIToken.query.filter_by(user_id=ids["user"]).delete()
        Recording.query.filter_by(user_id=ids["user"]).delete()
        db.session.delete(db.session.get(User, ids["user"]))
        db.session.commit()


def _client(uid):
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    return c


def test_the_needs_filters_leave_out_every_recording_in_progress(world):
    from sqlalchemy import select
    from src.services.recording_filters import needs_transcription_condition
    with app.app_context():
        stmt = select(Recording.title).where(needs_transcription_condition(),
                                             Recording.user_id == world["user"])
        titles = {row[0] for row in db.session.execute(stmt)}
    assert titles == {"COMPLETED", "FAILED"}
    assert "STITCHING" not in titles


def test_a_stitching_recording_can_be_reset_and_keeps_its_session(world):
    rid = world["recs"]["STITCHING"]
    with app.app_context():
        s = RecordingSession(user_id=world["user"], status="finalizing", mime_type="audio/webm",
                             finalized_recording_id=rid, chunk_count=3)
        db.session.add(s)
        db.session.add(ProcessingJob(user_id=world["user"], recording_id=rid, job_type="stitch",
                                     status="queued", params='{"session_id": "%s"}' % s.id))
        db.session.commit()
        sid = s.id
    resp = _client(world["user"]).post(f"/recording/{rid}/reset_status")
    assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
    with app.app_context():
        assert db.session.get(Recording, rid).status == "FAILED"
        assert [j.status for j in ProcessingJob.query.filter_by(recording_id=rid)] == ["failed"]
        session = db.session.get(RecordingSession, sid)
        assert session.status == "finalizing"
        assert session.finalized_recording_id == rid


def test_a_reset_leaves_a_running_stitch_to_finish(world):
    rid = world["recs"]["STITCHING"]
    with app.app_context():
        db.session.add(ProcessingJob(user_id=world["user"], recording_id=rid, job_type="stitch",
                                     status="processing", params="{}"))
        db.session.commit()
    assert _client(world["user"]).post(f"/recording/{rid}/reset_status").status_code == 200
    with app.app_context():
        assert [j.status for j in ProcessingJob.query.filter_by(recording_id=rid)] == ["processing"]


def test_the_stale_session_sweep_still_stitches_a_reset_recording(world, monkeypatch):
    """The chunks of a reset live recording stay recoverable."""
    from src.api import recording_sessions
    rid = world["recs"]["STITCHING"]
    with app.app_context():
        s = RecordingSession(user_id=world["user"], status="finalizing", mime_type="audio/webm",
                             finalized_recording_id=rid, chunk_count=3,
                             last_seen_at=datetime.utcnow() - timedelta(days=30))
        db.session.add(s)
        db.session.commit()
        sid = s.id
    assert _client(world["user"]).post(f"/recording/{rid}/reset_status").status_code == 200
    queued = []
    monkeypatch.setattr(recording_sessions.job_queue, "enqueue",
                        lambda **kw: queued.append((kw["recording_id"], kw["job_type"], kw["params"])))
    recording_sessions.cleanup_expired_sessions(app)
    assert (rid, "stitch", {"session_id": sid}) in queued


def test_the_inbox_lists_every_recording_in_progress(world):
    data = _client(world["user"]).get("/api/inbox_recordings").get_json()
    rows = data if isinstance(data, list) else data.get("recordings", data)
    titles = {r["title"] for r in rows if r["id"] in world["recs"].values()}
    assert titles == set(IN_PROGRESS_STATUSES)


def test_the_account_page_counts_every_recording_in_progress(world):
    html = _client(world["user"]).get("/account").get_data(as_text=True)
    m = re.search(r"(\d+)\s*</span>\s*<span[^>]*data-i18n=\"account\.processingRecordings\"", html)
    assert m, "processing count not found on the account page"
    assert int(m.group(1)) == len(IN_PROGRESS_STATUSES)


def test_api_v1_stats_count_queued_as_pending_and_stitching_as_processing(world):
    c = app.test_client()
    stats = c.get("/api/v1/stats", headers={"Authorization": f"Bearer {world['token']}"}).get_json()
    counts = stats["recordings"]
    assert counts["pending"] == 2          # PENDING, QUEUED
    assert counts["processing"] == 3       # STITCHING, PROCESSING, SUMMARIZING
    assert counts["completed"] == 1 and counts["failed"] == 1
    assert counts["total"] == len(RECORDING_STATUSES)


@pytest.mark.parametrize("name,expected", [
    ("pending", {"PENDING", "QUEUED"}),
    ("processing", {"STITCHING", "PROCESSING", "SUMMARIZING"}),
    ("completed", {"COMPLETED"}),
    ("failed", {"FAILED"}),
])
def test_api_v1_status_filter(world, name, expected):
    c = app.test_client()
    resp = c.get(f"/api/v1/recordings?status={name}&per_page=100",
                 headers={"Authorization": f"Bearer {world['token']}"})
    assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
    titles = {r["title"] for r in resp.get_json()["recordings"]}
    assert titles == expected


def test_admin_stats_count_queued_as_pending_and_stitching_as_processing(world):
    c = _client(world["user"])
    before = c.get("/admin/stats").get_json()
    with app.app_context():
        for status in ("QUEUED", "STITCHING"):
            db.session.add(Recording(user_id=world["user"], title=f"extra {status}", status=status,
                                     original_filename="a.wav"))
        db.session.commit()
    after = c.get("/admin/stats").get_json()
    assert after["pending_recordings"] - before["pending_recordings"] == 1
    assert after["processing_recordings"] - before["processing_recordings"] == 1
