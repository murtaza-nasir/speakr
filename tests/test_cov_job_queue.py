"""Coverage-focused tests for src/services/job_queue.py (FairJobQueue).

These complement tests/test_job_queue_race_condition.py (which covers the
atomic-claim concurrency path). Here we drive the public + internal methods
directly with workers OFF (conftest sets JOB_QUEUE_WORKERS=SUMMARY_QUEUE_WORKERS=0),
mocking the task functions, storage materialize layer, and webhook emission so
no real audio processing or network I/O happens.

Shared-DB note: the pytest session DB is shared across test files and the
queue singleton is global, so every assertion is scoped to job/recording IDs
this module created (tracked per-test and cleaned up).
"""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from src.app import app
from src.database import db
from src.models import ProcessingJob, Recording, User
from src.services.job_queue import (
    FairJobQueue,
    job_queue,
    TRANSCRIPTION_JOBS,
    SUMMARY_JOBS,
    MAX_RETRIES,
    jobs_for_queue,
    JOB_RUNNERS,
    QUEUES,
)

# PostgreSQL enforces the foreign key of processing_job.recording_id and
# cascades a deleted recording to its jobs, so a job of a missing recording
# cannot exist there; the orphans these tests set up are SQLite-only (#625).
sqlite_only = pytest.mark.skipif(
    os.environ.get("PYTEST_DATABASE_URI", "").startswith("postgresql"),
    reason="PostgreSQL enforces the foreign key, so no orphan job can be made")



# --------------------------------------------------------------------------
# Fixtures / helpers
# --------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _bind_queue():
    """Bind the singleton queue to the test app and reset round-robin state."""
    job_queue.init_app(app)
    yield


_user_counter = {"n": 0}


def _make_user():
    """Create a unique throwaway user, returning its id."""
    _user_counter["n"] += 1
    n = _user_counter["n"]
    suffix = f"{os.getpid()}_{n}_{datetime.utcnow().timestamp()}"
    user = User(username=f"jq_{n}_{os.getpid()}"[:20],
                email=f"jq_{suffix}@example.com")
    if hasattr(user, "password"):
        user.password = "unused"
    db.session.add(user)
    db.session.commit()
    return user.id


def _make_recording(user_id, status="PENDING", audio_path="/tmp/jq_test.mp3",
                    original_filename="orig.mp3"):
    rec = Recording(
        user_id=user_id,
        title="JQ Test Recording",
        audio_path=audio_path,
        original_filename=original_filename,
        status=status,
    )
    db.session.add(rec)
    db.session.commit()
    return rec.id


class _Tracker:
    """Tracks created job/recording/user ids for cleanup."""

    def __init__(self):
        self.job_ids = []
        self.recording_ids = []
        self.user_ids = []

    def cleanup(self):
        for jid in self.job_ids:
            j = db.session.get(ProcessingJob, jid)
            if j:
                db.session.delete(j)
        # also delete any jobs attached to our recordings (e.g. follow-ups)
        for rid in self.recording_ids:
            for j in ProcessingJob.query.filter_by(recording_id=rid).all():
                db.session.delete(j)
        db.session.commit()
        for rid in self.recording_ids:
            r = db.session.get(Recording, rid)
            if r:
                db.session.delete(r)
        db.session.commit()
        for uid in self.user_ids:
            u = db.session.get(User, uid)
            if u:
                db.session.delete(u)
        db.session.commit()


@pytest.fixture
def track():
    with app.app_context():
        t = _Tracker()
        try:
            yield t
        finally:
            t.cleanup()


def _fake_materialized(path):
    """A storage service whose materialize() yields an object with local_path."""
    storage = MagicMock()
    mat = MagicMock()
    mat.local_path = path

    @contextmanager
    def _materialize(audio_path):
        yield mat

    storage.materialize.side_effect = _materialize
    return storage


# --------------------------------------------------------------------------
# Singleton
# --------------------------------------------------------------------------

def test_singleton_identity():
    assert FairJobQueue() is job_queue
    assert FairJobQueue() is FairJobQueue()


# --------------------------------------------------------------------------
# enqueue
# --------------------------------------------------------------------------

def test_enqueue_creates_transcribe_job_and_sets_recording_queued(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="PENDING"); track.recording_ids.append(rid)

    jid = job_queue.enqueue(uid, rid, "transcribe",
                            params={"language": "en"}, is_new_upload=True)
    track.job_ids.append(jid)

    job = db.session.get(ProcessingJob, jid)
    assert job.job_type == "transcribe"
    assert job.status == "queued"
    assert job.user_id == uid
    assert job.recording_id == rid
    assert job.is_new_upload is True
    assert json.loads(job.params) == {"language": "en"}

    rec = db.session.get(Recording, rid)
    assert rec.status == "QUEUED"


def test_enqueue_summary_job_sets_recording_summarizing(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    jid = job_queue.enqueue(uid, rid, "summarize")
    track.job_ids.append(jid)

    job = db.session.get(ProcessingJob, jid)
    assert job.job_type == "summarize"
    assert job.params is None  # no params -> stored as NULL
    assert db.session.get(Recording, rid).status == "SUMMARIZING"


def test_enqueue_dedupes_same_type_active_job(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    jid1 = job_queue.enqueue(uid, rid, "transcribe")
    track.job_ids.append(jid1)
    jid2 = job_queue.enqueue(uid, rid, "transcribe")

    assert jid1 == jid2  # returns existing job id, no duplicate
    count = ProcessingJob.query.filter_by(recording_id=rid,
                                          job_type="transcribe").count()
    assert count == 1


def test_enqueue_allows_different_job_types_to_coexist(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    jid1 = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid1)
    jid2 = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid2)

    assert jid1 != jid2
    assert ProcessingJob.query.filter_by(recording_id=rid).count() == 2


def test_enqueue_does_not_autostart_when_workers_zero(track):
    """With JOB_QUEUE_WORKERS=0, enqueue calls start() but no threads spawn."""
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    assert job_queue._transcription_workers == []
    assert job_queue._summary_workers == []
    # reset _running flag so other tests' enqueue path keeps exercising start()
    job_queue._running = False


# --------------------------------------------------------------------------
# _claim_next_job
# --------------------------------------------------------------------------

def test_claim_returns_none_when_no_matching_jobs(track):
    # A queued job of another type is not claimed and stays queued.
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)

    assert job_queue._claim_next_job(["__nonexistent_type__"], "transcription") is None

    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid).status == "queued"
    assert db.session.get(Recording, rid).status == "QUEUED"


def test_claim_marks_job_processing_and_recording_processing(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)

    claimed = job_queue._claim_next_job(["transcribe"], "transcription")
    assert claimed is not None
    assert claimed.id == jid
    assert claimed.status == "processing"
    assert claimed.started_at is not None

    assert db.session.get(Recording, rid).status == "PROCESSING"


