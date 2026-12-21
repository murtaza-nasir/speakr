"""Job queue behaviour that no test read (src/services/job_queue.py).

A mutation run found it: what a job row stores when it ends, the state a
second construction of the queue must keep, the worker loop, a cancel that
arrives before the work starts, the hand-over to the summary job, the counts
of every queue, what enqueue() and a claim do to the recording's status for
each kind of job, which failed jobs send an email, and the retention of failed
jobs.

Jobs are written as rows in the state under test and run with
``_process_job`` in the test's thread: no worker thread runs and no test
sleeps.

SHARED-DB: every test removes its users, recordings and jobs; counts are read
as differences or for the recordings of the test.
"""

import json
import os
import uuid
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from src.app import app, db
from src.models import ProcessingJob, Recording, User
from src.services import job_queue as jq
from src.services.job_queue import FairJobQueue, job_queue


# PostgreSQL enforces the foreign keys, so a recording cannot outlive its owner there.
sqlite_only = pytest.mark.skipif(os.environ.get("PYTEST_DATABASE_URI", "").startswith("postgresql"),
                                 reason="PostgreSQL enforces the foreign key")


@pytest.fixture
def made():
    """Makes users, recordings and jobs, and removes them afterwards."""
    users, recordings = [], []

    class Make:
        @staticmethod
        def user():
            s = uuid.uuid4().hex[:8]
            u = User(username=f"gq_{s}", email=f"gq_{s}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            users.append(u.id)
            return u.id

        @staticmethod
        def recording(user_id=None, **fields):
            fields.setdefault("status", "COMPLETED")
            fields.setdefault("title", "Gap recording")
            rec = Recording(user_id=user_id or Make.user(), audio_path="/tmp/gq.mp3", **fields)
            db.session.add(rec)
            db.session.commit()
            recordings.append(rec.id)
            return rec

        @staticmethod
        def job(recording, job_type, status="processing", params=None, **fields):
            job = ProcessingJob(user_id=recording.user_id, recording_id=recording.id, job_type=job_type,
                                status=status, params=json.dumps(params) if params else None, **fields)
            if status == "processing":
                job.started_at = datetime.utcnow()
            db.session.add(job)
            db.session.commit()
            return job

    previous_app = job_queue._app
    job_queue.init_app(app)
    with app.app_context():
        yield Make
        db.session.rollback()
        ProcessingJob.query.filter(ProcessingJob.recording_id.in_(recordings)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recordings)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()
    job_queue._app = previous_app


def _job_row(job_id):
    db.session.expire_all()
    return db.session.get(ProcessingJob, job_id)


def _status(recording_id):
    db.session.expire_all()
    return db.session.get(Recording, recording_id).status


def _jobs_of(recording_id):
    db.session.expire_all()
    return ProcessingJob.query.filter_by(recording_id=recording_id).count()


# --- the singleton -----------------------------------------------------------------

def test_constructing_the_queue_again_keeps_its_state(made):
    locks = (job_queue._claim_lock, job_queue._enqueue_lock)
    owner, running = job_queue._is_owner, job_queue._running
    job_queue._is_owner = job_queue._running = True
    try:
        again = FairJobQueue()
        assert again is job_queue
        assert again._app is app
        assert (again._is_owner, again._running) == (True, True)
        assert (again._claim_lock, again._enqueue_lock) == locks
    finally:
        job_queue._is_owner, job_queue._running = owner, running


# --- what a job row stores when it ends -----------------------------------------------


def test_a_job_that_failed_for_good_stores_its_end(made):
    rec = made.recording()
    job = made.job(rec, "reprocess_summary", restore_state=json.dumps({"summary": "old"}))
    with patch("src.tasks.processing.generate_summary_only_task",
               side_effect=RuntimeError("Error code: 401 - invalid api key")), \
            patch.object(job_queue, "_emit_failure_notices"):
        job_queue._process_job(job)
    row = _job_row(job.id)
    assert (row.status, row.retry_count) == ("failed", 1)
    assert abs((row.completed_at - datetime.utcnow()).total_seconds()) < 60
    assert row.restore_state is None
    assert row.retry_after_at is None


# --- a cancel before the work starts ---------------------------------------------------

def test_a_job_canceled_before_it_started_does_no_work(made):
    rec = made.recording(status="SUMMARIZING")
    job = made.job(rec, "reprocess_summary", cancel_requested_at=datetime.utcnow())
    task = MagicMock()
    with patch("src.tasks.processing.generate_summary_only_task", task), \
            patch.object(job_queue, "_emit_failure_notices") as failure, \
            patch.object(job_queue, "_emit_completion_notices") as completion:
        job_queue._process_job(job)
    assert task.call_count == 0
    assert _jobs_of(rec.id) == 0
    assert failure.call_count == 0 and completion.call_count == 0


# --- the worker loop ----------------------------------------------------------------------

class _Stop(BaseException):
    """Ends the loop from inside, as a signal to the process would."""


def _loop(claims, process=None):
    """Run _worker_loop over the given claim results; returns (processed, sleeps, what ended it)."""
    queue = FairJobQueue()
    processed, sleeps = [], []
    claims = iter(claims)

    def claim(job_types, queue_name):
        assert (job_types, queue_name) == (jq.SUMMARY_JOBS, "summary")
        try:
            return next(claims)
        except StopIteration:
            queue._running = False
            return None

    def run(job):
        processed.append(job)
        if process is not None:
            process(job)

    running = queue._running
    queue._running = True
    ended = None
    try:
        with patch.object(queue, "_claim_next_job", side_effect=claim), \
                patch.object(queue, "_process_job", side_effect=run), \
                patch.object(jq._wakeable_sleep, "sleep", side_effect=sleeps.append):
            try:
                queue._worker_loop(jq.SUMMARY_JOBS, "summary")
            except BaseException as e:  # noqa: BLE001 - the test reads what left the loop
                ended = e
    finally:
        queue._running = running
    return processed, sleeps, ended


def test_the_worker_runs_each_claimed_job_and_waits_only_when_the_queue_is_empty():
    processed, sleeps, ended = _loop(["first", "second", None, "third"])
    assert processed == ["first", "second", "third"]
    # One wait for the empty claim, one for the claim that ended the loop
    assert sleeps == [jq.POLL_INTERVAL, jq.POLL_INTERVAL]
    assert ended is None


def test_a_job_that_raises_does_not_end_the_worker():
    from src.services.job_control import JobCanceled

    def process(job):
        if job == "broken":
            raise RuntimeError("the job broke the worker")
        if job == "canceled":
            raise JobCanceled(7)

    processed, sleeps, ended = _loop(["broken", "canceled", "next"], process)
    assert processed == ["broken", "canceled", "next"]
    assert ended is None
    # The worker waits after each error before it claims again
    assert sleeps == [jq.POLL_INTERVAL] * 3


def test_a_stop_of_the_process_leaves_the_worker_loop():
    def process(job):
        raise _Stop()

    processed, sleeps, ended = _loop(["only", "never"], process)
    assert processed == ["only"]
    assert isinstance(ended, _Stop)


# --- the hand-over to the summary job --------------------------------------------------------

def test_a_transcription_that_handed_over_to_the_summary_sends_no_notices_yet(made):
    """A retry that finds the transcript stored and the summary queued (#721)."""
    rec = made.recording(status="SUMMARIZING", transcription="Speaker 1: the stored transcript")
    made.job(rec, "summarize", status="queued", params=dict(jq.AUTO_SUMMARY_PARAMS))
    job = made.job(rec, "transcribe", is_new_upload=True)
    task = MagicMock()
    with patch("src.tasks.processing.transcribe_audio_task", task), \
            patch("src.services.webhook_dispatch.emit_webhook_event") as emit, \
            patch("src.services.email.send_transcription_complete_email") as ready_mail, \
            patch("src.tasks.processing.finish_processing") as finish:
        job_queue._process_job(job)
    assert task.call_count == 0
    assert _job_row(job.id).status == "completed"
    assert _status(rec.id) == "SUMMARIZING"
    assert emit.call_count == 0 and ready_mail.call_count == 0 and finish.call_count == 0


@pytest.mark.parametrize("summary_job", [("summarize", "queued"), ("summarize", "processing"),
                                         ("reprocess_summary", "queued"), ("reprocess_summary", "processing")])
def test_a_recording_with_a_summary_job_is_left_to_that_job(made, summary_job):
    rec = made.recording(status="SUMMARIZING")
    made.job(rec, summary_job[0], status=summary_job[1])
    with patch("src.tasks.processing.finish_processing") as finish:
        FairJobQueue._settle_handed_off(rec.id)
    assert finish.call_count == 0
    assert _status(rec.id) == "SUMMARIZING"


@pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "PROCESSING"])
def test_a_recording_that_is_not_waiting_for_a_summary_is_left_alone(made, status):
    rec = made.recording(status=status)
    made.job(rec, "summarize", status="completed")
    with patch("src.tasks.processing.finish_processing") as finish:
        FairJobQueue._settle_handed_off(rec.id)
        FairJobQueue._settle_handed_off(987654321)
    assert finish.call_count == 0
    assert _status(rec.id) == status


