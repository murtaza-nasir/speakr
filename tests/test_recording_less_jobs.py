"""Recording-less ``ingest_upload`` jobs of deferred sliced-upload joins.

A deferred join part has no placeholder recording: its job names the part's
RecordingSession through ``ProcessingJob.session_id`` and is created with
``recording_id`` NULL. These tests cover enqueueing and deduplication, the
worker dispatch and permanent failure, retry/delete on the owner routes'
service, purge/recovery of session orphans, the admin details scoping and
the omission from the user-facing queue status.

SHARED-DB: every row a test makes belongs to a user it creates, and the
fixture removes those users' jobs, sessions, recordings and the users.
"""

import json
import os
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from src.app import app, db
from src.models import ProcessingJob, Recording, RecordingSession, User
from src.models.upload_join import UploadJoinGroup
from src.services import admin_jobs, job_actions
from src.services.job_queue import job_queue
from tests.support import login_client

USERS = []

sqlite_only = pytest.mark.skipif(
    os.environ.get("PYTEST_DATABASE_URI", "").startswith("postgresql"),
    reason="PostgreSQL enforces the foreign key, so no orphan job can be made")


@pytest.fixture(autouse=True)
def _world():
    job_queue.init_app(app)
    with app.app_context():
        yield
        db.session.rollback()
        for uid in USERS:
            ProcessingJob.query.filter_by(user_id=uid).delete(synchronize_session=False)
            RecordingSession.query.filter_by(user_id=uid).delete(synchronize_session=False)
            UploadJoinGroup.query.filter_by(user_id=uid).delete(synchronize_session=False)
            rec_ids = [r.id for r in Recording.query.filter_by(user_id=uid).all()]
            if rec_ids:
                Recording.query.filter(Recording.id.in_(rec_ids)).delete(synchronize_session=False)
            row = db.session.get(User, uid)
            if row is not None:
                db.session.delete(row)
        db.session.commit()
        USERS.clear()


def _user():
    suffix = uuid.uuid4().hex[:8]
    row = User(username=f"rl_{suffix}", email=f"rl_{suffix}@local.test", password="x")
    db.session.add(row)
    db.session.commit()
    USERS.append(row.id)
    return row


def _session(owner, **fields):
    fields.setdefault("kind", "sliced_upload")
    fields.setdefault("status", "recording")
    fields.setdefault("upload_filename", "part.mp3")
    fields.setdefault("mime_type", "audio/mpeg")
    row = RecordingSession(user_id=owner.id, **fields)
    db.session.add(row)
    db.session.commit()
    return row


def _job(owner, session, **fields):
    fields.setdefault("recording_id", None)
    fields.setdefault("session_id", session.id if session is not None else None)
    fields.setdefault("job_type", "ingest_upload")
    fields.setdefault("status", "queued")
    fields.setdefault("is_new_upload", True)
    if session is not None and "params" not in fields:
        fields["params"] = json.dumps({"session_id": session.id})
    row = ProcessingJob(user_id=owner.id, **fields)
    db.session.add(row)
    db.session.commit()
    return row


def _claim(job):
    job = db.session.get(ProcessingJob, job.id)
    job.status = "processing"
    job.started_at = datetime.utcnow()
    db.session.commit()
    return job


# ------------------------------------------------------------ enqueue

def test_enqueue_recording_less_job_checks_ownership_and_dedupes_by_session():
    owner, other = _user(), _user()
    session = _session(owner)
    other_session = _session(other)

    with pytest.raises(ValueError, match="Only ingest_upload jobs may have no recording"):
        job_queue.enqueue(owner.id, None, "transcribe", params={"session_id": session.id})
    with pytest.raises(ValueError, match="requires params\\['session_id'\\]"):
        job_queue.enqueue(owner.id, None, "ingest_upload")
    with pytest.raises(ValueError, match="not found for user"):
        job_queue.enqueue(owner.id, None, "ingest_upload",
                          params={"session_id": str(uuid.uuid4())})
    with pytest.raises(ValueError, match="not found for user"):
        job_queue.enqueue(owner.id, None, "ingest_upload",
                          params={"session_id": other_session.id})

    job_id = job_queue.enqueue(owner.id, None, "ingest_upload",
                               params={"session_id": session.id}, is_new_upload=True)
    job = db.session.get(ProcessingJob, job_id)
    assert job.recording_id is None
    assert job.session_id == session.id
    assert job.status == "queued"
    assert job.is_new_upload is True
    assert json.loads(job.params) == {"session_id": session.id}
    assert Recording.query.filter_by(user_id=owner.id).count() == 0

    again = job_queue.enqueue(owner.id, None, "ingest_upload",
                              params={"session_id": session.id})
    assert again == job_id
    assert ProcessingJob.query.filter_by(user_id=owner.id).count() == 1

    # Once the active job has ended, a new job for the same session may queue.
    job.status = "completed"
    job.completed_at = datetime.utcnow()
    db.session.commit()
    next_id = job_queue.enqueue(owner.id, None, "ingest_upload",
                                params={"session_id": session.id})
    assert next_id != job_id
    assert ProcessingJob.query.filter_by(user_id=owner.id).count() == 2