def test_claim_picks_oldest_queued_job_for_user(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid1 = _make_recording(uid); track.recording_ids.append(rid1)
    rid2 = _make_recording(uid); track.recording_ids.append(rid2)

    j1 = job_queue.enqueue(uid, rid1, "transcribe"); track.job_ids.append(j1)
    j2 = job_queue.enqueue(uid, rid2, "transcribe"); track.job_ids.append(j2)
    # Force j1 to be older.
    job = db.session.get(ProcessingJob, j1)
    job.created_at = datetime.utcnow() - timedelta(minutes=5)
    db.session.commit()

    claimed = job_queue._claim_next_job(["transcribe"], "transcription")
    assert claimed.id == j1


def test_claim_summary_queue_uses_separate_cursor(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)

    claimed = job_queue._claim_next_job(SUMMARY_JOBS, "summary")
    assert claimed.id == jid


# --------------------------------------------------------------------------
# fairness / round-robin across users
# --------------------------------------------------------------------------

def test_round_robin_across_two_users(track):
    u1 = _make_user(); track.user_ids.append(u1)
    u2 = _make_user(); track.user_ids.append(u2)
    r1 = _make_recording(u1); track.recording_ids.append(r1)
    r2 = _make_recording(u2); track.recording_ids.append(r2)
    r1b = _make_recording(u1); track.recording_ids.append(r1b)

    # u1 enqueues two jobs first (oldest), u2 enqueues one in the middle.
    j1 = job_queue.enqueue(u1, r1, "transcribe"); track.job_ids.append(j1)
    # make u1's jobs the oldest by user-min so u1 sorts first
    db.session.get(ProcessingJob, j1).created_at = datetime.utcnow() - timedelta(minutes=10)
    db.session.commit()
    j2 = job_queue.enqueue(u2, r2, "transcribe"); track.job_ids.append(j2)
    j1b = job_queue.enqueue(u1, r1b, "transcribe"); track.job_ids.append(j1b)

    first = job_queue._claim_next_job(["transcribe"], "transcription")
    # u1 has the oldest min(created_at) so it goes first (cursor was None)
    assert first.user_id == u1
    second = job_queue._claim_next_job(["transcribe"], "transcription")
    # Round-robin: after u1, the next distinct user (u2) should be served.
    assert second.user_id == u2
    third = job_queue._claim_next_job(["transcribe"], "transcription")
    # Back to u1 for its remaining job.
    assert third.user_id == u1


def test_round_robin_cursor_advances_across_three_users(track):
    """A user who just had a turn waits, even while holding the oldest job.

    u1 keeps the globally-oldest queued job after its first claim, so it stays
    at ``user_ids[0]``; the next turn must still go to u2, who has not had one.
    """
    u1 = _make_user(); track.user_ids.append(u1)
    u2 = _make_user(); track.user_ids.append(u2)
    u3 = _make_user(); track.user_ids.append(u3)
    # u1 owns TWO recordings/jobs so it keeps a queued job after the first claim.
    r1a = _make_recording(u1); track.recording_ids.append(r1a)
    r1b = _make_recording(u1); track.recording_ids.append(r1b)
    r2 = _make_recording(u2); track.recording_ids.append(r2)
    r3 = _make_recording(u3); track.recording_ids.append(r3)

    j1a = job_queue.enqueue(u1, r1a, "transcribe"); track.job_ids.append(j1a)
    j1b = job_queue.enqueue(u1, r1b, "transcribe"); track.job_ids.append(j1b)
    j2 = job_queue.enqueue(u2, r2, "transcribe"); track.job_ids.append(j2)
    j3 = job_queue.enqueue(u3, r3, "transcribe"); track.job_ids.append(j3)

    # Force created_at so the user ordering by min(created_at) is u1 < u2 < u3,
    # AND u1 still holds the oldest queued job even after one of its jobs is
    # claimed (both u1 jobs predate u2/u3).
    now = datetime.utcnow()
    db.session.get(ProcessingJob, j1a).created_at = now - timedelta(minutes=30)
    db.session.get(ProcessingJob, j1b).created_at = now - timedelta(minutes=29)
    db.session.get(ProcessingJob, j2).created_at = now - timedelta(minutes=20)
    db.session.get(ProcessingJob, j3).created_at = now - timedelta(minutes=10)
    db.session.commit()

    first = job_queue._claim_next_job(["transcribe"], "transcription")
    assert first.user_id == u1            # no turns yet -> user_ids[0] == u1

    second = job_queue._claim_next_job(["transcribe"], "transcription")
    # u1 still owns the globally-oldest queued job (j1b), so user_ids stays
    # [u1, u2, u3]. u1 has had a turn and u2 has not, so u2 goes next.
    assert second.user_id == u2


# --------------------------------------------------------------------------
# _process_job dispatch routing
# --------------------------------------------------------------------------

def _claim(rid, job_types, queue_name):
    return job_queue._claim_next_job(job_types, queue_name)


def test_process_job_transcribe_dispatches_task_and_completes(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe",
                            params={"language": "fr", "tag_id": 7})
    track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    fake_task = MagicMock()
    storage = _fake_materialized("/tmp/jq_test.mp3")

    with patch("src.tasks.processing.transcribe_audio_task", fake_task), \
         patch("src.services.storage.get_storage_service", return_value=storage), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook") as started, \
         patch.object(job_queue, "_emit_completion_webhook") as completed:
        job_queue._process_job(job)

    fake_task.assert_called_once()
    _, kwargs = fake_task.call_args
    assert kwargs["language"] == "fr"
    assert kwargs["tag_id"] == 7
    # positional: app_context, recording_id, filepath, filename, start_time
    args = fake_task.call_args[0]
    assert args[1] == rid
    assert args[2] == "/tmp/jq_test.mp3"

    started.assert_called_once_with("transcribe", rid)
    completed.assert_called_once_with("transcribe", rid)

    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "completed"
    assert refreshed.completed_at is not None


def test_transcribe_uses_original_filename_when_set(track):
    """When recording.original_filename is set, it is passed to the ASR task.

    Mutation guard for `_run_audio_job` line 432
    (`recording.original_filename or os.path.basename(filepath)`): the
    `or`->`and` mutation yields `original_filename and basename` == basename
    whenever original_filename is truthy, wrongly dropping the real filename.
    The materialized basename ("mat_name.mp3") is deliberately different from
    the original_filename ("my recording.mp3") so the two are distinguishable.
    """
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED",
                          original_filename="my recording.mp3")
    track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    fake_task = MagicMock()
    storage = _fake_materialized("/var/tmp/mat_name.mp3")
    with patch("src.tasks.processing.transcribe_audio_task", fake_task), \
         patch("src.services.storage.get_storage_service", return_value=storage), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    fake_task.assert_called_once()
    # positional: app_context, recording_id, filepath, filename_for_asr, start
    args = fake_task.call_args[0]
    assert args[3] == "my recording.mp3"     # original filename, NOT basename


def test_transcribe_falls_back_to_basename_when_no_original_filename(track):
    """When original_filename is empty, the materialized basename is used.

    Same line-432 guard from the other direction: with an empty
    original_filename, the correct `or` expression returns
    basename(filepath); the `and` mutant would return the empty string.
    """
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED", original_filename="")
    track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    fake_task = MagicMock()
    storage = _fake_materialized("/var/tmp/materialized_basename.mp3")
    with patch("src.tasks.processing.transcribe_audio_task", fake_task), \
         patch("src.services.storage.get_storage_service", return_value=storage), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    fake_task.assert_called_once()
    args = fake_task.call_args[0]
    assert args[3] == "materialized_basename.mp3"   # basename fallback, not ""