def test_a_recording_whose_summary_job_is_gone_is_finished_without_events(made):
    rec = made.recording(status="SUMMARIZING")
    made.job(rec, "summarize", status="failed")
    made.job(rec, "translate_transcription", status="queued")
    with patch("src.tasks.processing.finish_processing") as finish:
        FairJobQueue._settle_handed_off(rec.id)
    finish.assert_called_once_with(rec.id, extract_events=False)


# --- the counts of every queue -----------------------------------------------------------------

def test_the_status_counts_waiting_and_running_jobs_of_every_queue(made):
    before = job_queue.get_queue_status()
    shape = {"queued", "processing", "workers"}
    assert set(before) == {"transcription_queue", "summary_queue", "convert_queue", "index_queue", "is_running"}
    assert all(set(before[name]) == shape for name in before if name != "is_running")
    assert before["convert_queue"]["workers"] == jq.CONVERT_WORKERS
    assert before["index_queue"]["workers"] == jq.INDEX_WORKERS

    plan = {"transcription_queue": ("merge", 1, 2), "summary_queue": ("translate_transcription", 2, 1),
            "convert_queue": ("trim", 3, 1), "index_queue": ("index_chunks", 1, 3)}
    for job_type, queued, processing in plan.values():
        for n in range(queued + processing):
            made.job(made.recording(), job_type, status="queued" if n < queued else "processing")
        # Ended jobs are in no count; three of them, so that a count of the wrong status differs
        for ended in ("completed", "completed", "failed"):
            made.job(made.recording(), job_type, status=ended)

    after = job_queue.get_queue_status()
    grown = {name: (after[name]["queued"] - before[name]["queued"],
                    after[name]["processing"] - before[name]["processing"]) for name in plan}
    assert grown == {name: (queued, processing) for name, (_, queued, processing) in plan.items()}
    assert after["is_running"] is job_queue._running