# ------------------------------------------------------------ worker

def test_worker_dispatches_a_recording_less_job_to_the_join_ingest():
    owner = _user()
    session = _session(owner)
    job = _claim(_job(owner, session))

    with patch("src.api.recording_sessions.run_sliced_join_ingest") as run, \
         patch.object(job_queue, "_emit_completion_notices") as completion, \
         patch.object(job_queue, "_emit_failure_notices") as failure, \
         patch.object(job_queue, "_terminal_failure_error") as terminal:
        job_queue._process_job(job)

    run.assert_called_once_with(session.id, user_id=owner.id)
    completion.assert_not_called()
    failure.assert_not_called()
    terminal.assert_not_called()
    db.session.expire_all()
    fresh = db.session.get(ProcessingJob, job.id)
    assert fresh.status == "completed"
    assert fresh.error_message is None
    assert Recording.query.filter_by(user_id=owner.id).count() == 0


def test_worker_fails_a_recording_less_job_permanently_without_notices():
    from src.api.recording_sessions import SlicedUploadIngestError

    owner = _user()
    session = _session(owner)
    job = _claim(_job(owner, session))

    with patch("src.api.recording_sessions.run_sliced_join_ingest",
               side_effect=SlicedUploadIngestError("slices could not be joined")), \
         patch.object(job_queue, "_emit_completion_notices") as completion, \
         patch.object(job_queue, "_emit_failure_notices") as failure, \
         patch.object(job_queue, "_terminal_failure_error") as terminal:
        job_queue._process_job(job)

    completion.assert_not_called()
    failure.assert_not_called()
    terminal.assert_not_called()
    db.session.expire_all()
    fresh = db.session.get(ProcessingJob, job.id)
    assert fresh.status == "failed"
    assert fresh.retry_count == 1
    assert "slices could not be joined" in (fresh.error_message or "")
    assert fresh.completed_at is not None
    assert fresh.retry_after_at is None
    assert Recording.query.filter_by(user_id=owner.id).count() == 0


# ------------------------------------------------------------ owner actions

def test_retry_and_delete_handle_a_failed_recording_less_job():
    owner = _user()
    session = _session(owner)
    other_session = _session(owner)
    now = datetime.utcnow()
    failed = _job(owner, session, status="failed", error_message="boom", retry_count=3,
                  completed_at=now)
    blocker = _job(owner, session, status="queued")
    _job(owner, other_session, status="queued")

    refused = job_actions.retry(failed.id, owner)
    assert not refused.ok
    assert refused.status == 409
    assert refused.error == "recording_already_processing"
    db.session.expire_all()
    still = db.session.get(ProcessingJob, failed.id)
    assert still.status == "failed"
    assert still.retry_count == 3

    blocker_row = db.session.get(ProcessingJob, blocker.id)
    blocker_row.status = "completed"
    blocker_row.completed_at = now
    db.session.commit()

    # The active job of the other session does not block this session's retry.
    retried = job_actions.retry(failed.id, owner)
    assert retried.ok and retried.result == "retried"
    db.session.expire_all()
    resumed = db.session.get(ProcessingJob, failed.id)
    assert resumed.status == "queued"
    assert resumed.error_message is None
    assert resumed.retry_count == 0
    assert resumed.started_at is None and resumed.completed_at is None
    assert resumed.retry_after_at is None

    resumed.status = "failed"
    resumed.error_message = "failed again"
    resumed.completed_at = datetime.utcnow()
    resumed.retry_count = 1
    db.session.commit()
    with patch("src.services.job_actions.get_storage_service") as get_storage:
        deleted = job_actions.delete(failed.id, owner)
    assert deleted.ok and deleted.result == "deleted"
    assert deleted.recording_deleted is False
    assert not get_storage.called
    db.session.expire_all()
    assert db.session.get(ProcessingJob, failed.id) is None
    assert db.session.get(RecordingSession, session.id) is not None


@pytest.mark.parametrize("status", ["failed", "aborted", "expired", "finalized"])
def test_retry_refuses_a_recording_less_job_whose_session_ended(status):
    owner = _user()
    session = _session(owner, status=status)
    now = datetime.utcnow()
    failed = _job(owner, session, status="failed", error_message="boom",
                  retry_count=2, completed_at=now)

    refused = job_actions.retry(failed.id, owner)
    assert not refused.ok
    assert refused.status == 409
    assert refused.error == "job_session_ended"
    db.session.expire_all()
    still = db.session.get(ProcessingJob, failed.id)
    assert still.status == "failed"
    assert still.retry_count == 2


