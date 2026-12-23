"""What a person may do to a processing job, and what it does: one owner.

The actions:

    retry      a failed job is queued again, with its attempts reset. Refused
               while another job of the same type waits or runs for the
               recording (ux_processing_job_active_type).
    retry_now  a job that waits for its next attempt (a retry after a
               temporary error) loses the wait, so a worker can claim it.
    cancel     a waiting job is removed and its recording settled; a running
               job is marked, and its worker stops at the next safe point
               (src/services/job_cancel.py has the mechanics).
    delete     an ended job leaves the lists. For a failed new upload the
               recording and its audio are deleted with it.
    clear      the completed or the failed jobs of a selection leave the
               lists; a failed one first releases its task on the
               transcription service. No recording is deleted.

The rule: the user who started the job, or a full administrator (may_act).
The owner of the recording may cancel, delete and clear a job that someone
else started on it (may_end), but not retry it. A retry also needs
the owner of the job to have the right to reprocess the recording still
(may_run): a job outlives the share it was started through. The owner routes
of src/api/recordings.py and the admin routes of the Jobs tab
(src/api/admin.py) call the functions below, so both give the same outcome
for a job in the same state. tests/test_job_actions_owner.py fails when
another module changes the state of a job for one of these actions.

Each function returns an Outcome: a result name when the action took effect,
else an api_error() code with its HTTP status. An action of an administrator
on the job of another account, and every action through the Jobs tab, is
recorded in the audit log (admin.job.retried, admin.job.canceled,
admin.job.deleted, admin.jobs.cleared); a refused one with the outcome
failed and the reason.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Tuple

from sqlalchemy.exc import IntegrityError

from src.database import db
from src.models.recording_status import ACTIVE_JOB_STATES, ENDED_JOB_STATES
from src.services.recording_access import DELETE as DELETE_RECORDING
from src.services.recording_access import (
    END_JOB, OWN_JOB, REPROCESS, TRIM, can, may_delete_recordings, owned_condition)
from src.services.storage import get_storage_service
from src.utils.localization import LazyTranslation

logger = logging.getLogger(__name__)

RETRY = 'retry'
RETRY_NOW = 'retry_now'
CANCEL = 'cancel'
DELETE = 'delete'
BULK_ACTIONS = (RETRY, RETRY_NOW, CANCEL, DELETE)
CLEARABLE = ENDED_JOB_STATES
BULK_LIMIT = 100

# The message of each result, in the language of the request.
MESSAGES = {
    'retried': LazyTranslation('server.apiMessage.jobQueuedForRetry'),
    'retry_now': LazyTranslation('server.apiMessage.jobRetryNow'),
    'removed': LazyTranslation('server.apiMessage.jobCanceled'),
    'cancel_requested': LazyTranslation('server.apiMessage.jobCancelRequested'),
    'deleted': LazyTranslation('server.apiMessage.jobDeleted'),
}

# The text of a waiting job that a reset of its recording retires.
RESET_MESSAGE = 'Cancelled by manual reset.'

# The effect of each job type (JOB_RUNNERS in src/services/job_queue.py) on its
# recording. A stitch, merge, upload or meeting bot job works on a recording of
# the user who started it.
JOB_EFFECTS = {
    **dict.fromkeys(('transcribe', 'reprocess_transcription', 'summarize', 'reprocess_summary',
                     'translate_transcription', 'index_chunks', 'convert', 'ingest_upload', 'stitch', 'merge',
                     'meeting_bot_fetch'), REPROCESS),
    'trim': TRIM,
}


@dataclass
class Outcome:
    """result: what happened ('retried', 'retry_now', 'removed',
    'cancel_requested', 'deleted'), or None when refused. error: the
    api_error() code of a refusal. status: the HTTP status of the answer."""

    result: Optional[str] = None
    error: Optional[str] = None
    status: int = 200
    job_id: Optional[int] = None
    recording_deleted: bool = False
    response: Optional[object] = None  # a ready answer: the 403 of a missing token scope

    @property
    def ok(self):
        return self.error is None

    @property
    def message(self):
        """The confirmation of the result, translated; None for a refusal."""
        text = MESSAGES.get(self.result)
        return str(text) if text is not None else None


@dataclass
class BulkResult:
    """The outcome of an action on many jobs: the ids done and the ids
    skipped with the api_error() code of the reason."""

    action: str
    done: List[int] = field(default_factory=list)
    skipped: List[Tuple[int, str]] = field(default_factory=list)


def _refused(code, status, job_id=None):
    return Outcome(error=code, status=status, job_id=job_id)


# --- the rule ---------------------------------------------------------------------

def may_act(user, job):
    """Whether user may retry, cancel, delete or clear job: who started it, or a
    full administrator. A group administrator has no right over the jobs of
    the members."""
    return job is not None and can(user, None, OWN_JOB, job=job)


def may_end(user, job):
    """Whether user may cancel, delete or clear job: whoever may_act, and the
    owner of the recording it works on."""
    from src.models import Recording
    return may_act(user, job) or (
        job is not None and can(user, db.session.get(Recording, job.recording_id), END_JOB))


def listed_jobs_condition(user):
    """SQL condition on ProcessingJob for the jobs in the user's list: those the
    user started, and those of others on the user's recordings."""
    from src.models import ProcessingJob, Recording
    return db.or_(ProcessingJob.user_id == user.id, ProcessingJob.recording_id.in_(
        db.session.query(Recording.id).filter(owned_condition(user))))