# --- what enqueue() does to the recording --------------------------------------------------------

@pytest.mark.parametrize("job_type,before,after", [
    ("transcribe", "PENDING", "QUEUED"), ("convert", "PENDING", "QUEUED"), ("merge", "PENDING", "QUEUED"),
    ("stitch", "STITCHING", "QUEUED"),
    ("summarize", "COMPLETED", "SUMMARIZING"), ("reprocess_summary", "COMPLETED", "SUMMARIZING"),
    # The placeholder of a sliced upload or of a meeting bot stays as it is until the job fills it
    ("ingest_upload", "STITCHING", "STITCHING"), ("meeting_bot_fetch", "STITCHING", "STITCHING"),
    # Jobs beside the processing leave the status alone
    ("translate_transcription", "COMPLETED", "COMPLETED"), ("index_chunks", "COMPLETED", "COMPLETED"),
    ("trim", "COMPLETED", "COMPLETED"),
])
def test_the_status_a_new_job_gives_its_recording(made, job_type, before, after):
    rec = made.recording(status=before)
    running = job_queue._running
    try:
        jid = job_queue.enqueue(rec.user_id, rec.id, job_type, restore_state={"summary": "old"})
    finally:
        job_queue._running = running
    row = _job_row(jid)
    assert (row.job_type, row.status, row.is_new_upload, row.params) == (job_type, "queued", False, None)
    assert json.loads(row.restore_state) == {"summary": "old"}
    assert _status(rec.id) == after


# --- what a claim does to the recording ------------------------------------------------------------

@pytest.mark.parametrize("job_type,queue,status,after", [
    ("transcribe", "transcription", "QUEUED", "PROCESSING"),
    ("convert", "convert", "QUEUED", "QUEUED"), ("meeting_bot_fetch", "convert", "QUEUED", "QUEUED"),
    ("summarize", "summary", "SUMMARIZING", "SUMMARIZING"),
    ("index_chunks", "index", "COMPLETED", "COMPLETED"),
])
def test_the_status_a_claim_gives_the_recording(made, job_type, queue, status, after):
    rec = made.recording(status=status)
    job = made.job(rec, job_type, status="queued", retry_after_at=datetime.utcnow() - timedelta(seconds=5),
                   progress_done=3, progress_total=9, progress_kind="chunks", stage="asr", stage_detail="x",
                   created_at=datetime(2001, 1, 1))
    # The job of a user without an earlier job, and the oldest in the queue: the next one claimed
    claimed = job_queue._claim_next_job(jq.jobs_for_queue(queue), queue)
    assert claimed is not None and claimed.id == job.id
    row = _job_row(job.id)
    assert row.status == "processing"
    assert abs((row.started_at - datetime.utcnow()).total_seconds()) < 60
    assert (row.retry_after_at, row.progress_done, row.progress_total, row.progress_kind, row.stage,
            row.stage_detail) == (None,) * 6
    assert _status(rec.id) == after


# --- which failed jobs send an email -------------------------------------------------------------------