@pytest.mark.parametrize("missing", ["deleted", "sessionless"])
def test_retry_refuses_a_recording_less_job_without_a_session(missing):
    owner = _user()
    session = _session(owner)
    failed = _job(owner, session, status="failed", error_message="boom",
                  retry_count=2, completed_at=datetime.utcnow())
    if missing == "deleted":
        db.session.delete(session)
    else:
        failed.session_id = None
    db.session.commit()

    refused = job_actions.retry(failed.id, owner)
    assert not refused.ok
    assert refused.status == 409
    assert refused.error == "job_session_ended"
    db.session.expire_all()
    still = db.session.get(ProcessingJob, failed.id)
    assert still.status == "failed"
    assert still.retry_count == 2


@pytest.mark.parametrize("status", ["recording", "finalizing"])
def test_retry_is_allowed_while_the_session_is_still_active(status):
    owner = _user()
    session = _session(owner, status=status)
    failed = _job(owner, session, status="failed", error_message="boom",
                  completed_at=datetime.utcnow())

    retried = job_actions.retry(failed.id, owner)
    assert retried.ok and retried.result == "retried"
    db.session.expire_all()
    row = db.session.get(ProcessingJob, failed.id)
    assert row.status == "queued"
    assert row.retry_count == 0


# ------------------------------------------------------------ orphan recovery

@sqlite_only
def test_purge_orphaned_jobs_removes_session_orphans_and_keeps_live_ones():
    owner = _user()
    live_session = _session(owner)
    live_job = _job(owner, live_session)

    gone_session = _session(owner)
    orphan_job = _job(owner, gone_session)
    gone_id = gone_session.id
    db.session.delete(gone_session)
    db.session.commit()

    sessionless = _job(owner, None)

    orphan_id, sessionless_id, live_id, live_session_id = (
        orphan_job.id, sessionless.id, live_job.id, live_session.id)
    deleted = job_queue.purge_orphaned_jobs()

    assert deleted >= 2
    db.session.expire_all()
    assert db.session.get(ProcessingJob, orphan_id) is None
    assert db.session.get(ProcessingJob, sessionless_id) is None
    assert db.session.get(ProcessingJob, live_id) is not None
    assert db.session.get(RecordingSession, gone_id) is None
    assert db.session.get(RecordingSession, live_session_id) is not None


def test_recover_orphaned_jobs_requeues_session_jobs_and_finishes_canceled_ones():
    owner = _user()
    session = _session(owner)
    canceled_session = _session(owner)
    running = _claim(_job(owner, session))
    canceled = _claim(_job(owner, canceled_session))
    canceled.cancel_requested_at = datetime.utcnow()
    db.session.commit()
    sessionless = _claim(_job(owner, None))
    running_id, canceled_id, sessionless_id = running.id, canceled.id, sessionless.id
    session_id, canceled_session_id = session.id, canceled_session.id

    job_queue.recover_orphaned_jobs()

    db.session.expire_all()
    assert db.session.get(ProcessingJob, sessionless_id) is None
    assert db.session.get(ProcessingJob, canceled_id) is None
    resumed = db.session.get(ProcessingJob, running_id)
    assert resumed.status == "queued"
    assert resumed.started_at is None
    assert db.session.get(RecordingSession, session_id) is not None
    assert db.session.get(RecordingSession, canceled_session_id) is not None


# ------------------------------------------------------------ admin and status

def test_admin_details_scopes_recording_less_siblings_and_hides_session_id():
    owner = _user()
    session = _session(owner)
    other_session = _session(owner)
    now = datetime.utcnow()
    target = _job(owner, session, status="failed", error_message="oops", completed_at=now)
    sibling = _job(owner, session, status="failed", error_message="also", completed_at=now)
    unrelated = _job(owner, other_session, status="failed", error_message="else", completed_at=now)

    row = admin_jobs.details(target.id)

    assert row is not None
    assert row["recording_id"] is None
    assert "session_id" not in row
    assert "params" not in row
    assert session.id not in json.dumps(row)
    others = row["other_jobs"]
    assert [o["id"] for o in others] == [sibling.id]
    assert unrelated.id not in [o["id"] for o in others]
    assert all("session_id" not in o and "params" not in o for o in others)
    assert admin_jobs.job_row(target.id) is not None
    assert "session_id" not in admin_jobs.job_row(target.id)


def test_job_queue_status_omits_recording_less_jobs():
    owner = _user()
    session = _session(owner)
    queued_less = _job(owner, session, status="queued")
    failed_less = _job(owner, session, status="failed", error_message="x",
                       completed_at=datetime.utcnow())
    rec = Recording(user_id=owner.id, title="Normal recording", status="QUEUED",
                    audio_path="local://normal", original_filename="normal.mp3")
    db.session.add(rec)
    db.session.commit()
    normal = _job(owner, None, status="queued", params=None,
                  recording_id=rec.id, session_id=None, job_type="transcribe")

    client = login_client(app, owner)
    response = client.get("/api/recordings/job-queue-status")
    assert response.status_code == 200, response.data
    listed = {j["id"] for j in response.get_json()["jobs"]}
    assert normal.id in listed
    assert queued_less.id not in listed
    assert failed_less.id not in listed