def may_run(job, recording):
    """Whether the user of job may still cause its effect (JOB_EFFECTS) on
    recording. The access a job was started with can end while it waits or
    after it failed, so a retry asks this, and so does the worker at the start
    of every job (src/services/job_queue.py) and before it stores a result
    (may_save)."""
    # A type without a runner, from another version, fails in the worker
    return can(job.user_id, recording, JOB_EFFECTS.get(job.job_type, REPROCESS))


def may_save(job):
    """Whether the user of a running job (a ProcessingJob or its user_id,
    recording_id and job_type) may still change the recording. Asked again
    right before a result is stored (job_control.check_access), and read
    anew: a share can end, or lose its edit right, in another session while
    the job works.

    A stitch, merge, upload or meeting bot job writes only a recording of the
    user who started it, which its own code checks.
    """
    from src.models import InternalShare, Recording
    recording = db.session.get(Recording, job.recording_id)
    if recording is None:
        return True  # nothing to protect: the job finds out itself
    with db.session.no_autoflush:
        InternalShare.query.filter_by(recording_id=job.recording_id, shared_with_user_id=job.user_id) \
            .populate_existing().first()
        return may_run(job, recording)


def _retry_refused(job):
    """Whether a retry of job is refused because its user lost the access."""
    from src.models import Recording
    recording = db.session.get(Recording, job.recording_id)
    return recording is not None and not may_run(job, recording)


def _admin_acting(user, job, admin):
    """An action that is recorded in the audit log: through the Jobs tab, or
    by an administrator on the job of another account."""
    return bool(getattr(user, 'is_admin', False)) and (admin or job.user_id != getattr(user, 'id', None))


def _load(job_id):
    """The job as it is now. Workers write jobs from other sessions, so
    nothing read earlier in this one is trusted."""
    from src.models import ProcessingJob
    db.session.expire_all()
    return db.session.get(ProcessingJob, job_id)


def _checked(job_id, user, rule=may_act):
    """(job, None), or (None, Outcome) for a missing job or a user refused by
    rule (may_act, or may_end)."""
    job = _load(job_id)
    if job is None:
        return None, _refused('job_not_found', 404, job_id)
    if not rule(user, job):
        return None, _refused('access_denied', 403, job_id)
    return job, None


# --- audit --------------------------------------------------------------------------

def _audit_in_tx(event, job, details):
    from src.services import audit
    audit.record_in_tx(event, recording_id=job.recording_id, recording_owner_id=job.user_id,
                       target_user_id=job.user_id, details={'job_id': job.id, 'kind': job.job_type, **details})


def _audit_refusal(event, job, reason, details=None):
    from src.services import audit
    audit.record(event, recording_id=job.recording_id, recording_owner_id=job.user_id,
                 target_user_id=job.user_id, outcome='failed',
                 details={'job_id': job.id, 'kind': job.job_type, 'reason': reason, **(details or {})})


def _refuse(job, user, admin, event, code, status, details=None):
    if _admin_acting(user, job, admin):
        _audit_refusal(event, job, code, details)
    return _refused(code, status, job.id)


# --- the transcription service ------------------------------------------------------