@pytest.mark.parametrize("job_type,mailed", [
    ("transcribe", True), ("reprocess_transcription", True), ("convert", True), ("merge", True),
    ("ingest_upload", True), ("meeting_bot_fetch", True),
    ("summarize", False), ("reprocess_summary", False), ("stitch", False), ("translate_transcription", False),
    ("index_chunks", False), ("trim", False),
])
def test_the_job_types_whose_failure_is_mailed(made, job_type, mailed):
    rec = made.recording(status="FAILED")
    with patch("src.services.email.send_transcription_failed_email", return_value=True) as send:
        job_queue._emit_failure_email(job_type, rec.id, "the audio could not be read")
    if not mailed:
        assert send.call_count == 0
        return
    (owner, recording, error), _ = send.call_args
    assert send.call_count == 1
    assert (owner.id, recording.id, error) == (rec.user_id, rec.id, "the audio could not be read")


@sqlite_only
@pytest.mark.parametrize("notice", ["completion", "failure"])
def test_no_email_for_a_recording_without_its_owner(made, notice):
    rec = made.recording(status="COMPLETED")
    User.query.filter(User.id == rec.user_id).delete(synchronize_session=False)
    db.session.commit()
    db.session.expire_all()
    assert db.session.get(Recording, rec.id) is not None, "the recording went with its owner"
    target = "send_transcription_complete_email" if notice == "completion" else "send_transcription_failed_email"
    with patch(f"src.services.email.{target}", return_value=True) as send:
        if notice == "completion":
            job_queue._emit_completion_email("transcribe", rec.id)
        else:
            job_queue._emit_failure_email("transcribe", rec.id, "error")
    assert send.call_count == 0


# --- the retention of ended jobs ----------------------------------------------------------------------------

def _ended(made, status, hours_ago):
    return made.job(made.recording(), "transcribe", status=status,
                    completed_at=datetime.utcnow() - timedelta(hours=hours_ago)).id


def _left(job_ids):
    db.session.expire_all()
    found = {i for (i,) in db.session.query(ProcessingJob.id).filter(ProcessingJob.id.in_(job_ids))}
    return [i in found for i in job_ids]


def test_failed_jobs_are_kept_for_their_own_number_of_hours(made):
    ids = [_ended(made, "failed", 0.5), _ended(made, "failed", 1.5), _ended(made, "completed", 1.5),
           _ended(made, "completed", 3.5)]
    job_queue.cleanup_old_jobs(max_age_hours=3, failed_max_age_hours=1)
    # Removed for good: read through a new transaction
    db.session.rollback()
    assert _left(ids) == [True, False, True, False]


# --- a job that waits for its retry ----------------------------------------------------------------------------

def test_a_retry_is_claimed_when_its_time_has_come_and_not_before(made):
    rec = made.recording(status="SUMMARIZING")
    job = made.job(rec, "summarize", status="queued", retry_count=1, created_at=datetime(2001, 1, 1),
                   retry_after_at=datetime.utcnow() + timedelta(hours=1))
    claimed = job_queue._claim_next_job(jq.SUMMARY_JOBS, "summary")
    assert claimed is None or claimed.id != job.id
    if claimed is not None:
        # A job another test left behind: put back as it was
        db.session.get(ProcessingJob, claimed.id).status = "queued"
        db.session.commit()
    assert _job_row(job.id).status == "queued"

    job.retry_after_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    claimed = job_queue._claim_next_job(jq.SUMMARY_JOBS, "summary")
    assert claimed is not None and claimed.id == job.id


# --- the summary that follows a transcript ------------------------------------------------------------------------

def _failed_auto_summary(made, error):
    rec = made.recording(status="SUMMARIZING", transcription="Speaker 1: the transcript")
    job = made.job(rec, "summarize", params=dict(jq.AUTO_SUMMARY_PARAMS))
    with patch("src.tasks.processing.generate_summary_only_task", side_effect=error), \
            patch("src.tasks.processing.finish_processing") as finish, \
            patch.object(job_queue, "_emit_failure_notices") as failure, \
            patch.object(job_queue, "_emit_completion_notices") as completion:
        job_queue._process_job(job)
    db.session.expire_all()
    return db.session.get(Recording, rec.id), _job_row(job.id), finish, failure, completion


def test_a_failed_summary_after_a_transcript_leaves_the_recording_completed(made):
    rec, job, finish, failure, completion = _failed_auto_summary(
        made, RuntimeError("Error code: 401 - invalid api key"))
    assert job.status == "failed"
    # COMPLETED by the queue itself, before the steps after it (replaced here) run
    assert rec.status == "COMPLETED"
    assert rec.completed_at is not None
    assert rec.transcription == "Speaker 1: the transcript"
    assert "401" in rec.error_message
    assert "401" in rec.summary
    finish.assert_called_once_with(rec.id, keep_error=True)
    assert [c.args[:2] for c in failure.call_args_list] == [("summarize", rec.id)]
    assert [c.args[:2] for c in completion.call_args_list] == [("transcribe", rec.id)]