def test_process_job_summarize_dispatches_summary_task(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize",
                            params={"custom_prompt": "Hi", "user_id": uid})
    track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    fake_task = MagicMock()
    with patch("src.tasks.processing.generate_summary_only_task", fake_task), \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    fake_task.assert_called_once()
    kwargs = fake_task.call_args[1]
    assert kwargs["custom_prompt_override"] == "Hi"
    assert kwargs["user_id"] == uid
    assert db.session.get(ProcessingJob, jid).status == "completed"


def test_process_job_reprocess_transcription_routes_to_transcribe_task(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "reprocess_transcription",
                            params={"min_speakers": 2})
    track.job_ids.append(jid)
    job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")

    fake_task = MagicMock()
    storage = _fake_materialized("/tmp/jq_test.mp3")
    with patch("src.tasks.processing.transcribe_audio_task", fake_task), \
         patch("src.services.storage.get_storage_service", return_value=storage), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    fake_task.assert_called_once()
    assert fake_task.call_args[1]["min_speakers"] == 2
    assert db.session.get(ProcessingJob, jid).status == "completed"


def test_process_job_reprocess_summary_routes_to_summary_task(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "reprocess_summary",
                            params={"custom_prompt_append": True})
    track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    fake_task = MagicMock()
    with patch("src.tasks.processing.generate_summary_only_task", fake_task), \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    fake_task.assert_called_once()
    assert fake_task.call_args[1]["custom_prompt_append"] is True
    assert db.session.get(ProcessingJob, jid).status == "completed"


def test_process_job_unknown_type_fails(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    # Insert a job with an unknown type directly (enqueue won't validate it,
    # but the claim path filters by type list, so create + claim manually).
    job = ProcessingJob(user_id=uid, recording_id=rid,
                        job_type="bogus_type", status="processing",
                        started_at=datetime.utcnow())
    db.session.add(job); db.session.commit()
    track.job_ids.append(job.id)

    with patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, job.id)
    # "Unknown job type" is not in the permanent-error list, so it is a
    # transient failure: re-queued for retry (retry_count < MAX_RETRIES).
    assert refreshed.status == "queued"
    assert refreshed.retry_count == 1
    assert "Unknown job type" in refreshed.error_message


# --------------------------------------------------------------------------
# success / failure / retry transitions
# --------------------------------------------------------------------------

def test_transient_failure_requeues_for_retry(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    boom = MagicMock(side_effect=RuntimeError("temporary network blip"))
    with patch("src.tasks.processing.generate_summary_only_task", boom):
        job_queue._process_job(job)

    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued"       # re-queued for retry
    assert refreshed.retry_count == 1
    assert refreshed.started_at is None
    assert "temporary network blip" in refreshed.error_message


def _fail_summary(track, error, retry_count=0):
    """Claim a new summary job, set its retry_count, and fail it with error."""
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")
    assert job is not None and job.id == jid
    db.session.get(ProcessingJob, jid).retry_count = retry_count
    db.session.commit()
    job = db.session.get(ProcessingJob, jid)
    with patch("src.tasks.processing.generate_summary_only_task", MagicMock(side_effect=error)), \
         patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)
    db.session.expire_all()
    return jid, rid


def test_transient_failure_sets_a_retry_delay(track):
    """A retry waited for nothing: a worker claimed it again within a second (#756)."""
    jid, _ = _fail_summary(track, RuntimeError("temporary network blip"))
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued" and refreshed.retry_count == 1
    assert refreshed.retry_after_at is not None and refreshed.retry_after_at > datetime.utcnow()

    # No worker claims it before its time.
    claimed = job_queue._claim_next_job(SUMMARY_JOBS, "summary")
    assert claimed is None or claimed.id != jid
    if claimed is not None:
        track.job_ids.append(claimed.id)

    # Once the time has passed it is claimed, and the delay is cleared.
    refreshed = db.session.get(ProcessingJob, jid)
    refreshed.retry_after_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    claimed = job_queue._claim_next_job(SUMMARY_JOBS, "summary")
    while claimed is not None and claimed.id != jid:
        claimed = job_queue._claim_next_job(SUMMARY_JOBS, "summary")
    assert claimed is not None and claimed.id == jid
    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid).retry_after_at is None


@pytest.mark.parametrize("attempts, expected", [(1, 5), (2, 10), (3, 20)])
def test_retry_delay_grows_with_each_attempt(track, monkeypatch, attempts, expected):
    monkeypatch.setattr("src.services.job_queue.MAX_RETRIES", 10)
    jid, _ = _fail_summary(track, RuntimeError("temporary network blip"), retry_count=attempts - 1)
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued"
    assert (refreshed.retry_after_at - datetime.utcnow()).total_seconds() == pytest.approx(expected, abs=1)


def test_retry_delay_is_capped():
    from src.services import job_queue as jq
    assert jq.retry_delay_seconds(20) == jq.RETRY_MAX_DELAY_SECONDS


def test_permanent_error_is_not_delayed_or_retried(track):
    jid, rid = _fail_summary(track, RuntimeError("Error code: 413 - file too large"))
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "failed" and refreshed.retry_count == 1
    assert refreshed.retry_after_at is None
    assert db.session.get(Recording, rid).status == "FAILED"


