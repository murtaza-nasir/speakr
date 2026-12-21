"""A recording deleted while its job's failure is stored ends the job quietly (#681).

The rows go between the worker's re-read and its commit, and the commit
raised StaleDataError out of the worker loop.
"""

from unittest.mock import patch

from src.database import db
from src.models import ProcessingJob, Recording
from src.services.job_queue import job_queue, MAX_RETRIES
from tests.job_queue_reuse_support import (  # noqa: F401  (fixtures)
    _bind_queue, _claimed_summary_job, _delete_recording_rows, _fresh, made,
)


def test_recording_deleted_while_a_final_failure_is_stored(made):  # noqa: F811
    """The rows went between the re-read and the commit: StaleDataError, caught."""
    uid, rid, jid, job = _claimed_summary_job(made)
    row = db.session.get(ProcessingJob, jid)
    row.retry_count = MAX_RETRIES - 1
    db.session.commit()

    def release(job_row):
        _delete_recording_rows(rid)

    with patch.object(job_queue, '_run_summarization', side_effect=RuntimeError("boom")), \
            patch.object(job_queue, '_release_remote_task', side_effect=release), \
            patch.object(job_queue, '_emit_failure_webhook') as hook, \
            patch.object(job_queue, '_emit_failure_email') as mail:
        job_queue._process_job(job)   # does not raise

    assert _fresh(jid) is None
    assert db.session.get(Recording, rid) is None
    hook.assert_not_called()
    mail.assert_not_called()


def test_recording_deleted_while_a_retry_is_stored(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    from src.utils import error_text

    real = error_text.user_error_text

    def scrub_then_delete(*args, **kwargs):
        text = real(*args, **kwargs)
        _delete_recording_rows(rid)
        return text

    with patch.object(job_queue, '_run_summarization', side_effect=RuntimeError("boom")), \
            patch('src.services.job_queue.user_error_text', side_effect=scrub_then_delete):
        job_queue._process_job(job)

    assert _fresh(jid) is None


def test_final_failure_notices_are_sent_after_the_failure_is_stored(made):  # noqa: F811
    uid, rid, jid, job = _claimed_summary_job(made)
    row = db.session.get(ProcessingJob, jid)
    row.retry_count = MAX_RETRIES - 1
    db.session.commit()
    seen = []

    def hook(job_type, recording_id, error):
        with db.engine.connect() as conn:
            seen.append(conn.execute(db.text("SELECT status FROM processing_job WHERE id = :j"),
                                     {"j": jid}).scalar())

    with patch.object(job_queue, '_run_summarization', side_effect=RuntimeError("boom")), \
            patch.object(job_queue, '_emit_failure_webhook', side_effect=hook):
        job_queue._process_job(job)

    assert seen == ['failed']