def test_a_failed_summary_step_keeps_the_text_and_the_message_it_stored(made):
    from src.services.error_classification import SummaryStepFailed

    def summary_step(app_context, recording_id, **kwargs):
        rec = db.session.get(Recording, recording_id)
        rec.status = "FAILED"
        rec.error_message = "The summary service refused the key"
        rec.summary = "[Summary generation failed: the summary service refused the key]"
        rec.set_summary_prompt_used("the prompt", "custom", None, rec.user_id)
        db.session.commit()
        raise SummaryStepFailed("Error code: 401 - invalid api key",
                                stored_summary="[Summary generation failed: kept text]")

    rec, job, finish, _, _ = _failed_auto_summary(made, summary_step)
    assert job.status == "failed"
    assert rec.status == "COMPLETED"
    assert rec.error_message == "The summary service refused the key"
    assert rec.summary == "[Summary generation failed: kept text]"
    assert rec.summary_prompt_user_id is None
    finish.assert_called_once_with(rec.id, keep_error=True)


@pytest.mark.parametrize("job_type", ["summarize", "reprocess_summary"])
def test_a_failed_summary_job_writes_its_error_in_place_of_the_summary_only(made, job_type):
    rec = made.recording(status="COMPLETED", summary="An earlier summary", transcription="Speaker 1: kept")
    rec.set_summary_prompt_used("the prompt", "custom", None, rec.user_id)
    db.session.commit()
    assert rec.summary_prompt_user_id == rec.user_id
    job = made.job(rec, job_type)
    with patch("src.tasks.processing.generate_summary_only_task",
               side_effect=RuntimeError("Error code: 401 - invalid api key")), \
            patch.object(job_queue, "_emit_failure_notices"):
        job_queue._process_job(job)
    db.session.expire_all()
    rec = db.session.get(Recording, rec.id)
    assert rec.status == "FAILED" and "401" in rec.summary
    assert rec.transcription == "Speaker 1: kept"
    assert "401" in rec.error_message
    # The prompt of the summary that was replaced no longer belongs to the text shown
    assert rec.summary_prompt_user_id is None


# --- what a job hands to its task ----------------------------------------------------------------------------------

@pytest.mark.parametrize("job_type", ["summarize", "reprocess_summary"])
@pytest.mark.parametrize("params,expected", [
    (None, dict(custom_prompt_override=None, custom_prompt_append=False, user_id=None, prompt_used=None)),
    (dict(custom_prompt="Shorter", custom_prompt_append=True, user_id=41, prompt_used={"source": "tag"}),
     dict(custom_prompt_override="Shorter", custom_prompt_append=True, user_id=41, prompt_used={"source": "tag"})),
])
def test_the_arguments_of_a_summary_job(made, job_type, params, expected):
    rec = made.recording(status="SUMMARIZING")
    job = made.job(rec, job_type, params=params)
    task = MagicMock()
    with patch("src.tasks.processing.generate_summary_only_task", task):
        job_queue._process_job(job)
    (_, recording_id), kwargs = task.call_args
    if job_type == "summarize":
        assert kwargs.pop("after_transcription") is False
    assert (recording_id, kwargs) == (rec.id, expected)


@pytest.mark.parametrize("params,user,language", [
    (dict(target_language="de", user_id=41), 41, "de"), (dict(target_language="fr"), None, "fr"), (None, None, None)])
def test_the_arguments_of_a_translation_job(made, params, user, language):
    rec = made.recording()
    job = made.job(rec, "translate_transcription", params=params)
    task = MagicMock()
    with patch("src.tasks.processing.translate_transcription_task", task):
        job_queue._process_job(job)
    (_, recording_id), kwargs = task.call_args
    assert recording_id == rec.id
    assert kwargs["user_id"] == (user or rec.user_id)
    assert kwargs["target_language"] == language
    assert kwargs["params"] == (params or {})
    assert _job_row(job.id).status == "completed"
    # A job beside the processing leaves the recording as it is
    assert _status(rec.id) == "COMPLETED"


# --- a deferred upload whose session belongs to another recording ------------------------------------------------------

@pytest.mark.parametrize("wrong", ["recording", "user"])
def test_an_ingest_job_never_writes_to_a_recording_its_session_does_not_name(made, wrong):
    from src.models import RecordingSession

    rec = made.recording(status="STITCHING")
    other = made.recording(user_id=rec.user_id if wrong == "recording" else None, status="STITCHING")
    sess = RecordingSession(user_id=other.user_id, kind="upload", status="finalizing",
                            finalized_recording_id=other.id if wrong == "recording" else rec.id)
    db.session.add(sess)
    db.session.commit()
    job = made.job(rec, "ingest_upload", params={"session_id": sess.id})
    try:
        with patch("src.api.recording_sessions.run_sliced_upload_ingest") as ingest, \
                patch.object(job_queue, "_emit_failure_notices") as failure:
            job_queue._process_job(job)
        assert ingest.call_count == 0
        row = _job_row(job.id)
        assert (row.status, row.retry_count) == ("failed", 0)
        assert "does not belong to recording" in row.error_message
        assert row.completed_at is not None
        # Neither recording and no session row is touched, and nobody is told
        assert (_status(rec.id), _status(other.id)) == ("STITCHING", "STITCHING")
        assert db.session.get(RecordingSession, sess.id).status == "finalizing"
        assert failure.call_count == 0
    finally:
        db.session.rollback()
        RecordingSession.query.filter_by(id=sess.id).delete(synchronize_session=False)
        db.session.commit()