def test_permanent_error_fails_without_retry(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    boom = MagicMock(side_effect=RuntimeError("Error code: 401 - invalid api key"))
    with patch("src.tasks.processing.generate_summary_only_task", boom), \
         patch.object(job_queue, "_emit_failure_webhook") as fail_hook:
        job_queue._process_job(job)

    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "failed"
    assert refreshed.retry_count == 1   # incremented once, but not retried
    assert db.session.get(Recording, rid).status == "FAILED"
    fail_hook.assert_called_once()


def test_recording_deleted_while_the_job_runs_drops_the_job(track):
    """Deleting a recording mid-job gave StaleDataError, then
    PendingRollbackError in the failure handler, and retries (#432)."""
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    def delete_then_write(*args, **kwargs):
        rec = db.session.get(Recording, rid)
        # The user deletes the recording from another request
        with db.engine.begin() as conn:
            conn.execute(db.text("DELETE FROM processing_job WHERE recording_id = :r"), {"r": rid})
            conn.execute(db.text("DELETE FROM recording WHERE id = :r"), {"r": rid})
        rec.summary = "late result"
        db.session.commit()

    with patch("src.tasks.processing.generate_summary_only_task", side_effect=delete_then_write), \
         patch.object(job_queue, "_emit_failure_webhook") as fail_hook, \
         patch.object(job_queue, "_emit_failure_email") as fail_mail:
        job_queue._process_job(job)

    assert db.session.get(Recording, rid) is None
    assert db.session.get(ProcessingJob, jid) is None
    fail_hook.assert_not_called()
    fail_mail.assert_not_called()


def test_retry_exhaustion_marks_failed(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")
    # Pre-set retry_count so the next failure crosses MAX_RETRIES.
    db.session.get(ProcessingJob, jid).retry_count = MAX_RETRIES - 1
    db.session.commit()

    boom = MagicMock(side_effect=RuntimeError("transient again"))
    with patch("src.tasks.processing.generate_summary_only_task", boom), \
         patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)

    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "failed"
    assert refreshed.retry_count == MAX_RETRIES
    assert db.session.get(Recording, rid).status == "FAILED"


def test_process_job_missing_recording_fails(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    # Simulate the recording lookup returning None inside _process_job without
    # actually deleting the row (FK cascade would remove the job too). Patch
    # db.session.get so Recording lookups miss while ProcessingJob lookups hit.
    real_get = db.session.get

    def fake_get(model, ident, *a, **kw):
        if model is Recording:
            return None
        return real_get(model, ident, *a, **kw)

    with patch.object(db.session, "get", side_effect=fake_get), \
         patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)

    db.session.expire_all()
    # A recording that no longer exists is not retried (#432), and its job
    # is removed so it cannot be claimed again (#625).
    assert db.session.get(ProcessingJob, jid) is None


# --------------------------------------------------------------------------
# _is_permanent_error
# --------------------------------------------------------------------------

@pytest.mark.parametrize("msg", [
    "Error code: 400 - bad request",
    "Error code: 413 payload too large",
    "status 404 model not found",
    "Invalid API key provided",
    "quota exceeded for this month",
    "unsupported format",
])
def test_is_permanent_error_true(msg):
    assert job_queue._is_permanent_error(msg) is True


@pytest.mark.parametrize("msg", [
    "Error code: 500 - internal server error",
    "Connection timed out",
    "temporary network blip",
    "",
])
def test_is_permanent_error_false(msg):
    assert job_queue._is_permanent_error(msg) is False


# --------------------------------------------------------------------------
# started-webhook emission inside materialize block
# --------------------------------------------------------------------------

def test_started_webhook_skipped_when_file_missing(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")

    fake_task = MagicMock()
    storage = _fake_materialized("/tmp/does_not_exist_xyz.mp3")
    with patch("src.tasks.processing.transcribe_audio_task", fake_task), \
         patch("src.services.storage.get_storage_service", return_value=storage), \
         patch("os.path.exists", return_value=False), \
         patch.object(job_queue, "_emit_started_webhook") as started, \
         patch.object(job_queue, "_emit_completion_webhook"):
        job_queue._process_job(job)

    started.assert_not_called()           # file missing -> no started emit
    fake_task.assert_called_once()        # task still runs


def test_transcription_missing_audio_path_raises_and_fails(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, audio_path=""); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")

    with patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    # Missing audio_path raises a transient ValueError -> re-queued for retry.
    assert refreshed.status == "queued"
    assert refreshed.retry_count == 1
    assert "audio_path" in refreshed.error_message


def test_emit_started_webhook_dispatches_event(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_started_webhook("transcribe", rid)
    emit.assert_called_once()
    assert emit.call_args[1]["event_type"] == "recording.transcription.started"
    assert emit.call_args[1]["data"]["recording_id"] == rid


def test_emit_started_webhook_noop_for_unmapped_type(track):
    # The recording exists, so only the job type prevents the event.
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_started_webhook("summarize", rid)
    emit.assert_not_called()


def test_emit_completion_webhook_dispatches_event(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_completion_webhook("transcribe", rid)
    emit.assert_called_once()
    assert emit.call_args[1]["event_type"] == "recording.transcription.completed"
    # recording.summary.completed comes from the summary step itself (#412),
    # not from the job type.
    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_completion_webhook("summarize", rid)
    emit.assert_not_called()


def test_emit_failure_webhook_dispatches_event_and_truncates(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)

    long_err = "x" * 1000
    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_failure_webhook("transcribe", rid, long_err)
    emit.assert_called_once()
    assert emit.call_args[1]["event_type"] == "recording.transcription.failed"
    assert len(emit.call_args[1]["data"]["error"]) == 500


def test_emit_webhook_noop_when_recording_missing():
    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_completion_webhook("transcribe", 999999999)
    emit.assert_not_called()


# --------------------------------------------------------------------------
# queue status / counts / position
# --------------------------------------------------------------------------

def test_get_queue_status_counts(track):
    uid = _make_user(); track.user_ids.append(uid)
    rt = _make_recording(uid); track.recording_ids.append(rt)
    rs = _make_recording(uid); track.recording_ids.append(rs)

    base = job_queue.get_queue_status()
    jt = job_queue.enqueue(uid, rt, "transcribe"); track.job_ids.append(jt)
    js = job_queue.enqueue(uid, rs, "summarize"); track.job_ids.append(js)

    status = job_queue.get_queue_status()
    assert status["transcription_queue"]["queued"] >= base["transcription_queue"]["queued"] + 1
    assert status["summary_queue"]["queued"] >= base["summary_queue"]["queued"] + 1
    assert status["transcription_queue"]["workers"] == 0
    assert status["summary_queue"]["workers"] == 0
    assert "is_running" in status


def test_get_position_in_queue(track):
    uid = _make_user(); track.user_ids.append(uid)
    r1 = _make_recording(uid); track.recording_ids.append(r1)
    r2 = _make_recording(uid); track.recording_ids.append(r2)

    j1 = job_queue.enqueue(uid, r1, "transcribe"); track.job_ids.append(j1)
    db.session.get(ProcessingJob, j1).created_at = datetime.utcnow() - timedelta(minutes=30)
    db.session.commit()
    j2 = job_queue.enqueue(uid, r2, "transcribe"); track.job_ids.append(j2)

    pos1 = job_queue.get_position_in_queue(r1)
    pos2 = job_queue.get_position_in_queue(r2)
    assert pos1 is not None and pos2 is not None
    assert pos2 > pos1  # r2 enqueued later -> further back


def test_get_position_in_queue_none_for_unqueued():
    assert job_queue.get_position_in_queue(987654321) is None


def test_get_job_for_recording(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)

    job = job_queue.get_job_for_recording(rid)
    assert job is not None and job.id == jid
    assert job_queue.get_job_for_recording(987654321) is None


# --------------------------------------------------------------------------
# orphan recovery / cleanup
# --------------------------------------------------------------------------

def test_recover_orphaned_jobs(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    job = ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe",
                        status="processing", started_at=datetime.utcnow())
    db.session.add(job); db.session.commit()
    track.job_ids.append(job.id)

    job_queue.recover_orphaned_jobs()

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, job.id)
    assert refreshed.status == "queued"
    assert refreshed.started_at is None


@sqlite_only
def test_recover_orphaned_jobs_purges_missing_recordings(track):
    uid = _make_user(); track.user_ids.append(uid)
    job = ProcessingJob(user_id=uid, recording_id=987654321, job_type="transcribe",
                        status="processing", started_at=datetime.utcnow())
    db.session.add(job); db.session.commit()
    jid = job.id
    track.job_ids.append(jid)

    job_queue.recover_orphaned_jobs()

    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid) is None
    assert ProcessingJob.query.filter_by(recording_id=987654321, status="queued").count() == 0


@sqlite_only
def test_recover_orphaned_jobs_still_requeues_live_job(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    live = ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe",
                         status="processing", started_at=datetime.utcnow())
    dead = ProcessingJob(user_id=uid, recording_id=987654322, job_type="transcribe",
                         status="processing", started_at=datetime.utcnow())
    db.session.add_all([live, dead]); db.session.commit()
    live_id, dead_id = live.id, dead.id
    track.job_ids.extend([live_id, dead_id])

    job_queue.recover_orphaned_jobs()

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, live_id)
    assert refreshed.status == "queued"
    assert refreshed.started_at is None
    assert db.session.get(ProcessingJob, dead_id) is None


@sqlite_only
def test_purge_orphaned_jobs_removes_every_status(track):
    uid = _make_user(); track.user_ids.append(uid)
    statuses = ("queued", "processing", "completed", "failed")
    rids = [_make_recording(uid) for _ in statuses]
    track.recording_ids.extend(rids)
    dead = [ProcessingJob(user_id=uid, recording_id=987654330 + i, job_type="transcribe", status=status)
            for i, status in enumerate(statuses)]
    live = [ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe", status=status)
            for rid, status in zip(rids, statuses)]
    db.session.add_all(dead + live); db.session.commit()
    dead_ids, live_ids = [j.id for j in dead], [j.id for j in live]
    track.job_ids.extend(dead_ids + live_ids)

    assert job_queue.purge_orphaned_jobs() >= len(dead_ids)

    db.session.expire_all()
    assert all(db.session.get(ProcessingJob, jid) is None for jid in dead_ids)
    assert all(db.session.get(ProcessingJob, jid) is not None for jid in live_ids)


@sqlite_only
def test_cleanup_old_jobs_removes_orphans_of_any_age(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    orphan = ProcessingJob(user_id=uid, recording_id=987654324, job_type="transcribe",
                           status="failed", completed_at=datetime.utcnow())
    kept = ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe",
                         status="failed", completed_at=datetime.utcnow())
    db.session.add_all([orphan, kept]); db.session.commit()
    orphan_id, kept_id = orphan.id, kept.id
    track.job_ids.extend([orphan_id, kept_id])

    job_queue.cleanup_old_jobs(max_age_hours=24)

    db.session.expire_all()
    assert db.session.get(ProcessingJob, orphan_id) is None
    assert db.session.get(ProcessingJob, kept_id) is not None


def test_cleanup_old_jobs(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    old = ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe",
                        status="completed",
                        completed_at=datetime.utcnow() - timedelta(hours=48))
    db.session.add(old); db.session.commit()
    old_id = old.id
    track.job_ids.append(old_id)

    job_queue.cleanup_old_jobs(max_age_hours=24)

    db.session.expire_all()
    assert db.session.get(ProcessingJob, old_id) is None
    track.job_ids.remove(old_id)


def test_cleanup_old_jobs_keeps_recent(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    recent = ProcessingJob(user_id=uid, recording_id=rid, job_type="transcribe",
                           status="completed",
                           completed_at=datetime.utcnow() - timedelta(hours=1))
    db.session.add(recent); db.session.commit()
    recent_id = recent.id
    track.job_ids.append(recent_id)

    job_queue.cleanup_old_jobs(max_age_hours=24)

    # The cleanup deletes in bulk without updating the session, so the row is
    # read from the table again.
    db.session.expire_all()
    assert ProcessingJob.query.filter_by(id=recent_id).count() == 1


def test_a_failed_summary_job_keeps_the_transcript(track):
    """A permanently failed summary job shows the error as the summary and
    keeps the transcript; it used to overwrite the transcript (#412 audit P16)."""
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    rec = db.session.get(Recording, rid)
    rec.transcription = "Speaker 1: the real transcript we must keep."
    db.session.commit()
    jid = job_queue.enqueue(uid, rid, "reprocess_summary", params={"user_id": uid})
    track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")

    with patch("src.tasks.processing.generate_summary_only_task", side_effect=RuntimeError("model gone")), \
         patch.object(job_queue, "_is_permanent_error", return_value=True), \
         patch.object(job_queue, "_emit_failure_webhook"), patch.object(job_queue, "_emit_failure_email"):
        job_queue._process_job(job)

    db.session.expire_all()
    rec = db.session.get(Recording, rid)
    assert rec.status == "FAILED"
    assert rec.transcription == "Speaker 1: the real transcript we must keep."
    assert rec.summary and "model gone" in rec.summary


# --------------------------------------------------------------------------
# A summary step that fails inside its job (#583)
# --------------------------------------------------------------------------

_KEPT_TRANSCRIPT = "Speaker 1: the real transcript we must keep, long enough."


def _summary_job_with_real_task(track, job_type):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    rec = db.session.get(Recording, rid)
    rec.transcription = _KEPT_TRANSCRIPT
    db.session.commit()
    jid = job_queue.enqueue(uid, rid, job_type, params={"user_id": uid})
    track.job_ids.append(jid)
    return rid, jid, _claim(rid, SUMMARY_JOBS, "summary")


@contextmanager
def _real_summary_step(llm):
    import src.tasks.processing as proc
    with patch.object(proc.llm_config, "is_configured", return_value=True), \
         patch.object(proc, "call_llm_completion", llm), \
         patch.object(proc, "apply_team_tag_auto_shares"), \
         patch.object(proc, "export_recording"), \
         patch.object(proc, "queue_inquire_chunks"), \
         patch.object(proc, "extract_events_from_transcript"), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch.object(job_queue, "_emit_failure_email"):
        yield emit


@pytest.mark.parametrize("job_type", ["summarize", "reprocess_summary"])
def test_summary_job_llm_403_marks_job_failed(track, job_type):
    rid, jid, job = _summary_job_with_real_task(track, job_type)
    llm = MagicMock(side_effect=RuntimeError("Error code: 403 - Forbidden"))
    with _real_summary_step(llm) as emit:
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "failed"
    assert "Error code: 403" in refreshed.error_message
    assert refreshed.retry_count == 1          # permanent: not retried
    rec = db.session.get(Recording, rid)
    assert rec.status == "FAILED"
    assert rec.summary == "[Summary generation failed: Error code: 403 - Forbidden]"
    assert rec.error_message == "[Summary generation failed: Error code: 403 - Forbidden]"
    assert rec.transcription == _KEPT_TRANSCRIPT
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert types.count("recording.summary.failed") == 1


def test_failed_summary_job_can_be_retried(track):
    rid, jid, job = _summary_job_with_real_task(track, "reprocess_summary")
    llm = MagicMock(side_effect=RuntimeError("Error code: 403 - Forbidden"))
    with _real_summary_step(llm):
        job_queue._process_job(job)
    owner_id = db.session.get(ProcessingJob, jid).user_id
    with patch.dict(app.config, {"WTF_CSRF_ENABLED": False}), app.test_client() as client:
        with client.session_transaction() as sess:
            sess["_user_id"] = str(owner_id)
            sess["_fresh"] = True
        from flask import g
        g.pop("_login_user", None)
        resp = client.post(f"/api/recordings/jobs/{jid}/retry")
    assert resp.status_code == 200, resp.get_json()
    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid).status == "queued"


def test_transient_summary_error_requeues_job(track):
    rid, jid, job = _summary_job_with_real_task(track, "reprocess_summary")
    llm = MagicMock(side_effect=RuntimeError("temporary network blip"))
    with _real_summary_step(llm) as emit:
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued"
    assert refreshed.retry_count == 1
    rec = db.session.get(Recording, rid)
    assert rec.summary.startswith("[Summary generation failed:")
    assert rec.status == "SUMMARIZING"          # still pending, not FAILED
    assert rec.transcription == _KEPT_TRANSCRIPT
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert "recording.summary.failed" not in types   # not final yet


def test_reprocess_summary_success_stays_completed(track):
    rid, jid, job = _summary_job_with_real_task(track, "reprocess_summary")
    completion = MagicMock(choices=[MagicMock(message=MagicMock(
        content="Minutes of the meeting are here.", reasoning=None))])
    with _real_summary_step(MagicMock(return_value=completion)):
        job_queue._process_job(job)

    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid).status == "completed"
    rec = db.session.get(Recording, rid)
    assert rec.status == "COMPLETED"
    assert rec.summary == "Minutes of the meeting are here."