def release_provider_tasks(jobs):
    """Best-effort removal of the WhisperX ASR jobs saved on these processing
    jobs. The saved task of a job is cleared once the service confirms it is
    gone. Never raises; the caller commits."""
    try:
        from src.services.transcription.provider_tasks import release_remote_task
        for job in jobs:
            if job.provider_task:
                release_remote_task(job)
    except Exception as e:
        logger.warning(f"Cancelling ASR service jobs failed: {type(e).__name__}")


# --- one job ------------------------------------------------------------------------

def retry(job_id, user, *, admin=False):
    """Queue a failed job again, with its attempts reset."""
    from src.models import ProcessingJob

    job, refused = _checked(job_id, user)
    if refused:
        return refused
    if job.status != 'failed':
        return _refuse(job, user, admin, 'admin.job.retried', 'job_retry_failed_only', 400, {'action': RETRY})
    if _retry_refused(job):
        return _refuse(job, user, admin, 'admin.job.retried', 'access_denied', 403, {'action': RETRY})

    # Only one job of a type may be queued or running per recording
    # (ux_processing_job_active_type), so a newer one blocks the retry.
    active = ProcessingJob.query.filter(
        ProcessingJob.recording_id == job.recording_id,
        ProcessingJob.job_type == job.job_type,
        ProcessingJob.status.in_(ACTIVE_JOB_STATES),
    ).first()
    if active:
        return _refuse(job, user, admin, 'admin.job.retried', 'recording_already_processing', 409, {'action': RETRY})

    job.status = 'queued'
    job.error_message = None
    job.retry_count = 0
    job.retry_after_at = None
    job.started_at = None
    job.completed_at = None
    job.progress_done = None
    job.progress_total = None
    job.progress_kind = None
    job.stage = None
    job.stage_detail = None
    job.cancel_requested_at = None
    if _admin_acting(user, job, admin):
        _audit_in_tx('admin.job.retried', job, {'action': RETRY})
    try:
        db.session.commit()
    except IntegrityError:
        # A job of the same type was queued between the check and the commit.
        db.session.rollback()
        job = _load(job_id)
        if job is not None and _admin_acting(user, job, admin):
            _audit_refusal('admin.job.retried', job, 'recording_already_processing', {'action': RETRY})
        return _refused('recording_already_processing', 409, job_id)
    logger.info(f"Job {job_id} queued for retry by user {user.id}")
    return Outcome(result='retried', job_id=job_id)


def retry_now(job_id, user, *, admin=False):
    """Let a job that waits for its next attempt be claimed at once."""
    from sqlalchemy import update
    from src.models import ProcessingJob

    job, refused = _checked(job_id, user)
    if refused:
        return refused
    if job.status != 'queued' or job.retry_after_at is None:
        return _refuse(job, user, admin, 'admin.job.retried', 'job_not_retrying', 409, {'action': RETRY_NOW})
    if _retry_refused(job):
        return _refuse(job, user, admin, 'admin.job.retried', 'access_denied', 403, {'action': RETRY_NOW})
    view_id, view_recording, view_owner, view_type = job.id, job.recording_id, job.user_id, job.job_type
    changed = db.session.execute(
        update(ProcessingJob)
        .where(ProcessingJob.id == job_id, ProcessingJob.status == 'queued',
               ProcessingJob.retry_after_at.isnot(None))
        .values(retry_after_at=None)
    ).rowcount
    if not changed:
        # A worker claimed it a moment earlier.
        db.session.rollback()
        job = _load(job_id)
        if job is not None:
            return _refuse(job, user, admin, 'admin.job.retried', 'job_not_retrying', 409, {'action': RETRY_NOW})
        return _refused('job_not_found', 404, job_id)
    if bool(getattr(user, 'is_admin', False)) and (admin or view_owner != user.id):
        from src.services import audit
        audit.record_in_tx('admin.job.retried', recording_id=view_recording, recording_owner_id=view_owner,
                           target_user_id=view_owner,
                           details={'job_id': view_id, 'kind': view_type, 'action': RETRY_NOW})
    db.session.commit()
    logger.info(f"Job {job_id} released for its next attempt by user {user.id}")
    return Outcome(result='retry_now', job_id=job_id)