# --- Inquire chunks while the transcript changes ----------------------------------------------------------------------

def _index_job(made, edits):
    """Run an index job whose transcript is edited by another connection during the first `edits` builds."""
    rec = made.recording(transcription="version 0")
    job = made.job(rec, "index_chunks")
    builds = []

    def build(recording_id):
        builds.append(recording_id)
        if len(builds) <= edits:
            with db.engine.begin() as conn:
                conn.execute(Recording.__table__.update().where(Recording.id == recording_id)
                             .values(transcription=f"version {len(builds)}"))
        return True

    with patch("src.services.embeddings.process_recording_chunks", side_effect=build):
        job_queue._process_job(job)
    return rec, job, builds


def test_the_chunks_are_built_again_when_the_transcript_changed_during_the_build(made):
    rec, job, builds = _index_job(made, edits=2)
    assert builds == [rec.id] * 3
    assert _job_row(job.id).status == "completed"


def test_a_transcript_that_keeps_changing_ends_the_job_after_ten_builds(made):
    rec, job, builds = _index_job(made, edits=1000)
    assert len(builds) == FairJobQueue.MAX_INDEX_PASSES == 10
    assert _job_row(job.id).status == "completed"


def test_a_recording_without_text_gets_no_chunks(made):
    rec = made.recording(transcription="   ")
    job = made.job(rec, "index_chunks")
    with patch("src.services.embeddings.process_recording_chunks") as build:
        job_queue._process_job(job)
    assert build.call_count == 0
    assert _job_row(job.id).status == "completed"


# --- the payloads of the queue's webhooks ------------------------------------------------------------------------------

def test_the_payloads_of_the_started_and_completed_events(made):
    rec = made.recording(status="COMPLETED", title="Board call")
    rec.transcription_language = "de"
    rec.audio_duration_seconds = 61.5
    rec.transcription_duration_seconds = 12
    rec.summarization_duration_seconds = 4
    db.session.commit()
    with patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        job_queue._emit_started_webhook("transcribe", rec.id)
        job_queue._emit_completion_webhook("reprocess_transcription", rec.id)
        job_queue._emit_failure_webhook("convert", rec.id, None)
    assert [c.kwargs for c in emit.call_args_list] == [
        dict(user_id=rec.user_id, event_type="recording.transcription.started",
             data={"recording_id": rec.id, "title": "Board call"}),
        dict(user_id=rec.user_id, event_type="recording.transcription.completed",
             data={"recording_id": rec.id, "title": "Board call", "language": "de", "audio_duration_seconds": 61.5,
                   "transcription_duration_seconds": 12, "summarization_duration_seconds": 4}),
        dict(user_id=rec.user_id, event_type="recording.transcription.failed",
             data={"recording_id": rec.id, "title": "Board call", "error": ""}),
    ]


# --- small lookups -------------------------------------------------------------------------------------------------------

def test_the_job_of_a_recording_is_its_waiting_or_running_one(made):
    rec = made.recording()
    assert job_queue.get_job_for_recording(rec.id) is None
    made.job(rec, "summarize", status="completed")
    made.job(rec, "reprocess_summary", status="failed")
    assert job_queue.get_job_for_recording(rec.id) is None
    running = made.job(rec, "transcribe", status="processing")
    assert job_queue.get_job_for_recording(rec.id).id == running.id


def test_enqueue_starts_the_workers_of_the_owner_only(made):
    rec = made.recording(status="PENDING")
    owner, running = job_queue._is_owner, job_queue._running
    try:
        job_queue._is_owner, job_queue._running = False, False
        job_queue.enqueue(rec.user_id, rec.id, "transcribe")
        assert job_queue._running is False
        job_queue._is_owner = True
        job_queue.enqueue(rec.user_id, rec.id, "summarize")
        # With no workers configured in the tests, starting sets the flag and starts no thread
        assert job_queue._running is True
    finally:
        job_queue._is_owner, job_queue._running = owner, running