def test_permanent_job_failure_sets_recording_error_message(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "summarize"); track.job_ids.append(jid)
    job = _claim(rid, SUMMARY_JOBS, "summary")
    boom = MagicMock(side_effect=RuntimeError("Error code: 401 - invalid api key"))
    with patch("src.tasks.processing.generate_summary_only_task", boom), \
         patch.object(job_queue, "_emit_failure_webhook"):
        job_queue._process_job(job)
    db.session.expire_all()
    assert db.session.get(Recording, rid).error_message == "Error code: 401 - invalid api key"


# --------------------------------------------------------------------------
# Queue membership accessor
# --------------------------------------------------------------------------

def test_jobs_for_queue_lists_the_job_types_of_a_queue():
    assert jobs_for_queue('index') == ['index_chunks']
    assert jobs_for_queue('transcription') == TRANSCRIPTION_JOBS


def test_jobs_for_queue_refuses_an_unknown_queue():
    with pytest.raises(KeyError):
        jobs_for_queue('nope')


def test_jobs_for_queue_returns_a_copy():
    first = jobs_for_queue('index')
    first.append('injected')
    assert jobs_for_queue('index') == ['index_chunks']


def test_the_queue_method_delegates():
    assert job_queue.jobs_for_queue('index') == ['index_chunks']