def cancel(job_id, user, *, admin=False):
    """Cancel a waiting or running job (src/services/job_cancel.py)."""
    from src.models import ProcessingJob
    from src.services.job_cancel import NotCancelable, cancel_job

    job, refused = _checked(job_id, user, may_end)
    if refused:
        return refused
    if job.status in ENDED_JOB_STATES:
        return _refuse(job, user, admin, 'admin.job.canceled', 'job_already_finished', 409)
    if job.job_type in ProcessingJob.NOT_CANCELABLE:
        return _refuse(job, user, admin, 'admin.job.canceled', 'job_not_cancelable', 409)
    acting = _admin_acting(user, job, admin)
    view = _JobView(job)
    try:
        result = cancel_job(job_id)
    except NotCancelable:
        return _refuse(view, user, admin, 'admin.job.canceled', 'job_not_cancelable', 409)
    if result == 'gone':
        return _refused('job_not_found', 404, job_id)
    if result not in ('removed', 'cancel_requested'):
        # The job ended while the cancel was on its way: nothing was
        # canceled, and the row stays for the list of finished jobs.
        if acting:
            _audit_refusal('admin.job.canceled', view, 'job_already_finished')
        return _refused('job_already_finished', 409, job_id)
    if acting:
        _audit_in_tx('admin.job.canceled', view, {'result': result})
        db.session.commit()
    logger.info(f"Job {job_id}: {result} by user {user.id}")
    return Outcome(result=result, status=200 if result == 'removed' else 202, job_id=job_id)


def deletes_recording(job):
    """Whether deleting this ended job deletes its recording: a failed new
    upload. A recording that a later attempt completed, that has a transcript
    or that another job works on now is kept, and only the job goes."""
    if job.status != 'failed' or not job.is_new_upload:
        return False
    from src.models import ProcessingJob, Recording
    from src.tasks.processing import transcript_is_stored
    recording = db.session.get(Recording, job.recording_id)
    if recording is None:
        return True
    if recording.status == 'COMPLETED' or transcript_is_stored(recording):
        return False
    return ProcessingJob.query.filter(ProcessingJob.recording_id == recording.id, ProcessingJob.id != job.id,
                                      ProcessingJob.status.in_(ACTIVE_JOB_STATES)).first() is None


def delete(job_id, user, *, admin=False, scope_refusal=None):
    """Remove an ended job from the lists. A failed new upload takes its
    recording and audio with it, when user may delete recordings.
    scope_refusal: the function of recording_access, which the owner route
    passes, for an API token without the delete scope."""
    from src.models import ProcessingJob, Recording

    job, refused = _checked(job_id, user, may_end)
    if refused:
        return refused
    if job.status in ACTIVE_JOB_STATES:
        return _refuse(job, user, admin, 'admin.job.deleted', 'job_still_active', 409)

    if deletes_recording(job):
        if not may_delete_recordings(user):
            return _refused('recording_delete_admin_only', 403, job_id)
        response = scope_refusal(DELETE_RECORDING) if scope_refusal else None
        if response is not None:
            return Outcome(error='insufficient_scope', status=403, job_id=job_id, response=response)

    view = _JobView(job)
    # A transcription still running on the WhisperX ASR service is cancelled
    # there, and a finished one has its stored transcript removed.
    release_provider_tasks([job])

    recording_deleted = False
    if deletes_recording(job):
        recording = db.session.get(Recording, job.recording_id)
        if recording:
            if recording.audio_path:
                from src.utils.log_filters import loggable_error
                try:
                    get_storage_service().delete(recording.audio_path, missing_ok=True)
                except Exception as e:
                    logger.error(f"Error deleting audio file of recording {recording.id}: "
                                 f"{loggable_error(e, recording.audio_path)}")
            # Every processing job of the recording goes first.
            ProcessingJob.query.filter_by(recording_id=recording.id).delete()
            # The session of a failed browser recording holds its title and notes.
            from src.services.recording_deletion import delete_attachment_files, forget_recording_sessions
            forget_recording_sessions(recording.id)
            delete_attachment_files(recording)
            db.session.delete(recording)
            recording_deleted = True
        else:
            db.session.delete(job)
    else:
        db.session.delete(job)
    if _admin_acting(user, view, admin):
        _audit_in_tx('admin.job.deleted', view, {'recording_deleted': recording_deleted})
    db.session.commit()
    logger.info(f"Job {job_id} deleted by user {user.id}")
    return Outcome(result='deleted', job_id=job_id, recording_deleted=recording_deleted)


