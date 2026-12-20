"""A worker never writes onto a job that received its id after a delete (#675),
and a recording deleted while a failure is stored ends the job quietly (#681).

Deleting a recording deletes its jobs, and SQLite gives the next new job the
id of a deleted row that held the highest id. The worker of the old job
re-reads its row by id: without a check of the row's identity it marked the
new job completed without running it, raised its retry count or deleted it.
The new job is inserted with the old id explicitly, so the tests behave the
same on PostgreSQL, whose ids are not reused.
"""

from datetime import datetime, timedelta
from unittest.mock import patch

from src.database import db
from src.services import job_control
from src.services.job_queue import job_queue
from tests.job_queue_reuse_support import (  # noqa: F401  (fixtures)
    _bind_queue, _claimed_summary_job, _delete_recording_rows, _fresh, _insert_job_with_id,
    _recording, made,
)


def test_completion_leaves_a_new_job_with_the_reused_id_alone(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    other_rid = _recording(made, uid)

    def runner(*args, **kwargs):
        _delete_recording_rows(rid)
        _insert_job_with_id(jid, uid, other_rid)

    with patch.object(job_queue, '_run_summarization', side_effect=runner), \
            patch.object(job_queue, '_emit_completion_webhook') as hook, \
            patch.object(job_queue, '_emit_completion_email') as mail:
        job_queue._process_job(job)

    new_job = _fresh(jid)
    assert new_job is not None
    assert new_job.recording_id == other_rid
    assert new_job.status == 'queued'
    assert new_job.completed_at is None
    hook.assert_not_called()
    mail.assert_not_called()


def test_a_failure_does_not_delete_a_new_job_with_the_reused_id(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    other_rid = _recording(made, uid)

    def runner(*args, **kwargs):
        _delete_recording_rows(rid)
        _insert_job_with_id(jid, uid, other_rid)
        raise RuntimeError("provider went away")

    with patch.object(job_queue, '_run_summarization', side_effect=runner), \
            patch.object(job_queue, '_emit_failure_webhook') as hook:
        job_queue._process_job(job)

    new_job = _fresh(jid)
    assert new_job is not None and new_job.recording_id == other_rid
    assert new_job.status == 'queued'
    hook.assert_not_called()


def test_a_failure_does_not_retry_a_new_job_of_the_same_recording(made):  # noqa: F811
    """Same recording, same id, later creation time: another job."""
    uid, rid, jid, job = _claimed_summary_job(made)

    def runner(*args, **kwargs):
        with db.engine.begin() as conn:
            conn.execute(db.text("DELETE FROM processing_job WHERE id = :j"), {"j": jid})
        _insert_job_with_id(jid, uid, rid)
        raise RuntimeError("provider went away")

    with patch.object(job_queue, '_run_summarization', side_effect=runner), \
            patch.object(job_queue, '_emit_failure_webhook'):
        job_queue._process_job(job)

    new_job = _fresh(jid)
    assert new_job.status == 'queued'
    assert new_job.retry_count == 0
    assert new_job.error_message is None


def test_a_cancel_does_not_delete_a_new_job_with_the_reused_id(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)

    def runner(*args, **kwargs):
        with db.engine.begin() as conn:
            conn.execute(db.text("DELETE FROM processing_job WHERE id = :j"), {"j": jid})
        _insert_job_with_id(jid, uid, rid)
        raise job_control.JobCanceled(jid)

    with patch.object(job_queue, '_run_summarization', side_effect=runner):
        job_queue._process_job(job)

    assert _fresh(jid) is not None


def test_the_control_of_an_old_job_does_not_touch_the_new_one(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    created_at = job.created_at
    with db.engine.begin() as conn:
        conn.execute(db.text("DELETE FROM processing_job WHERE id = :j"), {"j": jid})
    _insert_job_with_id(jid, uid, rid)
    with db.engine.begin() as conn:
        conn.execute(db.text("UPDATE processing_job SET status = 'processing', cancel_requested_at = :t "
                             "WHERE id = :j"), {"j": jid, "t": datetime.utcnow()})

    control = job_control.JobControl(jid, created_at=created_at)
    assert control.cancel_requested() is False
    control.stage('titling')
    assert _fresh(jid).stage is None
    # Without the creation time the id alone decides, as before.
    assert job_control.JobControl(jid).cancel_requested() is True


def test_own_job_returns_the_claimed_row(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    assert job_queue._own_job(jid, rid, job.created_at).id == jid
    assert job_queue._own_job(jid, rid + 100000, job.created_at) is None
    assert job_queue._own_job(jid, rid, job.created_at - timedelta(seconds=5)) is None