# --------------------------------------------------------------------------
# Job dispatch table
# --------------------------------------------------------------------------

def test_job_runners_covers_every_queued_job_type():
    queued = {jt for jts in QUEUES.values() for jt in jts}
    assert set(JOB_RUNNERS.keys()) == queued
    assert not (set(JOB_RUNNERS.keys()) - queued)
    assert not (queued - set(JOB_RUNNERS.keys()))


def test_job_runners_names_are_callable_methods():
    for name in JOB_RUNNERS.values():
        assert hasattr(FairJobQueue, name)
        assert callable(getattr(FairJobQueue, name))


@pytest.mark.parametrize("job_type", list(JOB_RUNNERS.keys()))
def test_process_job_dispatches_each_registered_type(track, job_type):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, job_type)
    track.job_ids.append(jid)

    job = db.session.get(ProcessingJob, jid)
    runner_name = JOB_RUNNERS[job_type]

    with patch.object(job_queue, runner_name) as runner:
        job_queue._process_job(job)

    runner.assert_called_once()
    assert runner.call_args.kwargs.get("job_type") == job_type
    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "completed"


# --------------------------------------------------------------------------
# A failed merge job (#592)
# --------------------------------------------------------------------------

_MERGE_MSG = "Merge job is missing its source recordings."


def _merge_job(track, retry_count=0):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "merge", params={"source_ids": []})
    track.job_ids.append(jid)
    if retry_count:
        db.session.get(ProcessingJob, jid).retry_count = retry_count
        db.session.commit()
    return rid, jid, _claim(rid, TRANSCRIPTION_JOBS, "transcription")


def test_merge_mergeerror_commits_user_safe_text(track):
    from src.services.recording_merge import MergeError
    rid, jid, job = _merge_job(track)
    with patch("src.services.recording_merge.run_merge_job", side_effect=MergeError(_MERGE_MSG)), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch("src.services.email.send_transcription_failed_email") as fail_mail:
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued"
    assert refreshed.retry_count == 1
    assert refreshed.error_message == _MERGE_MSG
    rec = db.session.get(Recording, rid)
    assert rec.status == "FAILED"
    assert rec.error_message == _MERGE_MSG
    assert _MERGE_MSG in rec.transcription
    assert "is not defined" not in (rec.transcription or "")
    emit.assert_not_called()
    fail_mail.assert_not_called()


def test_merge_terminal_failure_emits_webhook_and_email(track):
    from src.services.recording_merge import MergeError
    rid, jid, job = _merge_job(track, retry_count=MAX_RETRIES - 1)
    with patch("src.services.recording_merge.run_merge_job", side_effect=MergeError(_MERGE_MSG)), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch("src.services.email.send_transcription_failed_email", return_value=True) as fail_mail:
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "failed"
    assert refreshed.retry_count == MAX_RETRIES
    assert [c.kwargs["event_type"] for c in emit.call_args_list] == ["recording.transcription.failed"]
    assert emit.call_args.kwargs["data"]["error"] == _MERGE_MSG
    fail_mail.assert_called_once()
    rec = db.session.get(Recording, rid)
    assert rec.status == "FAILED"
    assert rec.error_message == _MERGE_MSG
    stored = json.loads(rec.transcription[len("ERROR_JSON:"):])
    assert stored["m"] == _MERGE_MSG


def test_merge_job_success_completes_without_failure_notice(track):
    rid, jid, job = _merge_job(track)
    with patch("src.services.recording_merge.run_merge_job", return_value=None), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch("src.services.email.send_transcription_failed_email") as fail_mail:
        job_queue._process_job(job)

    db.session.expire_all()
    assert db.session.get(ProcessingJob, jid).status == "completed"
    emit.assert_not_called()
    fail_mail.assert_not_called()


# --------------------------------------------------------------------------
# A 5xx whose body contains a permanent-looking word (#594)
# --------------------------------------------------------------------------

_500_UNAUTHORIZED = "ASR request failed with status 500: the speaker said unauthorized access was discussed"


@pytest.mark.parametrize("msg", [
    _500_UNAUTHORIZED,
    "Error code: 503 - billing service unreachable, permission denied upstream",
    "ASR request failed with status 502: bad request from proxy",
])
def test_http_5xx_with_permanent_words_is_transient(msg):
    assert job_queue._is_permanent_error(msg) is False


@pytest.mark.parametrize("msg", [
    "ASR request failed with status 401: unauthorized",
    "unauthorized",
    "Error code: 403 - Forbidden",
    "Tencent ASR task had no clear outcome",
])
def test_status_401_unauthorized_stays_permanent(msg):
    assert job_queue._is_permanent_error(msg) is True


@pytest.mark.parametrize("error", [
    _500_UNAUTHORIZED,
    "Error code: 500 - internal server error",
])
def test_http_500_unauthorized_requeues_transcription(track, error):
    from src.services.transcription.exceptions import ProviderError
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    with patch("src.tasks.processing.transcribe_audio_task", side_effect=ProviderError(error)), \
         patch("src.services.storage.get_storage_service", return_value=_fake_materialized("/tmp/jq_test.mp3")), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch.object(job_queue, "_emit_failure_webhook") as fail_hook, \
         patch.object(job_queue, "_emit_failure_email") as fail_mail:
        job_queue._process_job(job)

    db.session.expire_all()
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "queued"
    assert refreshed.retry_count == 1
    assert db.session.get(Recording, rid).audio_path == "/tmp/jq_test.mp3"
    fail_hook.assert_not_called()
    fail_mail.assert_not_called()