def cancel_or_delete(job_id, user, *, admin=False, scope_refusal=None):
    """DELETE on a job: a waiting or running job is canceled, an ended one deleted."""
    job, refused = _checked(job_id, user, may_end)
    if refused:
        return refused
    if job.status in ACTIVE_JOB_STATES:
        return cancel(job_id, user, admin=admin)
    return delete(job_id, user, admin=admin, scope_refusal=scope_refusal)


class _JobView:
    """The fields of a job that outlive its row, for the audit event."""

    def __init__(self, job):
        self.id = job.id
        self.user_id = job.user_id
        self.recording_id = job.recording_id
        self.job_type = job.job_type


# --- many jobs ----------------------------------------------------------------------

_ACTIONS = {RETRY: retry, RETRY_NOW: retry_now, CANCEL: cancel, DELETE: delete}


def bulk(action, job_ids, user, *, admin=False):
    """The same action on each job, by the rules of one job. Returns a BulkResult."""
    run = _ACTIONS[action]
    result = BulkResult(action=action)
    for job_id in dict.fromkeys(job_ids):
        try:
            outcome = run(job_id, user, admin=admin)
        except Exception as e:
            db.session.rollback()
            logger.error(f"Bulk {action} of job {job_id} failed: {type(e).__name__}", exc_info=True)
            outcome = _refused('unexpected_error', 500, job_id)
        if outcome.ok:
            result.done.append(job_id)
        else:
            result.skipped.append((job_id, outcome.error))
    return result


def clear(user, status, condition=None, *, admin=False, filters=()):
    """Remove the completed or the failed jobs that match condition (an SQL
    condition on ProcessingJob; None for all) and that user may act on.
    Returns the number removed. A failed job first releases its task on the
    transcription service. Recordings are kept."""
    from src.models import ProcessingJob

    if status not in CLEARABLE:
        raise ValueError(status)
    query = ProcessingJob.query.filter(ProcessingJob.status == status)
    if condition is not None:
        query = query.filter(condition)
    if not getattr(user, 'is_admin', False):
        query = query.filter(listed_jobs_condition(user))
    if status == 'failed':
        # An ASR service job that could not be removed when its processing
        # job failed gets one more attempt before the row goes.
        release_provider_tasks(query.filter(ProcessingJob.provider_task.isnot(None)).all())
    count = query.delete(synchronize_session=False)
    if admin and getattr(user, 'is_admin', False):
        from src.services import audit
        audit.record_in_tx('admin.jobs.cleared', details={
            'status': status, 'count': count, 'filters': list(filters), 'action': 'clear',
            'temporary_only': False})
    db.session.commit()
    logger.info(f"Cleared {count} {status} jobs for user {user.id}")
    return count


def retry_matching(user, condition=None, *, admin=False, filters=(), temporary_only=False):
    """Retry each failed job that matches condition, by the rule of one job.
    Returns a BulkResult."""
    from src.models import ProcessingJob

    query = db.session.query(ProcessingJob.id).filter(ProcessingJob.status == 'failed')
    if condition is not None:
        query = query.filter(condition)
    if not getattr(user, 'is_admin', False):
        query = query.filter(ProcessingJob.user_id == user.id)
    ids = [job_id for (job_id,) in query.order_by(ProcessingJob.id)]
    result = bulk(RETRY, ids, user, admin=admin)
    if admin and getattr(user, 'is_admin', False):
        from src.services import audit
        audit.record('admin.jobs.cleared', details={
            'status': 'failed', 'count': len(result.done), 'filters': list(filters), 'action': RETRY,
            'temporary_only': bool(temporary_only)})
    return result


# --- a reset of the recording -----------------------------------------------------

def retire_waiting_jobs(recording_id):
    """The waiting jobs of a recording that is reset to FAILED end as failed,
    so none claims the recording later and overwrites the reset. A running
    job is left to finish; it sets its own status. The caller commits."""
    from src.models import ProcessingJob

    waiting = ProcessingJob.query.filter_by(recording_id=recording_id, status='queued')
    # A queued job may hold an ASR service job from an earlier attempt.
    release_provider_tasks(waiting.all())
    waiting.update({'status': 'failed', 'error_message': RESET_MESSAGE, 'completed_at': datetime.utcnow()},
                   synchronize_session=False)