# --- what the stored error leaves out ------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["hotwords", "initial_prompt", "custom_prompt"])
def test_the_stored_error_does_not_repeat_what_the_job_sent(made, key):
    sent = "Zanzibar quartz ledger of the northern harbour office"
    rec = made.recording(status="SUMMARIZING")
    job = made.job(rec, "reprocess_summary", params={key: sent})
    error = RuntimeError(f"Error code: 401 - invalid api key; the request was: {sent} and nothing else")
    with patch("src.tasks.processing.generate_summary_only_task", side_effect=error), \
            patch.object(job_queue, "_emit_failure_notices") as notices:
        job_queue._process_job(job)
    row = _job_row(job.id)
    assert row.status == "failed"
    assert "401" in row.error_message
    assert "Zanzibar" not in row.error_message and "harbour" not in row.error_message
    db.session.expire_all()
    rec = db.session.get(Recording, rec.id)
    assert "Zanzibar" not in rec.error_message and "Zanzibar" not in rec.summary
    assert "Zanzibar" not in notices.call_args.args[2]


# --- a recording replaced while its job ran ---------------------------------------------------------------------------------

def test_a_failure_is_not_written_to_a_recording_that_took_the_id(made):
    """The id of a deleted recording is given to the next upload (SQLite, #597)."""
    rec = made.recording(status="SUMMARIZING")
    rid, uid = rec.id, rec.user_id
    job = made.job(rec, "reprocess_summary")
    jid = job.id

    def replace_and_fail(*args, **kwargs):
        # Another session, as the request that deletes and the one that uploads are
        with Session(db.engine) as other:
            other.query(Recording).filter_by(id=rid).delete(synchronize_session=False)
            other.commit()
            other.add(Recording(id=rid, user_id=uid, title="New upload", status="PENDING",
                                audio_path="/tmp/new.mp3", created_at=datetime(2031, 5, 6)))
            other.commit()
        raise RuntimeError("Error code: 401 - invalid api key")

    with patch("src.tasks.processing.generate_summary_only_task", side_effect=replace_and_fail), \
            patch.object(job_queue, "_emit_failure_notices") as failure:
        job_queue._process_job(job)

    db.session.expire_all()
    new = db.session.get(Recording, rid)
    assert (new.title, new.status, new.error_message, new.summary) == ("New upload", "PENDING", None, None)
    assert failure.call_count == 0
    # The job goes too, so it is not claimed again
    assert ProcessingJob.query.filter_by(id=jid).count() == 0


# --- what a transcription job hands to its task ---------------------------------------------------------------------------

@pytest.mark.parametrize("job_type", ["transcribe", "reprocess_transcription"])
def test_the_arguments_of_a_transcription_job(made, job_type):
    from contextlib import contextmanager

    params = dict(language="fr", min_speakers=2, max_speakers=5, tag_id=7, hotwords="Zanzibar, quartz",
                  initial_prompt="A board call.", transcription_model="large-v3")
    rec = made.recording(status="PROCESSING", original_filename="board call.m4a")
    job = made.job(rec, job_type, params=params)
    storage = MagicMock()

    @contextmanager
    def materialize(audio_path):
        assert audio_path == "/tmp/gq.mp3"
        yield MagicMock(local_path="/tmp/materialized/gq.mp3")

    storage.materialize.side_effect = materialize
    task = MagicMock(return_value=None)
    with patch("src.tasks.processing.transcribe_audio_task", task), \
            patch("src.services.storage.get_storage_service", return_value=storage), \
            patch("os.path.exists", return_value=True), \
            patch.object(job_queue, "_emit_started_webhook") as started, \
            patch.object(job_queue, "_emit_completion_notices"):
        job_queue._process_job(job)
    (_, recording_id, path, filename, _), kwargs = task.call_args
    assert (recording_id, path, filename) == (rec.id, "/tmp/materialized/gq.mp3", "board call.m4a")
    assert kwargs == params
    started.assert_called_once_with(job_type, rec.id)
    assert _job_row(job.id).status == "completed"


# --- a stitch that fails ---------------------------------------------------------------------------------------------

STITCH_ERROR = "ffmpeg segment concat failed (exit 1): no chunks"


def _failed_stitch(made, session_status):
    """Run a stitch job whose stitch fails. Returns (recording row, session status, session error) as stored."""
    from src.models import RecordingSession
    from src.services.recording_stitch import StitchError

    rec = made.recording(status="STITCHING")
    sess = RecordingSession(user_id=rec.user_id, status=session_status, finalized_recording_id=rec.id)
    db.session.add(sess)
    db.session.commit()
    session_id, recording_id = sess.id, rec.id
    job = made.job(rec, "stitch", params={"session_id": session_id})
    try:
        with patch("src.services.recording_stitch.stitch_recording_session", side_effect=StitchError(STITCH_ERROR)), \
                patch("src.services.recording_stitch.kickoff_transcription_for_stitched") as kickoff, \
                pytest.raises(StitchError):
            job_queue._run_stitch(job, rec, {"session_id": session_id})
        assert kickoff.call_count == 0
        # Only what the job committed is stored
        db.session.rollback()
        db.session.expire_all()
        stored = db.session.get(RecordingSession, session_id)
        return db.session.get(Recording, recording_id), stored.status, stored.error_message
    finally:
        db.session.rollback()
        RecordingSession.query.filter_by(id=session_id).delete(synchronize_session=False)
        db.session.commit()