# --------------------------------------------------------------------------
# Completion notices for a recording that ended FAILED (#595)
# --------------------------------------------------------------------------

def _transcribe_job_ending(track, final_status):
    """A transcribe job whose runner returns with the recording at final_status."""
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    def runner(*args, **kwargs):
        rec = db.session.get(Recording, rid)
        rec.transcription = "A transcript that was kept."
        rec.status = final_status
        if final_status == "FAILED":
            rec.summary = "[Summary generation failed: Error code: 403 - Forbidden]"
        db.session.commit()

    with patch("src.tasks.processing.transcribe_audio_task", side_effect=runner), \
         patch("src.services.storage.get_storage_service", return_value=_fake_materialized("/tmp/jq_test.mp3")), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch("src.services.email.send_transcription_complete_email", return_value=True) as ready_mail:
        job_queue._process_job(job)
    db.session.expire_all()
    return rid, jid, emit, ready_mail


def test_a_failed_recording_gets_no_transcription_ready_notices(track):
    rid, jid, emit, ready_mail = _transcribe_job_ending(track, "FAILED")
    assert db.session.get(ProcessingJob, jid).status == "completed"
    assert db.session.get(Recording, rid).status == "FAILED"
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert "recording.transcription.completed" not in types
    ready_mail.assert_not_called()


def test_a_completed_transcription_still_sends_the_ready_notices(track):
    rid, jid, emit, ready_mail = _transcribe_job_ending(track, "COMPLETED")
    assert db.session.get(ProcessingJob, jid).status == "completed"
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert types == ["recording.transcription.completed"]
    ready_mail.assert_called_once()


# --------------------------------------------------------------------------
# A transcription that returned no text sends the failure notices (#406, #595)
# --------------------------------------------------------------------------

def _empty_transcript_job(track, job_type="transcribe", notify=True,
                          message=None, returns_message=False, transcript=None):
    """A job whose runner ends as the empty-transcript branch does (#406).

    With a message and returns_message, the runner ends as the over-budget
    branch does instead: the recording is FAILED with the translated budget
    message, which the task returns.
    """
    from src.services import email as email_service
    from src.tasks.processing import EMPTY_TRANSCRIPT_MESSAGE
    message = message or EMPTY_TRANSCRIPT_MESSAGE
    uid = _make_user(); track.user_ids.append(uid)
    user = db.session.get(User, uid)
    user.notify_email_on_completion = notify
    db.session.commit()
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, job_type); track.job_ids.append(jid)
    job = _claim(rid, [job_type], "transcription")

    def runner(*args, **kwargs):
        rec = db.session.get(Recording, rid)
        rec.transcription = transcript
        rec.status = "FAILED"
        rec.error_message = message
        db.session.commit()
        return message if returns_message else None

    with patch("src.tasks.processing.transcribe_audio_task", side_effect=runner), \
         patch("src.services.storage.get_storage_service", return_value=_fake_materialized("/tmp/jq_test.mp3")), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch.object(email_service, "is_smtp_configured", return_value=True), \
         patch.object(email_service, "_send_email", return_value=True) as send:
        job_queue._process_job(job)
    db.session.expire_all()
    return rid, jid, emit, send


@pytest.mark.parametrize("job_type", ["transcribe", "reprocess_transcription"])
def test_an_empty_transcript_sends_one_failed_webhook_and_one_failure_email(track, job_type):
    from src.tasks.processing import EMPTY_TRANSCRIPT_MESSAGE
    rid, jid, emit, send = _empty_transcript_job(track, job_type)
    rec = db.session.get(Recording, rid)
    assert (rec.status, rec.error_message, rec.transcription) == ("FAILED", EMPTY_TRANSCRIPT_MESSAGE, None)
    assert db.session.get(ProcessingJob, jid).status == "completed"
    assert [c.kwargs["event_type"] for c in emit.call_args_list] == ["recording.transcription.failed"]
    assert emit.call_args.kwargs["data"] == {"recording_id": rid, "title": "JQ Test Recording",
                                             "error": EMPTY_TRANSCRIPT_MESSAGE}
    assert send.call_count == 1
    _, subject, html, text = send.call_args[0]
    assert subject.startswith("Transcription failed")
    assert EMPTY_TRANSCRIPT_MESSAGE in text


def test_an_empty_transcript_mails_nobody_who_did_not_opt_in(track):
    rid, jid, emit, send = _empty_transcript_job(track, notify=False)
    assert [c.kwargs["event_type"] for c in emit.call_args_list] == ["recording.transcription.failed"]
    send.assert_not_called()


OVER_BUDGET = "Monthly transcription budget exceeded (120 of 100 minutes used)."


@pytest.mark.parametrize("job_type", ["transcribe", "reprocess_transcription"])
def test_an_exhausted_budget_sends_one_failed_webhook_and_one_failure_email(track, job_type):
    rid, jid, emit, send = _empty_transcript_job(track, job_type, message=OVER_BUDGET,
                                                 returns_message=True, transcript="Old words.")
    rec = db.session.get(Recording, rid)
    assert (rec.status, rec.error_message) == ("FAILED", OVER_BUDGET)
    assert db.session.get(ProcessingJob, jid).status == "completed"
    assert [c.kwargs["event_type"] for c in emit.call_args_list] == ["recording.transcription.failed"]
    assert emit.call_args.kwargs["data"] == {"recording_id": rid, "title": "JQ Test Recording",
                                             "error": OVER_BUDGET}
    assert send.call_count == 1
    _, subject, html, text = send.call_args[0]
    assert subject.startswith("Transcription failed")
    assert OVER_BUDGET in text


def test_an_exhausted_budget_mails_nobody_who_did_not_opt_in(track):
    rid, jid, emit, send = _empty_transcript_job(track, notify=False, message=OVER_BUDGET,
                                                 returns_message=True)
    assert [c.kwargs["event_type"] for c in emit.call_args_list] == ["recording.transcription.failed"]
    send.assert_not_called()


def test_a_failed_recording_with_an_unreturned_message_gets_no_failure_notices(track):
    """Only the message the task returned, or the empty-transcript one, counts as terminal."""
    rid, jid, emit, send = _empty_transcript_job(track, message=OVER_BUDGET, returns_message=False,
                                                 transcript="Kept words.")
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert "recording.transcription.failed" not in types
    assert "recording.transcription.completed" not in types
    send.assert_not_called()


def test_a_failed_summary_still_sends_no_transcription_failure(track):
    """#595 unchanged: the transcript is kept and only recording.summary.failed applies."""
    with patch("src.services.email.send_transcription_failed_email") as fail_mail:
        rid, jid, emit, ready_mail = _transcribe_job_ending(track, "FAILED")
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert "recording.transcription.failed" not in types
    assert "recording.transcription.completed" not in types
    fail_mail.assert_not_called()
    ready_mail.assert_not_called()


# --------------------------------------------------------------------------
# A stale job whose recording id was reused by a new upload (#597)
# --------------------------------------------------------------------------

def test_a_job_whose_recording_id_was_reused_leaves_the_new_row_alone(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe"); track.job_ids.append(jid)
    job = _claim(rid, ["transcribe"], "transcription")

    def delete_and_reuse(*args, **kwargs):
        # The owner deletes the recording, and the next upload gets its id.
        with db.engine.begin() as conn:
            conn.execute(db.text("DELETE FROM processing_job WHERE recording_id = :r"), {"r": rid})
            conn.execute(db.text("DELETE FROM recording WHERE id = :r"), {"r": rid})
            conn.execute(Recording.__table__.insert().values(
                id=rid, user_id=uid, title="New upload", status="QUEUED",
                transcription="new upload", created_at=datetime.utcnow() + timedelta(seconds=5)))
        raise RuntimeError("Error code: 401 - invalid api key")

    with patch("src.tasks.processing.transcribe_audio_task", side_effect=delete_and_reuse), \
         patch("src.services.storage.get_storage_service", return_value=_fake_materialized("/tmp/jq_test.mp3")), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch.object(job_queue, "_emit_failure_webhook") as fail_hook, \
         patch.object(job_queue, "_emit_failure_email") as fail_mail:
        job_queue._process_job(job)

    db.session.expire_all()
    rec = db.session.get(Recording, rid)
    assert rec.title == "New upload"
    assert rec.status == "QUEUED"
    assert rec.transcription == "new upload"
    assert rec.error_message is None
    fail_hook.assert_not_called()
    fail_mail.assert_not_called()


# --------------------------------------------------------------------------
# A failed completion commit after the transcript was stored (#721)
# --------------------------------------------------------------------------

@contextmanager
def _completion_commit_fails_once():
    """The first commit that marks a ProcessingJob completed raises; every other commit passes."""
    real_commit = db.session.commit
    state = {"failed": False}

    def commit():
        if not state["failed"]:
            pending = list(db.session.dirty) + list(db.session.new)
            if any(isinstance(o, ProcessingJob) and o.status == "completed" for o in pending):
                state["failed"] = True
                raise RuntimeError("database is locked")
        return real_commit()

    with patch.object(db.session, "commit", commit):
        yield state


@contextmanager
def _audio_job_patches(fake_task):
    with patch("src.tasks.processing.transcribe_audio_task", side_effect=fake_task), \
         patch("src.services.storage.get_storage_service", return_value=_fake_materialized("/tmp/jq_test.mp3")), \
         patch("os.path.exists", return_value=True), \
         patch.object(job_queue, "_emit_started_webhook"), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
         patch("src.services.email.send_transcription_complete_email", return_value=True) as ready_mail:
        yield emit, ready_mail


def _retry_delay_passed(jid):
    """Move a re-queued job's retry time to now, as if its delay had passed (#756)."""
    db.session.get(ProcessingJob, jid).retry_after_at = datetime.utcnow()
    db.session.commit()


def _new_upload_job(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="QUEUED"); track.recording_ids.append(rid)
    jid = job_queue.enqueue(uid, rid, "transcribe", params={"language": "en"}, is_new_upload=True)
    track.job_ids.append(jid)
    return uid, rid, jid


def test_completion_commit_failure_does_not_rerun_asr(track):
    uid, rid, jid = _new_upload_job(track)
    calls = []

    def fake_task(app_context, recording_id, *args, **kwargs):
        calls.append(recording_id)
        rec = db.session.get(Recording, recording_id)
        rec.transcription = "Speaker 1: the stored transcript"
        rec.status = "COMPLETED"
        db.session.commit()
        return None

    with _audio_job_patches(fake_task) as (emit, ready_mail), _completion_commit_fails_once() as state:
        job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")
        assert job.id == jid
        job_queue._process_job(job)
        assert state["failed"], "the completion commit was not reached"
        db.session.expire_all()
        refreshed = db.session.get(ProcessingJob, jid)
        assert refreshed.status == "queued"
        assert refreshed.retry_count == 1
        assert len(calls) == 1
        ready_mail.assert_not_called()

        _retry_delay_passed(jid)
        job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")
        assert job.id == jid
        job_queue._process_job(job)

    db.session.expire_all()
    assert len(calls) == 1, f"ASR ran {len(calls)} times for one upload"
    refreshed = db.session.get(ProcessingJob, jid)
    assert refreshed.status == "completed"
    assert refreshed.error_message is None
    rec = db.session.get(Recording, rid)
    assert rec.status == "COMPLETED"
    assert rec.transcription == "Speaker 1: the stored transcript"
    # The notices of the finished transcription are sent once, by the retry.
    types = [c.kwargs["event_type"] for c in emit.call_args_list]
    assert types == ["recording.transcription.completed"]
    ready_mail.assert_called_once()


def test_completion_commit_failure_keeps_the_summary_handoff(track):
    from src.tasks.processing import queue_auto_summary
    uid, rid, jid = _new_upload_job(track)
    calls = []

    def fake_task(app_context, recording_id, *args, **kwargs):
        calls.append(recording_id)
        rec = db.session.get(Recording, recording_id)
        rec.transcription = "Speaker 1: the stored transcript"
        db.session.commit()
        return queue_auto_summary(recording_id)

    with _audio_job_patches(fake_task), _completion_commit_fails_once() as state:
        job_queue._process_job(_claim(rid, TRANSCRIPTION_JOBS, "transcription"))
        assert state["failed"]
        db.session.expire_all()
        assert db.session.get(ProcessingJob, jid).status == "queued"
        _retry_delay_passed(jid)
        job_queue._process_job(_claim(rid, TRANSCRIPTION_JOBS, "transcription"))

    db.session.expire_all()
    assert len(calls) == 1
    assert db.session.get(ProcessingJob, jid).status == "completed"
    assert db.session.get(Recording, rid).status == "SUMMARIZING"
    summaries = ProcessingJob.query.filter_by(recording_id=rid, job_type="summarize").all()
    assert [(j.status, json.loads(j.params or "{}").get("after_transcription")) for j in summaries] == [("queued", True)]


def test_a_new_upload_with_an_error_transcript_runs_asr_again(track):
    uid, rid, jid = _new_upload_job(track)
    rec = db.session.get(Recording, rid)
    rec.transcription = "Transcription failed: connection reset"
    db.session.commit()
    calls = []

    def fake_task(app_context, recording_id, *args, **kwargs):
        calls.append(recording_id)

    with _audio_job_patches(fake_task):
        job_queue._process_job(_claim(rid, TRANSCRIPTION_JOBS, "transcription"))
    assert len(calls) == 1


def test_explicit_reprocess_still_reruns_asr(track):
    uid = _make_user(); track.user_ids.append(uid)
    rid = _make_recording(uid, status="COMPLETED"); track.recording_ids.append(rid)
    rec = db.session.get(Recording, rid)
    rec.transcription = "Speaker 1: transcript of the earlier run"
    db.session.commit()
    jid = job_queue.enqueue(uid, rid, "reprocess_transcription", params={"user_id": uid})
    track.job_ids.append(jid)
    calls = []

    def fake_task(app_context, recording_id, *args, **kwargs):
        calls.append(recording_id)

    with _audio_job_patches(fake_task):
        job = _claim(rid, TRANSCRIPTION_JOBS, "transcription")
        assert job.id == jid
        job_queue._process_job(job)

    db.session.expire_all()
    assert len(calls) == 1
    assert db.session.get(ProcessingJob, jid).status == "completed"