@pytest.mark.parametrize("session_status", ["finalizing", "recording"])
def test_a_failed_stitch_stores_the_error_on_the_recording_and_on_its_session(made, session_status):
    rec, status, error = _failed_stitch(made, session_status)
    assert (rec.status, rec.error_message) == ("FAILED", STITCH_ERROR)
    assert rec.transcription == f"Processing failed: {STITCH_ERROR}"
    assert (status, error) == ("failed", STITCH_ERROR)


@pytest.mark.parametrize("session_status", ["finalized", "aborted", "expired"])
def test_a_failed_stitch_leaves_a_session_that_has_ended_as_it_is(made, session_status):
    rec, status, error = _failed_stitch(made, session_status)
    assert (status, error) == (session_status, None)
    assert (rec.status, rec.transcription) == ("FAILED", f"Processing failed: {STITCH_ERROR}")


# --- a transcription that ended FAILED without raising ---------------------------------------------------------------

BUDGET_MESSAGE = "The monthly transcription budget is used up."


@pytest.mark.parametrize("status,stored,outcome,expected", [
    ("FAILED", "empty", None, "empty"),
    ("FAILED", BUDGET_MESSAGE, BUDGET_MESSAGE, BUDGET_MESSAGE),
    # The message of an earlier failure on a recording that is not FAILED now
    ("COMPLETED", "empty", None, None),
    ("SUMMARIZING", BUDGET_MESSAGE, BUDGET_MESSAGE, None),
    # FAILED for another reason, or without a message
    ("FAILED", "The summary failed.", None, None),
    ("FAILED", None, None, None),
])
def test_the_error_of_a_transcription_that_ended_failed_without_raising(made, status, stored, outcome, expected):
    from src.tasks.processing import EMPTY_TRANSCRIPT_MESSAGE

    def text(value):
        return EMPTY_TRANSCRIPT_MESSAGE if value == "empty" else value

    rec = made.recording(status=status, error_message=text(stored))
    for job_type in ("transcribe", "reprocess_transcription"):
        assert job_queue._terminal_failure_error(job_type, rec.id, outcome) == text(expected)
    # A summary job has no such outcome
    assert job_queue._terminal_failure_error("reprocess_summary", rec.id, outcome) is None


def test_a_recording_that_is_gone_has_no_error_of_a_transcription_that_ended_failed(made):
    assert job_queue._terminal_failure_error("transcribe", 987654321, "x") is None


# --- binding the application -----------------------------------------------------------------------------------------

def test_the_queue_works_in_the_application_it_was_given(made):
    bound = job_queue._app
    job_queue._app = None
    try:
        job_queue.init_app(app)
        assert job_queue._app is app
    finally:
        job_queue._app = bound


# --- lookups made during a request -----------------------------------------------------------------------------------

def test_the_jobs_of_a_recording_are_read_through_the_connection_of_the_caller(made):
    """As tests/test_db_pool_667.py does for the other lookups of the status route (#667)."""
    from sqlalchemy import event

    rec = made.recording()
    first = made.job(rec, "transcribe", status="processing")
    second = made.job(rec, "summarize", status="queued")
    made.job(rec, "index_chunks", status="queued")
    ids = [second.id, first.id]
    checkouts = []

    def counted(*args):
        checkouts.append(1)

    db.session.connection()   # the caller holds its connection
    event.listen(db.engine, "checkout", counted)
    try:
        jobs = job_queue.get_active_jobs(rec.id)
    finally:
        event.remove(db.engine, "checkout", counted)
    assert [job.id for job in jobs] == ids
    assert checkouts == []


# --- a recording finished while the transcription job ended ----------------------------------------------------------

def test_a_recording_its_summary_job_finished_meanwhile_is_not_finished_again(made):
    rec = made.recording(status="SUMMARIZING")
    assert rec.status == "SUMMARIZING"   # read in this session before the summary job ends
    with db.engine.begin() as conn:
        conn.execute(Recording.__table__.update().where(Recording.id == rec.id).values(status="COMPLETED"))
    with patch("src.tasks.processing.finish_processing") as finish:
        FairJobQueue._settle_handed_off(rec.id)
    assert finish.call_count == 0


def test_a_recording_without_a_transcript_gets_no_chunks(made):
    rec = made.recording(transcription=None)
    job = made.job(rec, "index_chunks")
    with patch("src.services.embeddings.process_recording_chunks") as build:
        job_queue._process_job(job)
    assert build.call_count == 0
    assert _job_row(job.id).status == "completed"
