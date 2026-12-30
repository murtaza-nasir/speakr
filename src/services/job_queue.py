"""
Fair database-backed job queue for background processing tasks.

This queue ensures:
- Jobs persist across application restarts
- Fair round-robin scheduling between users
- Separate queues for transcription (slow) and summary (fast) jobs
- Limited concurrency to prevent overwhelming external services
- Automatic recovery of orphaned jobs
"""

import os
import json
import threading
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from contextlib import contextmanager

logger = logging.getLogger(__name__)


class _WakeableSleep:
    """The idle worker wait: a sleep that enqueue() can end early.

    A worker records the wake generation before it checks the queue, then
    sleeps until the generation changes or the timeout passes. That closes
    the race where an enqueue commits between the empty claim and the wait.
    A wake in another process cannot reach this one; its wait still ends at
    POLL_INTERVAL, so fallback polling keeps working across processes.

    The module exposes the instance as ``_wakeable_sleep``, so tests that replace
    its ``sleep`` keep their seam.
    """

    def __init__(self):
        self._condition = threading.Condition()
        self._generation = 0
        self._local = threading.local()

    def mark(self):
        """Record the generation seen before a claim attempt."""
        with self._condition:
            self._local.generation = self._generation

    def wake(self):
        """End every idle wait in this process."""
        with self._condition:
            self._generation += 1
            self._condition.notify_all()

    def sleep(self, seconds):
        """Wait for ``seconds`` unless new work is woken first."""
        with self._condition:
            since = getattr(self._local, 'generation', self._generation)
            if self._generation != since:
                return
            self._condition.wait_for(lambda: self._generation != since, timeout=seconds)


_wakeable_sleep = _WakeableSleep()

from src.services.error_classification import is_permanent_error, SummaryStepFailed
from src.utils.error_text import describe_error, log_failure, user_error_text

# Configuration
TRANSCRIPTION_WORKERS = int(os.environ.get('JOB_QUEUE_WORKERS', '2'))
SUMMARY_WORKERS = int(os.environ.get('SUMMARY_QUEUE_WORKERS', '2'))
INDEX_WORKERS = int(os.environ.get('INDEX_QUEUE_WORKERS', '1'))
CONVERT_WORKERS = int(os.environ.get('CONVERT_QUEUE_WORKERS', '2'))
MAX_RETRIES = int(os.environ.get('JOB_MAX_RETRIES', '3'))
# The delay before a retry after a transient failure: 5 s after the first
# failed attempt, then twice as long after each further one, at most 5 min
# (#756).
RETRY_BASE_DELAY_SECONDS = 5
RETRY_MAX_DELAY_SECONDS = 300


def retry_delay_seconds(retry_count, retry_after=None):
    """Seconds to wait before the next attempt, after retry_count failed attempts.

    A provider-supplied ``retry_after`` (its Retry-After) raises the delay
    but never lowers it, and the cap still applies so a provider asking
    for an hour does not park the job indefinitely.
    """
    exponent = max(retry_count - 1, 0)
    if exponent >= 16:
        delay = RETRY_MAX_DELAY_SECONDS
    else:
        delay = min(RETRY_BASE_DELAY_SECONDS * 2 ** exponent, RETRY_MAX_DELAY_SECONDS)
    if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool) and retry_after > 0:
        delay = min(max(delay, retry_after), RETRY_MAX_DELAY_SECONDS)
    return delay
POLL_INTERVAL = 1.0  # seconds between checking for new jobs
# Hours a completed job row is kept after it ended (the daily cleanup).
COMPLETED_JOB_RETENTION_HOURS = 7 * 24

# Job type categories.
#
# 'stitch' (server-side recording-session assembly) and 'ingest_upload' (a
# sliced upload's deferred ingestion) live in the transcription category on
# purpose: they are the local ffmpeg and ingest steps that gate the
# recording's transcription, and putting them here means the existing
# transcription workers claim them, get_queue_status counts them, and
# get_position_in_queue places them — no separate worker pool or queue
# needed. Every consumer routes via "SUMMARY_JOBS if ... else
# TRANSCRIPTION_JOBS", so membership in this list is the single source of
# truth for the whole pipeline.
TRANSCRIPTION_JOBS = ['transcribe', 'reprocess_transcription', 'stitch', 'ingest_upload', 'merge']
SUMMARY_JOBS = ['summarize', 'reprocess_summary', 'translate_transcription']
# Building a recording's Inquire chunks (embeddings) has its own workers, so a
# slow embedding model never holds up a transcription or a summary (#541).
INDEX_JOBS = ['index_chunks']
# Converting an upload after the upload is answered (#543). FFmpeg uses
# several cores, so this queue has its own, small pool of workers.
# A trim (#660) is an ffmpeg cut as well. The download of a meeting bot's
# audio (src/services/meeting_bots/service.py) runs here too: it is local file
# work before the transcription, and must start at once because a provider's
# download link expires.
CONVERT_JOBS = ['convert', 'trim', 'meeting_bot_fetch']

QUEUES = {'transcription': TRANSCRIPTION_JOBS, 'summary': SUMMARY_JOBS, 'index': INDEX_JOBS,
          'convert': CONVERT_JOBS}

# Dispatch table: job type -> name of the FairJobQueue method that runs it.
# `_process_job` looks the runner up here instead of walking an if/elif
# chain, so adding a job type means adding one row to this table (plus the
# QUEUES/*_JOBS lists and worker routing, which are unrelated concerns).
JOB_RUNNERS = {
    'transcribe': '_run_audio_job',
    'reprocess_transcription': '_run_audio_job',
    'summarize': '_run_summarization',
    'reprocess_summary': '_run_reprocess_summary',
    'stitch': '_run_stitch',
    'ingest_upload': '_run_ingest_upload',
    'merge': '_run_merge',
    'translate_transcription': '_run_translation',
    'index_chunks': '_run_index_chunks',
    'convert': '_run_convert',
    'trim': '_run_trim',
    'meeting_bot_fetch': '_run_meeting_bot_fetch',
}

# The summary that follows a transcript runs as a 'summarize' job with these
# params on the summary workers (D#663), not inside the transcription job.
# The recording stays SUMMARIZING, with its transcript readable, until that
# job ends it: COMPLETED, then the notices of the transcription
# (recording.transcription.completed, the completion email). A failure of
# that summary leaves the recording COMPLETED with its transcript.
AUTO_SUMMARY_PARAMS = {'after_transcription': True}


class _SummaryQueued:
    """What a transcription returns when it handed the summary to a job."""

    def __repr__(self):
        return 'SUMMARY_QUEUED'


SUMMARY_QUEUED = _SummaryQueued()


def is_auto_summary(job_type, params):
    """Whether a job is the summary that follows a transcript (D#663)."""
    return job_type == 'summarize' and isinstance(params, dict) and bool(params.get('after_transcription'))


# Jobs that run beside a recording's processing: they leave recording.status
# alone and send no webhooks or emails.
# A trim (#660) is one: its failure must not mark a finished recording FAILED.
BACKGROUND_JOBS = ('translate_transcription', 'index_chunks', 'trim')


# What a commit raises when the job's row or its recording was deleted by
# another session after this one loaded it (#681).
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
_ROW_GONE = (StaleDataError, ObjectDeletedError)


class StitchTargetMismatch(Exception):
    """A stitch job's session belongs to another recording (#596).

    The job fails without a retry and without touching the recording row:
    marking that row FAILED could hit another user's recording (#505).
    """


class SlicedUploadTargetMismatch(Exception):
    """A deferred sliced-upload job's session belongs to another recording.

    Same rule as :class:`StitchTargetMismatch`: the job fails without a
    retry and without touching the recording row, which is not its own.
    """


class SlicedUploadIngestDeferred(Exception):
    """A deferred sliced upload could not start yet; its rows stay pending.

    ``POST /upload/cancel``'s claim belongs to one copy of an upload and
    goes stale after a while. A worker that died inside that window leaves
    the claim behind, and a later job naming the same upload gets
    ``upload_in_progress``. That is not a failure of the file, so neither
    the session nor the placeholder is failed: the job ends and a later
    replay or cleanup re-enqueue starts a fresh attempt once the claim has
    gone stale.
    """


def job_progress_writer(job_id, kind='chunks'):
    """A callback that stores ``(done, total)`` on a running job.

    The writes go through the job's control (src/services/job_control.py):
    on a connection of their own, committed at once, and at most one per
    PROGRESS_WRITE_INTERVAL, so the queue poll sees the progress while the
    job's own session is still open and a fast loop costs no extra commits.
    A failed write is logged and ignored: progress is display only and must
    never fail the job. ``kind`` is the unit: 'chunks' or 'fraction'.
    """
    from src.services import job_control

    control = job_control.current()
    if control.job_id != job_id:
        control = job_control.JobControl(job_id)

    def write(done, total):
        control.report(done, total, kind)

    return write


def is_background(job_type: str) -> bool:
    """Whether ``job_type`` runs beside a recording's processing.

    Background jobs (translation, Inquire chunks) leave the recording's
    status untouched and send no webhooks or emails. Centralising this
    predicate keeps the "is this a background job" decision in one place
    instead of scattered ``in``/``not in`` membership checks.
    """
    return job_type in BACKGROUND_JOBS


def queue_name_for(job_type: str) -> str:
    """Name of the queue whose workers run this job type."""
    for name, job_types in QUEUES.items():
        if job_type in job_types:
            return name
    return 'transcription'


def jobs_for_queue(queue_name: str) -> list:
    """A copy of the job types that run on the named queue.

    Raises KeyError for an unknown queue name.
    """
    return list(QUEUES[queue_name])


def _fair_order(rows, last_started):
    """Arrange queued jobs by user turns.

    ``rows`` holds ``(job_id, user_id)`` pairs in created_at, id order and
    ``last_started`` maps a user id to the latest start of its job of these
    types. Returns the job ids in the order workers claim them.
    """
    waiting = {}
    for job_id, user_id in rows:
        waiting.setdefault(user_id, []).append(job_id)
    if not waiting:
        return []

    # (round, last start, place in line): a user moves to the next round
    # after each job handed out below.
    keys = {
        uid: (0, last_started.get(uid) or datetime.min, place)
        for place, uid in enumerate(waiting)
    }
    total = sum(len(ids) for ids in waiting.values())
    order = []
    for round_number in range(1, total + 1):
        uid = min((u for u in waiting if waiting[u]), key=keys.get)
        order.append(waiting[uid].pop(0))
        keys[uid] = (round_number, datetime.min, keys[uid][2])
    return order


class FairJobQueue:
    """
    A database-backed job queue with fair scheduling across users.

    Uses separate queues for transcription and summary jobs to prevent
    slow transcription jobs from blocking fast summary jobs.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        """Singleton pattern to ensure only one queue exists."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        """Initialize the job queue."""
        if self._initialized:
            return

        self._transcription_workers = []
        self._summary_workers = []
        self._index_workers = []
        self._convert_workers = []
        self._running = False
        self._app = None
        # Lock for claiming jobs (SQLite doesn't support row-level locking)
        self._claim_lock = threading.Lock()
        # Serialise the check-then-insert in enqueue(). The active-job unique
        # index is the cross-process guarantee; this lock keeps same-process
        # callers from racing into it in the first place.
        self._enqueue_lock = threading.Lock()
        # Whether this process won the queue-owner election (see src/config/startup.py)
        self._is_owner = False
        self._initialized = True

        logger.info(f"FairJobQueue initialized: {TRANSCRIPTION_WORKERS} transcription workers, {SUMMARY_WORKERS} summary workers")

    def init_app(self, app):
        """Initialize with Flask app for context management."""
        self._app = app

    @contextmanager
    def _app_context(self, reuse=False):
        """Get application context for database operations.

        reuse=True keeps the application context of the caller when it is
        one of this app, so a lookup made during a request reads through the
        session of the request. Flask-SQLAlchemy keeps one session per
        application context: a new context took a second pooled connection
        while the request held its own, and the status route made three such
        lookups per poll (#667). Only lookups reuse it; the methods that
        commit or roll back keep a session of their own, so they never end
        the caller's transaction.
        """
        if self._app:
            if reuse and self._in_own_app_context():
                yield
                return
            with self._app.app_context():
                yield
        else:
            yield

    def _in_own_app_context(self):
        from flask import current_app, has_app_context
        return has_app_context() and current_app._get_current_object() is self._app

    def mark_as_owner(self):
        """Mark this process as the elected owner of the queue."""
        self._is_owner = True

    def wake_workers(self):
        """Wake idle workers in this process; other processes poll."""
        _wakeable_sleep.wake()

    def start(self):
        """Start the worker threads for both queues."""
        if self._running:
            return

        # Only the elected owner runs workers; this also covers the auto-start in enqueue()
        if not self._is_owner:
            logger.debug(
                "Not the job queue owner; no worker threads started in this process"
            )
            return

        self._running = True

        # Start transcription workers
        for i in range(TRANSCRIPTION_WORKERS):
            worker = threading.Thread(
                target=self._worker_loop,
                args=(TRANSCRIPTION_JOBS, 'transcription'),
                name=f"TranscriptionWorker-{i}",
                daemon=True
            )
            worker.start()
            self._transcription_workers.append(worker)

        # Start summary workers
        for i in range(SUMMARY_WORKERS):
            worker = threading.Thread(
                target=self._worker_loop,
                args=(SUMMARY_JOBS, 'summary'),
                name=f"SummaryWorker-{i}",
                daemon=True
            )
            worker.start()
            self._summary_workers.append(worker)

        for i in range(INDEX_WORKERS):
            worker = threading.Thread(
                target=self._worker_loop,
                args=(INDEX_JOBS, 'index'),
                name=f"IndexWorker-{i}",
                daemon=True
            )
            worker.start()
            self._index_workers.append(worker)

        for i in range(CONVERT_WORKERS):
            worker = threading.Thread(
                target=self._worker_loop,
                args=(CONVERT_JOBS, 'convert'),
                name=f"ConvertWorker-{i}",
                daemon=True
            )
            worker.start()
            self._convert_workers.append(worker)

        logger.info(f"Started {TRANSCRIPTION_WORKERS} transcription workers, {SUMMARY_WORKERS} summary workers, "
                    f"{INDEX_WORKERS} index workers and {CONVERT_WORKERS} convert workers")

    def stop(self):
        """Stop the worker threads gracefully."""
        self._running = False
        _wakeable_sleep.wake()
        # Every pool: the index and convert workers were left running, and a
        # start() after this stop() added a second set of them.
        pools = (self._transcription_workers, self._summary_workers,
                 self._index_workers, self._convert_workers)
        for pool in pools:
            for worker in pool:
                worker.join(timeout=5)
        for pool in pools:
            pool.clear()
        logger.info("Job queue workers stopped")

    def _worker_loop(self, job_types: List[str], queue_name: str):
        """Main worker loop that processes jobs of specific types."""
        while self._running:
            try:
                _wakeable_sleep.mark()
                job = self._claim_next_job(job_types, queue_name)
                if job:
                    self._process_job(job)
                else:
                    # No jobs available, sleep until enqueue wakes us or the
                    # fallback poll interval passes
                    _wakeable_sleep.sleep(POLL_INTERVAL)
            except BaseException as e:
                # JobCanceled is a BaseException and is handled inside
                # _process_job; one that still arrives here must not end
                # the worker thread.
                if not isinstance(e, Exception) and type(e).__name__ != 'JobCanceled':
                    raise
                logger.error(f"{queue_name.capitalize()} worker error: {e}", exc_info=True)
                _wakeable_sleep.mark()
                _wakeable_sleep.sleep(POLL_INTERVAL)

    def _claim_next_job(self, job_types: List[str], queue_name: str):
        """
        Claim the next job of specified types, with users taking turns.

        Args:
            job_types: List of job types this worker handles
            queue_name: Name of the queue ('transcription' or 'summary')

        Returns the claimed job or None if no jobs available.
        """
        # Use lock to prevent race conditions (SQLite doesn't support row-level locking)
        with self._claim_lock:
            with self._app_context():
                from src.database import db
                from src.models import ProcessingJob

                try:
                    from sqlalchemy import update, or_
                    from sqlalchemy.orm.attributes import set_committed_value

                    # A job waiting out its retry delay keeps its place in
                    # line, but the next one is claimed meanwhile (#756).
                    now = datetime.utcnow()
                    claimable = ProcessingJob.query.filter(
                        ProcessingJob.status == 'queued',
                        ProcessingJob.job_type.in_(job_types),
                        or_(ProcessingJob.retry_after_at.is_(None),
                            ProcessingJob.retry_after_at <= now),
                    ).exists()
                    if not db.session.query(claimable).scalar():
                        return None

                    candidate_job = next(
                        (job for job in self.turn_order(job_types)
                         if job.retry_after_at is None or job.retry_after_at <= now), None)

                    if candidate_job:
                        # Atomically claim the job - only succeeds if status is still 'queued'
                        # This prevents race conditions when multiple workers try to claim the same job
                        claim_time = datetime.utcnow()
                        result = db.session.execute(
                            update(ProcessingJob)
                            .where(
                                ProcessingJob.id == candidate_job.id,
                                ProcessingJob.status == 'queued'  # Critical: only claim if still queued
                            )
                            # A retried job reports its progress from 0 again.
                            .values(status='processing', started_at=claim_time, retry_after_at=None,
                                    progress_done=None, progress_total=None,
                                    progress_kind=None, stage=None, stage_detail=None)
                        )

                        if result.rowcount == 0:
                            # Job was already claimed by another worker - this is expected with multiple workers
                            logger.debug(f"[{queue_name.upper()}] Job {candidate_job.id} already claimed by another worker")
                            db.session.rollback()
                            return None

                        # Keep the candidate in memory in step with the
                        # UPDATE. A full refresh would read the row again,
                        # including the columns turn_order() left unloaded.
                        set_committed_value(candidate_job, 'status', 'processing')
                        set_committed_value(candidate_job, 'started_at', claim_time)
                        set_committed_value(candidate_job, 'retry_after_at', None)
                        set_committed_value(candidate_job, 'progress_done', None)
                        set_committed_value(candidate_job, 'progress_total', None)
                        set_committed_value(candidate_job, 'progress_kind', None)
                        set_committed_value(candidate_job, 'stage', None)
                        set_committed_value(candidate_job, 'stage_detail', None)
                        # The worker needs params, which turn_order() omits
                        # from its selection; load that one column now while
                        # the session is still open. restore_state is only
                        # read after a fresh load and stays unloaded here.
                        candidate_job.params

                        # Also update Recording.status to reflect active processing
                        from src.models import Recording
                        recording = db.session.get(Recording, candidate_job.recording_id)
                        # A conversion leaves the recording QUEUED: its
                        # transcription is queued next, and the status should
                        # not go from PROCESSING back to QUEUED (#543).
                        if (recording and recording.status == 'QUEUED'
                                and candidate_job.job_type not in CONVERT_JOBS):
                            recording.status = 'PROCESSING'

                        # Keep the claimed object's loaded values after the
                        # commit instead of refreshing it from the database.
                        session = db.session()
                        expire_on_commit = session.expire_on_commit
                        session.expire_on_commit = False
                        try:
                            session.commit()
                        finally:
                            session.expire_on_commit = expire_on_commit

                        wait_time = (claim_time - candidate_job.created_at).total_seconds()
                        logger.info(f"[{queue_name.upper()}] Claimed job {candidate_job.id} (type={candidate_job.job_type}) for user {candidate_job.user_id}, recording {candidate_job.recording_id} (waited {wait_time:.1f}s)")
                        return candidate_job

                    return None

                except Exception as e:
                    logger.error(f"Error claiming {queue_name} job: {e}", exc_info=True)
                    db.session.rollback()
                    return None

    def turn_order(self, job_types: List[str]):
        """The queued jobs of these types, in the order workers will claim them.

        Users take turns, one job each: the user whose last job of these types
        started longest ago goes next, and a user without one goes first. Ties
        keep the order of each user's oldest queued job, and each user's jobs
        run oldest first. The last start comes from the jobs table, so every
        process computes the same order and a restart keeps it.
        """
        from src.database import db
        from src.models import ProcessingJob
        from sqlalchemy.orm import load_only

        # Leave out the large payload columns: ordering and claiming only
        # need the job's identity, type, owner, timestamps and retry time.
        columns = [
            getattr(ProcessingJob, column.name)
            for column in ProcessingJob.__table__.columns
            if column.name not in ('params', 'restore_state')
        ]
        queued = ProcessingJob.query.options(load_only(*columns)).filter(
            ProcessingJob.status == 'queued',
            ProcessingJob.job_type.in_(job_types)
        ).order_by(ProcessingJob.created_at, ProcessingJob.id).all()
        if not queued:
            return []

        last_started = dict(db.session.query(
            ProcessingJob.user_id, db.func.max(ProcessingJob.started_at)
        ).filter(
            ProcessingJob.user_id.in_(list({job.user_id for job in queued})),
            ProcessingJob.job_type.in_(job_types),
            ProcessingJob.started_at.isnot(None)
        ).group_by(ProcessingJob.user_id).all())

        by_id = {job.id: job for job in queued}
        order = _fair_order(((job.id, job.user_id) for job in queued), last_started)
        return [by_id[job_id] for job_id in order]

    def turn_order_ids(self, job_types: List[str]) -> List[int]:
        """The ids of the queued jobs of these types, in turn order.

        Same order as turn_order() without loading ORM rows, for callers
        that only place jobs in line.
        """
        from src.database import db
        from src.models import ProcessingJob

        rows = db.session.query(
            ProcessingJob.id, ProcessingJob.user_id
        ).filter(
            ProcessingJob.status == 'queued',
            ProcessingJob.job_type.in_(job_types)
        ).order_by(ProcessingJob.created_at, ProcessingJob.id).all()
        if not rows:
            return []

        waiting = {user_id for _, user_id in rows}
        last_started = dict(db.session.query(
            ProcessingJob.user_id, db.func.max(ProcessingJob.started_at)
        ).filter(
            ProcessingJob.user_id.in_(list(waiting)),
            ProcessingJob.job_type.in_(job_types),
            ProcessingJob.started_at.isnot(None)
        ).group_by(ProcessingJob.user_id).all())
        return _fair_order(((job_id, user_id) for job_id, user_id in rows), last_started)

    def queue_snapshot(self, queue_names) -> Dict[str, Dict[str, Any]]:
        """The waiting order and running count of several queues in two queries.

        For each queue: ``order`` holds the ids of its queued jobs in turn
        order, and ``processing`` the number of its running jobs. The order is
        the same as turn_order(jobs_for_queue(name)), computed from projected
        columns for all named queues at once.
        """
        from src.database import db
        from src.models import ProcessingJob

        requested = set(queue_names)
        names = [name for name in QUEUES if name in requested]
        if not names:
            return {}

        type_to_queue = {}
        for name in names:
            for job_type in QUEUES[name]:
                type_to_queue.setdefault(job_type, name)
        job_types = list(type_to_queue)
        queued_rows = {name: [] for name in names}
        waiting_users = {name: set() for name in names}
        processing = {name: 0 for name in names}

        rows = db.session.query(
            ProcessingJob.id, ProcessingJob.user_id, ProcessingJob.created_at,
            ProcessingJob.status, ProcessingJob.job_type,
        ).filter(
            ProcessingJob.status.in_(['queued', 'processing']),
            ProcessingJob.job_type.in_(job_types),
        ).order_by(ProcessingJob.created_at, ProcessingJob.id).all()
        for job_id, user_id, _created_at, status, job_type in rows:
            name = type_to_queue.get(job_type)
            if name is None:
                continue
            if status == 'queued':
                queued_rows[name].append((job_id, user_id))
                waiting_users[name].add(user_id)
            elif status == 'processing':
                processing[name] += 1

        last_started_by_queue = {name: {} for name in names}
        waiting = set().union(*waiting_users.values()) if waiting_users else set()
        if waiting:
            rows = db.session.query(
                ProcessingJob.user_id, ProcessingJob.job_type,
                db.func.max(ProcessingJob.started_at),
            ).filter(
                ProcessingJob.user_id.in_(waiting),
                ProcessingJob.job_type.in_(job_types),
                ProcessingJob.started_at.isnot(None),
            ).group_by(ProcessingJob.user_id, ProcessingJob.job_type).all()
            for user_id, job_type, started_at in rows:
                name = type_to_queue.get(job_type)
                if name is None or user_id not in waiting_users[name]:
                    continue
                previous = last_started_by_queue[name].get(user_id)
                if previous is None or started_at > previous:
                    last_started_by_queue[name][user_id] = started_at

        return {
            name: {
                'order': _fair_order(queued_rows[name], last_started_by_queue[name]),
                'processing': processing[name],
            }
            for name in names
        }

    def is_background(self, job_type: str) -> bool:
        """Whether ``job_type`` is a background job (see module helper)."""
        return is_background(job_type)

    def jobs_for_queue(self, queue_name: str) -> list:
        """Job types that run on the named queue (see module helper)."""
        return jobs_for_queue(queue_name)

    def _is_permanent_error(self, error_str: str) -> bool:
        """Delegate to src.services.error_classification.is_permanent_error.

        Kept as a method for backwards compatibility with callers and tests
        that invoke job_queue._is_permanent_error directly.
        """
        return is_permanent_error(error_str)

    def _process_job(self, job):
        """Process a single job by dispatching to the appropriate task function.

        The job's control is bound to this thread while it runs, so the code
        of the job reports progress and sees a cancel without extra
        arguments (src/services/job_control.py).
        """
        from src.services import job_control

        from src.utils.log_filters import recording_scope

        control = job_control.JobControl(job.id, created_at=job.created_at)
        # Every file label of the job ends with the id of its recording (#620).
        with job_control.running(control), recording_scope(job.recording_id):
            self._run_claimed_job(job, control)

    def _run_claimed_job(self, job, control):
        from src.services import job_control

        job_id = job.id
        job_type = job.job_type
        recording_id = job.recording_id
        params_str = job.params
        is_new_upload = job.is_new_upload
        # The id alone does not name this job: SQLite gives a new job the id
        # of a deleted row that held the highest id (#675).
        job_created_at = job.created_at

        def own_job():
            return self._own_job(job_id, recording_id, job_created_at)

        with self._app_context():
            from src.database import db
            from src.models import Recording

            loaded_created_at = None
            try:
                # Parse job parameters
                params = json.loads(params_str) if params_str else {}

                # Re-fetch the job in this session context to ensure it's attached
                job = own_job()
                if not job:
                    logger.error(f"Job {job_id} not found when trying to process")
                    return

                # Get recording
                recording = db.session.get(Recording, recording_id)
                if not recording:
                    raise ValueError(f"Recording {recording_id} not found")
                # Tells this recording from a later upload that received its
                # id after a delete (SQLite reuses the highest id, #597).
                loaded_created_at = recording.created_at

                # Webhook fan-out for "started" events (#275) is now
                # emitted INSIDE each job handler after the
                # file-existence and recording-validity checks, so
                # subscribers don't see misleading started→failed
                # sequences when the audio file is missing on disk.
                # (Previously fired here, immediately after claim.)

                # Dispatch based on job type (registry lookup).
                runner_name = JOB_RUNNERS.get(job_type)
                if runner_name is None:
                    raise ValueError(f"Unknown job type: {job_type}")
                # The user who asked may have lost the access to the recording
                # while the job waited. It ends as a canceled job does: the
                # recording gets back what the request had cleared.
                from src.services.job_actions import may_run
                if not may_run(job, recording):
                    logger.info(f"Job {job_id} ({job_type}): user {job.user_id} may no longer reprocess "
                                f"recording {recording_id}; job dropped")
                    self._finish_canceled(job_id, recording_id, loaded_created_at, job_created_at)
                    return
                # A cancel that arrived between the claim and this point.
                control.check_cancel()
                from src.services.version_history import job_of
                asker = params.get('asked_by') or params.get('user_id') or job.user_id
                with job_of(asker, keep_summary=not params.get('after_trim')):
                    runner_outcome = getattr(self, runner_name)(job, recording, params, job_type=job_type)

                # Mark as completed - re-fetch to ensure we have latest state
                job = own_job()
                if job is None:
                    # Deleting a recording deletes its jobs: the id may now
                    # be a new upload's, or a new job's (#675), so nothing
                    # is reported and no row is written (#597).
                    logger.info(f"Job {job_id} was removed with its recording while it ran; no notices sent")
                    return
                job.status = 'completed'
                job.completed_at = datetime.utcnow()
                # The error of an earlier attempt is not this job's outcome.
                job.error_message = None
                # A cancel that arrived after the last safe point came too
                # late: the job is complete. The state kept for a cancel is
                # a copy of the old transcript and is not kept any longer.
                job.cancel_requested_at = None
                job.restore_state = None
                # Normally cleared by the connector with the result; a task
                # still saved here belongs to an attempt that was abandoned.
                self._release_remote_task(job)
                db.session.commit()
                logger.info(f"Job {job_id} completed successfully")

                # Webhook fan-out (#275). One emit per job-type completion;
                # subscribers map these to user-visible lifecycle events.
                # Best-effort: if the webhook subsystem throws, the job is
                # still marked completed. Background jobs (translation,
                # Inquire chunks) send no webhooks or emails.
                terminal_error = None
                if not is_background(job_type):
                    try:
                        terminal_error = self._terminal_failure_error(job_type, recording_id, runner_outcome)
                    except Exception as e:
                        logger.warning(f"Outcome check on job {job_id} failed: {e}")

                if terminal_error:
                    # The transcription ended FAILED without raising: it
                    # returned no text (#406) or the transcription budget
                    # was used up. The job ran to its end, so the notices
                    # are those of a failed transcription, sent once (#595
                    # left both silent).
                    self._emit_failure_notices(job_type, recording_id, terminal_error, job_id)
                elif runner_outcome is SUMMARY_QUEUED:
                    # The summary job ends the processing and sends the
                    # notices of the transcription (D#663).
                    try:
                        self._settle_handed_off(recording_id)
                    except Exception as e:
                        logger.warning(f"Check of the summary job after job {job_id} failed: {describe_error(e)}")
                elif not is_background(job_type):
                    self._emit_completion_notices(
                        'transcribe' if is_auto_summary(job_type, params) else job_type, recording_id, job_id)

            except job_control.JobCanceled:
                # The owner canceled the job and its code stopped at a safe
                # point. Not a failure: no retry, no webhook, no email.
                self._finish_canceled(job_id, recording_id, loaded_created_at, job_created_at)

            except Exception as e:
                error_str = str(e)
                # A failed flush (for example on a recording deleted while
                # the job ran) leaves the session unusable until it is rolled
                # back; without this every query below raised
                # PendingRollbackError (#432).
                try:
                    db.session.rollback()
                except Exception:
                    pass

                from src.tasks.processing import RecordingDeletedDuringJob
                current = db.session.get(Recording, recording_id)
                if (current is None or isinstance(e, RecordingDeletedDuringJob)
                        or (loaded_created_at is not None and current.created_at != loaded_created_at)):
                    # Deleted while the job ran, or the id now belongs to a
                    # new upload (#597): nothing to retry or report, and the
                    # row with this id is not this job's to write. The job
                    # goes too, so it is not claimed again (#625).
                    logger.info(f"Job {job_id}: recording {recording_id} was deleted while the job ran; job dropped")
                    job = own_job()
                    if job:
                        self._release_remote_task(job)
                        db.session.delete(job)
                        db.session.commit()
                    return

                if control.cancel_requested() or control.access_ended():
                    # The job failed while a cancel was waiting for its next
                    # safe point: the cancel decides, and no failure is reported.
                    # Nor is it stored on a recording that the user of the job
                    # may no longer change.
                    self._finish_canceled(job_id, recording_id, loaded_created_at, job_created_at)
                    return

                from src.services.meeting_bots.service import MeetingBotTargetMismatch
                if isinstance(e, (StitchTargetMismatch, SlicedUploadTargetMismatch,
                                  SlicedUploadIngestDeferred, MeetingBotTargetMismatch)):
                    # The same session and recording would mismatch again, or
                    # another copy of the upload still holds its claim, so no
                    # retry now; the recording and session rows are left as
                    # they are for a later replay or cleanup attempt (#596).
                    try:
                        job = own_job()
                        if job:
                            job.status = 'failed'
                            job.error_message = error_str
                            job.completed_at = datetime.utcnow()
                            db.session.commit()
                    except _ROW_GONE:
                        self._row_gone_while_storing(job_id, recording_id)
                        return
                    logger.error(f"Job {job_id} failed: {error_str}")
                    return

                # The error text of a provider can quote the transcript, the
                # prompt or the filename: metadata at ERROR, the text and the
                # traceback at DEBUG.
                log_failure(logger, logging.ERROR, f"Job {job_id} ({job_type}) for recording {recording_id} failed",
                            e, traceback=True)

                # Check if this is a permanent error that shouldn't be retried
                is_permanent_error = getattr(e, 'permanent', False) or self._is_permanent_error(error_str)

                # From here on error_str is what is stored, shown, and sent by
                # webhook and email: the provider's short message, without
                # what it repeats of the request (src/utils/error_text.py).
                try:
                    _params = params if isinstance(locals().get('params'), dict) else {}
                    error_str = user_error_text(
                        e, current,
                        extra_sources=[v for v in (_params.get('hotwords'), _params.get('initial_prompt'),
                                                   _params.get('custom_prompt')) if isinstance(v, str)],
                        limit=1000)
                except Exception as scrub_error:
                    logger.warning(f"Job {job_id}: error text could not be shortened: {describe_error(scrub_error)}")
                    error_str = f"{type(e).__name__} (the error text is in the log at DEBUG)"

                # Re-fetch job to update it. The recording can be deleted
                # while this runs, and its jobs with it: the commit then
                # finds no row to update (#681).
                notify_failure = False
                auto_summary = is_auto_summary(job_type, params if isinstance(locals().get('params'), dict) else {})
                try:
                    job = own_job()
                    if job:
                        job.error_message = error_str
                        job.retry_count += 1

                        # Only retry if: not a permanent error AND under retry limit
                        if not is_permanent_error and job.retry_count < MAX_RETRIES:
                            # Re-queue for retry
                            job.status = 'queued'
                            job.started_at = None
                            delay = retry_delay_seconds(job.retry_count, getattr(e, 'retry_after', None))
                            job.retry_after_at = datetime.utcnow() + timedelta(seconds=delay)
                            logger.info(f"Job {job_id} re-queued for retry ({job.retry_count}/{MAX_RETRIES}) in {delay}s")
                            if isinstance(e, SummaryStepFailed):
                                # The summary step set FAILED before the queue
                                # decided to retry; the summary is still pending.
                                recording = db.session.get(Recording, recording_id)
                                if recording:
                                    recording.status = 'SUMMARIZING'
                        else:
                            job.status = 'failed'
                            job.completed_at = datetime.utcnow()
                            job.restore_state = None
                            # No attempt is left to poll a job still saved from
                            # this one, so it is removed from the ASR service.
                            self._release_remote_task(job)
                            recording = db.session.get(Recording, recording_id)

                            if is_permanent_error:
                                logger.info(f"Job {job_id} failed with permanent error (no retry): {describe_error(e)}")

                            # Always keep recordings with FAILED status so users can see the error
                            # and reprocess later (e.g., when ASR server recovers)
                            if recording and not is_background(job_type):
                                # A failed run drops the summary an edit deferred.
                                from src.services.reprocessing import clear_deferred_follow_up_summary
                                clear_deferred_follow_up_summary(recording)
                                # Keep the recording with FAILED status so user can see the error and fix settings.
                                # The summary after a transcript leaves it
                                # COMPLETED with the transcript; finished
                                # below, after this commit (D#663).
                                from src.services.recording_outcome import mark_completed, mark_failed
                                if auto_summary:
                                    # The summary's error stays visible (#583).
                                    mark_completed(recording, keep_error=True)
                                # Format the error for nice display. A failed summary
                                # job keeps the transcript and shows the error as the
                                # summary; it used to overwrite a good transcript (#412).
                                from src.utils.error_formatting import format_error_for_storage
                                if isinstance(e, SummaryStepFailed):
                                    # The summary step stored its own error text
                                    # and error_message (#583); keep them.
                                    if e.stored_summary:
                                        recording.summary = e.stored_summary
                                        recording.clear_summary_prompt_used()
                                elif job_type in ('summarize', 'reprocess_summary'):
                                    recording.summary = format_error_for_storage(error_str)
                                    recording.clear_summary_prompt_used()
                                else:
                                    recording.transcription = format_error_for_storage(error_str)
                                # The v1 API reports error_message for FAILED
                                # recordings; this path never set it (#583).
                                # A failed summary step stored its own
                                # message, which is kept.
                                message = (recording.error_message or error_str
                                           if isinstance(e, SummaryStepFailed) else error_str)
                                if not auto_summary:
                                    mark_failed(recording, message)
                                elif not isinstance(e, SummaryStepFailed):
                                    from src.utils.error_formatting import sanitize_error_message
                                    recording.error_message = sanitize_error_message(error_str)

                            if is_permanent_error:
                                logger.error(f"Job {job_id} failed permanently (non-retryable error)")
                            else:
                                logger.error(f"Job {job_id} failed permanently after {MAX_RETRIES} retries")

                            # Webhook fan-out for permanent failure (#275), sent
                            # once the failure is stored. The retryable-failure
                            # case does not emit because the subscriber will
                            # see the eventual success or permanent failure
                            # that follows the retry loop. Background jobs send
                            # no webhooks or emails.
                            notify_failure = not is_background(job_type)

                        db.session.commit()
                except _ROW_GONE:
                    self._row_gone_while_storing(job_id, recording_id)
                    return

                if notify_failure and auto_summary:
                    self._finish_auto_summary(recording_id)

                if notify_failure:
                    self._emit_failure_notices(job_type, recording_id, error_str, job_id)
                    if auto_summary:
                        # The transcript is ready and the recording COMPLETED.
                        self._emit_completion_notices('transcribe', recording_id, job_id)


    def _emit_failure_notices(self, job_type, recording_id, error, job_id):
        """Everything that tells about a failed job: the webhook and the
        email. Best-effort; the one place both failure paths (raised and
        terminal) send them. The processing queue shows the failure in the
        app, so it has no in-app notice."""
        for name, emit in (('Webhook', self._emit_failure_webhook),
                           ('Email', self._emit_failure_email)):
            try:
                emit(job_type, recording_id, error)
            except Exception as e:
                logger.warning(f"{name} for the failure of job {job_id} failed: {e}")

    def _emit_completion_notices(self, job_type, recording_id, job_id):
        """The completion webhook and email of a job; best-effort."""
        try:
            self._emit_completion_webhook(job_type, recording_id)
        except Exception as e:
            logger.warning(f"Webhook emit on job {job_id} completion failed: {e}")
        try:
            self._emit_completion_email(job_type, recording_id)
        except Exception as e:
            logger.warning(f"Completion email for job {job_id} failed: {e}")

    @staticmethod
    def _finish_auto_summary(recording_id):
        """The steps after COMPLETED for a recording whose summary failed (D#663).

        Events come from the transcript alone, as with auto-summary off.
        Best-effort: the recording is COMPLETED already. The summary's error
        message is kept (#583).
        """
        from src.database import db
        try:
            from src.tasks.processing import finish_processing
            finish_processing(recording_id, keep_error=True)
        except Exception as e:
            logger.error(f"Steps after the failed summary of recording {recording_id} failed "
                         f"(recording stays COMPLETED): {describe_error(e)}")
            try:
                db.session.rollback()
            except Exception:
                pass

    @staticmethod
    def _settle_handed_off(recording_id):
        """Finish a recording handed to a summary job that is gone already.

        A cancel of the transcription that came after its last safe point
        removes the summary job it had queued; the recording would stay
        SUMMARIZING. The jobs are read before the recording: a summary job
        that ended has finished the recording by then.
        """
        from src.database import db
        from src.models import ProcessingJob, Recording

        db.session.expire_all()
        active = ProcessingJob.query.filter(
            ProcessingJob.recording_id == recording_id,
            ProcessingJob.job_type.in_(['summarize', 'reprocess_summary']),
            ProcessingJob.status.in_(['queued', 'processing'])
        ).first()
        if active is not None:
            return
        recording = db.session.get(Recording, recording_id)
        if recording is None or recording.status != 'SUMMARIZING':
            return
        logger.info(f"The summary job of recording {recording_id} was removed; recording finished without it")
        from src.tasks.processing import finish_processing
        finish_processing(recording_id, extract_events=False)

    @staticmethod
    def _row_gone_while_storing(job_id, recording_id):
        """The job's row or its recording was deleted before the outcome was stored (#681)."""
        from src.database import db
        try:
            db.session.rollback()
        except Exception:
            pass
        logger.info(f"Job {job_id}: recording {recording_id} or its job was deleted while the job's "
                    f"outcome was stored; nothing more is stored or sent")

    @staticmethod
    def _own_job(job_id, recording_id, created_at):
        """The row of a claimed job, read fresh; None when it is gone.

        Also None when the id now names another job: deleting a recording
        deletes its jobs, and SQLite gives the next new job the id of a
        deleted row that held the highest id (#675). A stale worker must not
        complete, retry or delete that job. The recording and the creation
        time read at the claim tell the two apart.
        """
        from src.database import db
        from src.models import ProcessingJob

        job = db.session.get(ProcessingJob, job_id, populate_existing=True)
        if job is None:
            return None
        if job.recording_id != recording_id or (created_at is not None and job.created_at != created_at):
            logger.info(f"Job {job_id} was removed while it ran and its id now names another job; "
                        f"that job is left alone")
            return None
        return job

    @staticmethod
    def _finish_canceled(job_id, recording_id, loaded_created_at=None, job_created_at=None):
        """Remove a canceled job and settle its recording (src/services/job_cancel.py)."""
        try:
            from src.services.job_cancel import finish_canceled_job
            finish_canceled_job(job_id, recording_id, loaded_created_at, job_created_at=job_created_at)
        except Exception as e:
            logger.error(f"Could not finish the cancel of job {job_id}: {describe_error(e)}", exc_info=True)
            try:
                from src.database import db
                db.session.rollback()
            except Exception:
                pass

    @staticmethod
    def _release_remote_task(job):
        """Best-effort removal of the ASR service job saved on a job that has ended."""
        if not job.provider_task:
            return
        try:
            from src.services.transcription.provider_tasks import release_remote_task
            release_remote_task(job)
        except Exception as e:
            logger.warning(f"Removing the ASR service job of job {job.id} failed: {e}")

    def _run_audio_job(self, job, recording, params, job_type='transcribe'):
        """Run a transcription (fresh or reprocess) task. Status updates handled by task function.

        Returns the error message of a failure without retry (an empty
        transcript, an exhausted transcription budget), else None.
        """
        from src.tasks.processing import transcribe_audio_task, transcript_is_stored, finish_stored_transcript
        from flask import current_app
        from src.services.storage import get_storage_service

        # An earlier attempt of this upload's transcription stored the
        # transcript, and a later step of the queue failed (the completion
        # commit, #721). The transcript is kept: no second ASR run, and the
        # audio is not fetched again. A reprocess is another job type and
        # always runs ASR.
        if job_type == 'transcribe' and job.is_new_upload and transcript_is_stored(recording):
            logger.info(f"Job {job.id}: recording {recording.id} has its transcript already; "
                        f"finishing without a second transcription")
            return finish_stored_transcript(recording.id)

        storage = get_storage_service()
        audio_path = (recording.audio_path or '').strip()
        label = 'transcription' if job_type == 'transcribe' else 'reprocess transcription'
        if not audio_path:
            logger.error(f"Cannot run {label} job for recording {recording.id}: missing audio_path")
            raise ValueError(f"Missing audio_path for recording {recording.id}")
        with storage.materialize(audio_path) as materialized:
            filepath = materialized.local_path
            filename_for_asr = recording.original_filename or os.path.basename(filepath)

            # Hand the transcription the upload probe's facts only when they
            # still describe this file (fingerprint match). Anything else —
            # an older job row, a reprocess, a replaced file — leaves the
            # job probing the file itself, as it always has.
            probe_facts = None
            codec_info = params.get('codec_info')
            if (params.get('probe_size') is not None and isinstance(codec_info, dict)
                    and {'audio_codec', 'duration', 'has_video'} <= set(codec_info)):
                from src.utils.ffprobe import probe_stat_matches
                if probe_stat_matches(
                        (params.get('probe_size'), params.get('probe_mtime_ns')),
                        filepath, local_copy=not materialized.cleanup_required):
                    probe_facts = {
                        'codec_info': codec_info,
                        'probe_size': params.get('probe_size'),
                        'probe_mtime_ns': params.get('probe_mtime_ns'),
                        'local_copy': not materialized.cleanup_required,
                    }
                    if params.get('duration') is not None:
                        probe_facts['duration'] = params['duration']
                    if params.get('mp3_duration_is_estimated') is not None:
                        probe_facts['mp3_duration_is_estimated'] = bool(
                            params.get('mp3_duration_is_estimated'))

            # Emit recording.transcription.started AFTER the file is on disk
            # (materialized from storage) so subscribers don't see misleading
            # started→failed events for jobs that abort immediately. Best-effort;
            # emit errors don't block the actual work. Kept INSIDE the materialize
            # block so the temp file still exists when transcription runs.
            if filepath and os.path.exists(filepath):
                try:
                    self._emit_started_webhook(job_type, recording.id)
                except Exception as e:
                    logger.warning(f"Webhook emit ({job_type} started) failed: {e}")

            # Jobs without probe facts call the task exactly as before.
            transcribe_kwargs = {}
            if probe_facts is not None:
                transcribe_kwargs['probe_facts'] = probe_facts
            return transcribe_audio_task(
                current_app._get_current_object().app_context(),
                recording.id,
                filepath,
                filename_for_asr,
                datetime.utcnow(),
                language=params.get('language'),
                min_speakers=params.get('min_speakers'),
                max_speakers=params.get('max_speakers'),
                tag_id=params.get('tag_id'),
                hotwords=params.get('hotwords'),
                initial_prompt=params.get('initial_prompt'),
                transcription_model=params.get('transcription_model'),
                **transcribe_kwargs,
            )

    def _run_summarization(self, job, recording, params, job_type=None):
        """Run summarization-only task. Status updates handled by task function."""
        from src.tasks.processing import generate_summary_only_task
        from flask import current_app

        generate_summary_only_task(
            current_app._get_current_object().app_context(),
            recording.id,
            custom_prompt_override=params.get('custom_prompt'),
            custom_prompt_append=params.get('custom_prompt_append', False),
            user_id=params.get('user_id'),
            prompt_used=params.get('prompt_used'),
            after_transcription=is_auto_summary('summarize', params),
        )

    def _run_reprocess_summary(self, job, recording, params, job_type=None):
        """Run summary reprocessing task. Status updates handled by task function."""
        from src.tasks.processing import generate_summary_only_task
        from flask import current_app

        generate_summary_only_task(
            current_app._get_current_object().app_context(),
            recording.id,
            custom_prompt_override=params.get('custom_prompt'),
            custom_prompt_append=params.get('custom_prompt_append', False),
            user_id=params.get('user_id'),
            prompt_used=params.get('prompt_used'),
        )

    def _run_stitch(self, job, recording, params, job_type=None):
        """Stitch in-progress recording-session chunks into a single file (#287 c/d).

        On success the recording row is updated in place (audio_path,
        file_size, status='PENDING') and a follow-up ``transcribe`` job is
        enqueued. On failure the recording is flipped to FAILED with the
        ffmpeg error message visible to the user.
        """
        from src.services.recording_stitch import (
            stitch_recording_session,
            kickoff_transcription_for_stitched,
            StitchError,
        )

        session_id = (params or {}).get('session_id')
        if not session_id:
            raise ValueError("stitch job missing required 'session_id' param")

        # The session must point at this recording, and both must belong to
        # the same user. Otherwise the job fails without touching the
        # recording: a plain error would mark another user's recording FAILED
        # (#505), and returning stored the job as completed (#596). A missing
        # session is left to stitch_recording_session, as before.
        from src.models import RecordingSession
        from src.database import db
        sess = db.session.get(RecordingSession, session_id)
        if sess is not None and (sess.finalized_recording_id != recording.id
                                 or sess.user_id != recording.user_id):
            logger.error(f"Stitch job {job.id}: session {session_id} does not belong to "
                         f"recording {recording.id}; job dropped")
            raise StitchTargetMismatch(
                f"Recording session {session_id} does not belong to recording {recording.id}")

        try:
            recording_id, final_path, metadata = stitch_recording_session(session_id)
        except StitchError as e:
            # Mark the recording FAILED so the user sees the error in the UI.
            # The session row was already flipped to 'failed' by the worker,
            # except in cases where stitch raised before touching it; do both
            # defensively.
            from src.models import RecordingSession
            from src.services.recording_outcome import mark_failed
            mark_failed(recording, e)
            recording.transcription = f"Processing failed: {e}"
            sess = db.session.get(RecordingSession, session_id)
            if sess and sess.status not in ('finalized', 'aborted', 'expired'):
                sess.status = 'failed'
                sess.error_message = str(e)
            db.session.commit()
            raise

        kickoff_transcription_for_stitched(
            recording_id=recording_id,
            user_id=recording.user_id,
            metadata=metadata,
        )

    def _run_ingest_upload(self, job, recording, params, job_type=None):
        """Fill a sliced upload's placeholder recording off the request path.

        The request has already created the recording and answered with its
        id; this job reassembles the slices and runs the ordinary upload
        pipeline into that row, so hashing, probing and conversion never
        hold a request slot. A failure marks the session and the placeholder
        failed and removes the slices (see
        :func:`src.api.recording_sessions.run_sliced_upload_ingest`).
        """
        from src.models import RecordingSession
        from src.database import db
        from src.api.recording_sessions import run_sliced_upload_ingest

        session_id = (params or {}).get('session_id')
        if not session_id:
            raise ValueError("ingest_upload job missing required 'session_id' param")

        # Never let a mismatched job write to a recording it does not own.
        sess = db.session.get(RecordingSession, session_id)
        if sess is not None and (sess.finalized_recording_id != recording.id
                                 or sess.user_id != recording.user_id):
            logger.error(
                f"Ingest job {job.id}: session {session_id} does not belong to "
                f"recording {recording.id}; job dropped")
            raise SlicedUploadTargetMismatch(
                f"Recording session {session_id} does not belong to recording {recording.id}")

        run_sliced_upload_ingest(session_id, recording.id)

    def _run_merge(self, job, recording, params, job_type=None):
        """Concatenate source recordings' audio into this recording (#323).

        The heavy ffmpeg concat runs here, off the request path, so hours-long
        merges do not time out the HTTP request. On success the recording's
        audio_path is set and a follow-up ``transcribe`` job is enqueued; on
        failure the recording is flipped to FAILED with the error visible.
        """
        from src.services.recording_merge import run_merge_job, MergeError
        from src.database import db

        try:
            run_merge_job(recording, params)
        except MergeError as e:
            from src.services.recording_outcome import mark_failed
            mark_failed(recording, e)
            recording.transcription = f"Processing failed: {e}"
            db.session.commit()
            raise

    def _run_translation(self, job, recording, params, job_type=None):
        """Translate a recording's transcription (summary worker pool)."""
        from flask import current_app
        from src.tasks.processing import translate_transcription_task

        params = params or {}
        translate_transcription_task(
            current_app._get_current_object().app_context(),
            recording.id,
            user_id=params.get('user_id', job.user_id),
            target_language=params.get('target_language'),
            params=params,
            progress=self._translation_progress(job.id),
        )

    @staticmethod
    def _translation_progress(job_id):
        """Chunks finished of chunks in total; between two chunks is a safe point for a cancel."""
        from src.services import job_control

        write = job_progress_writer(job_id)

        def progress(done, total):
            write(done, total)
            job_control.current().check_cancel()

        return progress

    def _run_convert(self, job, recording, params, job_type=None):
        """Convert an upload, then queue its transcription (convert worker pool)."""
        from src.services.upload_conversion import convert_uploaded_recording

        convert_uploaded_recording(recording.id, params or {})

    def _run_trim(self, job, recording, params, job_type=None):
        """Cut a recording's audio and transcript (convert worker pool, #660)."""
        from src.services.recording_trim import run_trim_job

        return run_trim_job(recording, params or {})

    def _run_meeting_bot_fetch(self, job, recording, params, job_type=None):
        """Download a meeting bot's audio into its placeholder (convert worker pool).

        A failure the provider will not change (permanent) is not retried;
        the queue then marks the placeholder FAILED, and the next poll marks
        the bot failed.
        """
        from src.services.meeting_bots.service import run_fetch

        run_fetch(recording, params or {})

    # Builds in a row for one job while the transcript keeps changing.
    MAX_INDEX_PASSES = 10

    def _run_index_chunks(self, job, recording, params, job_type=None):
        """Rebuild the recording's Inquire chunks (index worker pool).

        An edit queued while this job runs is merged into it (one active job
        per recording and type), so the chunks are built again when the
        transcript changed during a build.
        """
        from src.database import db
        from src.models import Recording
        from src.services.embeddings import process_recording_chunks

        recording_id = recording.id
        for _ in range(self.MAX_INDEX_PASSES):
            db.session.expire_all()
            recording = db.session.get(Recording, recording_id)
            if recording is None:
                return
            text = recording.transcription
            if not (text or '').strip():
                return
            # A failure keeps the old chunks; raising lets the job be retried.
            if not process_recording_chunks(recording_id):
                raise RuntimeError(f"Could not build the Inquire chunks for recording {recording_id}")
            db.session.expire_all()
            recording = db.session.get(Recording, recording_id)
            if recording is None or recording.transcription == text:
                return
            logger.info(f"Transcript of recording {recording_id} changed while its chunks were built; building again")
        logger.warning(f"Transcript of recording {recording_id} kept changing; its chunks may be behind the last edit")

    def enqueue(
        self,
        user_id: int,
        recording_id: int,
        job_type: str,
        params: Dict[str, Any] = None,
        is_new_upload: bool = False,
        restore_state: Dict[str, Any] = None
    ) -> int:
        """
        Add a job to the database queue.

        Args:
            user_id: ID of the user who owns this job
            recording_id: ID of the recording to process
            job_type: Type of job (transcribe, summarize, reprocess_transcription, reprocess_summary)
            params: Optional parameters for the job
            is_new_upload: True if this is a new file upload (for cleanup on failure)
            restore_state: What a reprocess cleared before it queued this job
                (job_cancel.snapshot_for_reprocess), put back by a cancel

        Returns:
            The created job ID
        """
        with self._app_context():
            from src.database import db
            from src.models import ProcessingJob, Recording
            from sqlalchemy.exc import IntegrityError

            # Take this session's connection before the lock (D564). A
            # thread that holds the lock must never wait for the pool: with
            # every connection checked out by threads queued on the lock,
            # that wait could only end in the 30 s pool timeout.
            db.session.connection()

            with self._enqueue_lock:
                # Check for existing active job of the SAME TYPE for this recording
                # Allow different job types to coexist (e.g., transcribe and summarize)
                existing = ProcessingJob.query.filter(
                    ProcessingJob.recording_id == recording_id,
                    ProcessingJob.job_type == job_type,
                    ProcessingJob.status.in_(['queued', 'processing'])
                ).first()

                if existing:
                    logger.warning(f"Job of type {job_type} already exists for recording {recording_id}: {existing.id}")
                    return existing.id

                # Create new job
                job = ProcessingJob(
                    user_id=user_id,
                    recording_id=recording_id,
                    job_type=job_type,
                    params=json.dumps(params) if params else None,
                    is_new_upload=is_new_upload,
                    restore_state=json.dumps(restore_state) if restore_state else None
                )
                db.session.add(job)

                # Update recording status based on job type
                recording = db.session.get(Recording, recording_id)
                if recording:
                    if is_background(job_type):
                        # Leave recording status untouched.
                        pass
                    elif job_type in ('ingest_upload', 'meeting_bot_fetch'):
                        # Keep the placeholder in STITCHING until the job
                        # itself fills it, so a retry can tell an ingest no
                        # worker has run from one that already committed.
                        pass
                    elif job_type in SUMMARY_JOBS:
                        recording.status = 'SUMMARIZING'
                    else:
                        recording.status = 'QUEUED'

                try:
                    db.session.commit()
                except IntegrityError:
                    # Another process inserted an active job between our check
                    # and this commit. The partial unique index on
                    # (recording_id, job_type) rejected ours: answer with the
                    # winner so callers still see one job id per recording and
                    # type.
                    db.session.rollback()
                    existing = ProcessingJob.query.filter(
                        ProcessingJob.recording_id == recording_id,
                        ProcessingJob.job_type == job_type,
                        ProcessingJob.status.in_(['queued', 'processing'])
                    ).first()
                    if existing:
                        logger.info(
                            f"Job of type {job_type} was created concurrently for recording "
                            f"{recording_id}: {existing.id}"
                        )
                        return existing.id
                    raise

                # The row is committed; wake this process's idle workers.
                # Workers in other processes pick it up on their next poll.
                self.wake_workers()

                # Auto-start workers if not running (no-op unless this process owns the queue)
                if not self._running:
                    self.start()

                queue_name = queue_name_for(job_type)
                logger.info(f"Enqueued {queue_name} job {job.id} (type={job_type}) for user {user_id}, recording {recording_id}")
                return job.id

    def purge_orphaned_jobs(self):
        """Delete the jobs whose recording no longer exists; returns how many.

        The foreign key cascades only where the database enforces it, and
        SQLite runs without foreign keys, so a recording removed outside
        delete_recording_completely leaves its jobs behind (#625).
        """
        with self._app_context():
            from src.database import db
            from src.models import ProcessingJob, Recording

            orphans = ProcessingJob.query.filter(ProcessingJob.recording_id.notin_(db.select(Recording.id)))
            for job in orphans.filter(ProcessingJob.provider_task.isnot(None)).all():
                self._release_remote_task(job)
            deleted = orphans.delete(synchronize_session=False)
            db.session.commit()
            if deleted:
                logger.info(f"Purged {deleted} jobs of deleted recordings")
            return deleted

    def recover_orphaned_jobs(self):
        """
        Recover jobs that were processing when the app crashed.
        Call this on startup to reset orphaned jobs back to queued.
        Jobs of deleted recordings are removed first, so none is replayed.
        """
        self.purge_orphaned_jobs()
        with self._app_context():
            from src.database import db
            from src.models import ProcessingJob

            # Canceled, and the worker stopped with the process before its
            # next safe point: the cancel is finished here, not run again.
            canceled = [(job.id, job.recording_id) for job in ProcessingJob.query.filter(
                ProcessingJob.status == 'processing',
                ProcessingJob.cancel_requested_at.isnot(None)
            ).all()]
            for job_id, recording_id in canceled:
                self._finish_canceled(job_id, recording_id)

            orphaned = ProcessingJob.query.filter(
                ProcessingJob.status == 'processing'
            ).all()

            for job in orphaned:
                job.status = 'queued'
                job.started_at = None
                queue_name = queue_name_for(job.job_type)
                logger.info(f"Recovered orphaned {queue_name} job {job.id} for recording {job.recording_id}")

            if orphaned:
                db.session.commit()
                logger.info(f"Recovered {len(orphaned)} orphaned jobs")

    def get_queue_status(self) -> Dict[str, Any]:
        """Get the current status of each queue."""
        with self._app_context(reuse=True):
            from src.database import db
            from src.models import ProcessingJob

            queue_job_types = {
                'transcription': TRANSCRIPTION_JOBS,
                'summary': SUMMARY_JOBS,
                'convert': CONVERT_JOBS,
                'index': jobs_for_queue('index'),
            }
            type_to_queue = {}
            for queue_name, job_types in queue_job_types.items():
                for job_type in job_types:
                    type_to_queue.setdefault(job_type, queue_name)
            counts = {name: {'queued': 0, 'processing': 0} for name in queue_job_types}
            rows = db.session.query(
                ProcessingJob.job_type,
                ProcessingJob.status,
                db.func.count(ProcessingJob.id),
            ).filter(
                ProcessingJob.status.in_(('queued', 'processing')),
                ProcessingJob.job_type.in_(list(type_to_queue)),
            ).group_by(ProcessingJob.job_type, ProcessingJob.status).all()
            for job_type, status, count in rows:
                queue_name = type_to_queue.get(job_type)
                if queue_name is not None:
                    counts[queue_name][status] += int(count)

            return {
                "transcription_queue": {
                    "queued": counts['transcription']['queued'],
                    "processing": counts['transcription']['processing'],
                    "workers": TRANSCRIPTION_WORKERS
                },
                "summary_queue": {
                    "queued": counts['summary']['queued'],
                    "processing": counts['summary']['processing'],
                    "workers": SUMMARY_WORKERS
                },
                "convert_queue": {
                    "queued": counts['convert']['queued'],
                    "processing": counts['convert']['processing'],
                    "workers": CONVERT_WORKERS
                },
                "index_queue": {
                    "queued": counts['index']['queued'],
                    "processing": counts['index']['processing'],
                    "workers": INDEX_WORKERS
                },
                "is_running": self._running
            }

    def get_position_in_queue(self, recording_id: int) -> Optional[int]:
        """Place of a recording's queued job among the queued jobs of its queue (1 = next).

        Background jobs (translation, Inquire chunks) are not counted as the
        recording's job.
        """
        with self._app_context(reuse=True):
            from src.models import ProcessingJob

            job = ProcessingJob.query.filter(
                ProcessingJob.recording_id == recording_id,
                ProcessingJob.status == 'queued',
                ProcessingJob.job_type.notin_(BACKGROUND_JOBS)
            ).first()

            return self.position_of_job(job)

    def position_of_job(self, job) -> Optional[int]:
        """Place of an already loaded job among the queued jobs of its queue
        (1 = next); None when the job is missing or not queued."""
        if job is None or job.status != 'queued':
            return None
        with self._app_context(reuse=True):
            order = self.turn_order_ids(jobs_for_queue(queue_name_for(job.job_type)))
            return next((i for i, job_id in enumerate(order, 1) if job_id == job.id), None)

    def stage_of_job(self, job) -> Optional[str]:
        """The stage name of an already loaded job (see get_stage)."""
        return self.STAGES.get(queue_name_for(job.job_type)) if job else None

    # Names of the queues as the API reports a recording's stage.
    STAGES = {'convert': 'conversion', 'transcription': 'transcription', 'summary': 'summary'}

    def get_stage(self, recording_id: int) -> Optional[str]:
        """The stage of a recording's waiting or running job: 'conversion',
        'transcription' or 'summary'; None when it has none.

        Background jobs (translation, Inquire chunks) are not the recording's
        stage.
        """
        return self.stage_of_job(self.get_active_job(recording_id))

    def get_active_job(self, recording_id: int):
        """The recording's waiting or running job, the newest when it has
        several; None when it has none. Background jobs (translation,
        Inquire chunks) are not counted."""
        with self._app_context(reuse=True):
            from src.models import ProcessingJob

            return ProcessingJob.query.filter(
                ProcessingJob.recording_id == recording_id,
                ProcessingJob.status.in_(['queued', 'processing']),
                ProcessingJob.job_type.notin_(BACKGROUND_JOBS)
            ).order_by(ProcessingJob.id.desc()).first()

    def get_active_jobs(self, recording_id: int) -> list:
        """All of the recording's waiting or running jobs, newest first, in
        one query. The first is get_active_job; the last waiting one is the
        job get_position_in_queue places. Background jobs are not counted."""
        with self._app_context(reuse=True):
            from src.models import ProcessingJob

            return ProcessingJob.query.filter(
                ProcessingJob.recording_id == recording_id,
                ProcessingJob.status.in_(['queued', 'processing']),
                ProcessingJob.job_type.notin_(BACKGROUND_JOBS)
            ).order_by(ProcessingJob.id.desc()).all()

    def get_job_for_recording(self, recording_id: int):
        """Get the active job for a recording."""
        with self._app_context(reuse=True):
            from src.models import ProcessingJob

            return ProcessingJob.query.filter(
                ProcessingJob.recording_id == recording_id,
                ProcessingJob.status.in_(['queued', 'processing'])
            ).first()

    def cleanup_old_jobs(self, max_age_hours: int = COMPLETED_JOB_RETENTION_HOURS,
                         failed_max_age_hours: Optional[int] = None):
        """Remove ended jobs past their retention, and jobs of deleted recordings.

        A completed job goes max_age_hours after it ended (7 days by default). A
        failed job is kept for failed_max_age_hours, by default the hot
        setting job_failed_retention_hours (168), so that an administrator
        can still look into it on the Jobs tab; 0 keeps failed jobs until
        they are cleared.
        """
        self.purge_orphaned_jobs()
        with self._app_context():
            from src.database import db
            from src.models import ProcessingJob
            from datetime import timedelta
            from src.utils import system_settings

            if failed_max_age_hours is None:
                failed_max_age_hours = system_settings.get('job_failed_retention_hours')
            now = datetime.utcnow()
            expired = ProcessingJob.status == 'completed'
            expired = db.and_(expired, ProcessingJob.completed_at < now - timedelta(hours=max_age_hours))
            if failed_max_age_hours and failed_max_age_hours > 0:
                expired = db.or_(expired, db.and_(
                    ProcessingJob.status == 'failed',
                    ProcessingJob.completed_at < now - timedelta(hours=failed_max_age_hours)))

            # An ASR service job that could not be removed when its
            # processing job ended gets a last attempt before the row goes.
            for job in ProcessingJob.query.filter(expired, ProcessingJob.provider_task.isnot(None)).all():
                self._release_remote_task(job)

            deleted = ProcessingJob.query.filter(expired).delete(synchronize_session=False)

            if deleted:
                db.session.commit()
                logger.info(f"Cleaned up {deleted} old jobs")


    # --- Webhook emission helpers (#275) ---------------------------------

    # recording.summary.completed is emitted by the summary step itself
    # (processing.generate_summary_only_task, #412): a summary job can end with
    # a FAILED summary, so the job type alone cannot say whether a summary
    # exists. The summary after a transcript (D#663) sends the transcription's
    # completion notices under 'transcribe' once it ends.
    _COMPLETION_EVENT_MAP = {
        'transcribe': 'recording.transcription.completed',
        'reprocess_transcription': 'recording.transcription.completed',
    }

    _FAILURE_EVENT_MAP = {
        'transcribe': 'recording.transcription.failed',
        'summarize': 'recording.summary.failed',
        'reprocess_transcription': 'recording.transcription.failed',
        'reprocess_summary': 'recording.summary.failed',
        # A permanent stitch failure means the recording will never reach
        # transcription, so subscribers should hear about it under the
        # transcription.failed event (the follow-up transcribe job that would
        # normally emit this is never enqueued on a stitch failure, so there
        # is no double-emit). Stitch deliberately has NO started/completed
        # mapping: those fire from the real transcribe job after a successful
        # stitch.
        'stitch': 'recording.transcription.failed',
        # Likewise for an upload whose conversion failed (#543), and for a
        # merge or multi-file join whose audio was never assembled (#592).
        'convert': 'recording.transcription.failed',
        'merge': 'recording.transcription.failed',
        # A deferred sliced upload that fails while assembling or ingesting
        # never reaches the transcribe job that would report this, and the
        # request has already answered, so the job reports it here.
        'ingest_upload': 'recording.transcription.failed',
    }

    # No `summary.started` in the vocabulary today; if one is added later,
    # extend this map and the dispatcher will pick it up automatically.
    _STARTED_EVENT_MAP = {
        'transcribe': 'recording.transcription.started',
        'reprocess_transcription': 'recording.transcription.started',
    }

    def _emit_started_webhook(self, job_type: str, recording_id: int):
        event_type = self._STARTED_EVENT_MAP.get(job_type)
        if not event_type:
            return
        with self._app_context():
            from src.database import db
            from src.models import Recording
            from src.services.webhook_dispatch import emit_webhook_event
            recording = db.session.get(Recording, recording_id)
            if not recording:
                return
            emit_webhook_event(
                user_id=recording.user_id,
                event_type=event_type,
                data={
                    'recording_id': recording.id,
                    'title': recording.title,
                },
            )

    def _terminal_failure_error(self, job_type: str, recording_id: int, runner_outcome=None):
        """The error of a transcription that ended FAILED without raising, else None.

        The transcription step marks a recording FAILED and returns the
        message, without raising, when a retry cannot change the outcome: the
        service returned no text (#406, EMPTY_TRANSCRIPT_MESSAGE) or the
        transcription budget was used up (the translated budget message,
        returned as runner_outcome). The job completes. A recording that is
        FAILED for another reason (its automatic summary failed, #595) keeps
        its own notices.
        """
        if job_type not in self._COMPLETION_EVENT_MAP:
            return None
        with self._app_context():
            from src.database import db
            from src.models import Recording
            from src.tasks.processing import EMPTY_TRANSCRIPT_MESSAGE
            recording = db.session.get(Recording, recording_id)
            if recording is None or recording.status != 'FAILED' or not recording.error_message:
                return None
            terminal = {EMPTY_TRANSCRIPT_MESSAGE}
            if isinstance(runner_outcome, str):
                terminal.add(runner_outcome)
            if recording.error_message in terminal:
                return recording.error_message
            return None

    def _emit_completion_webhook(self, job_type: str, recording_id: int):
        event_type = self._COMPLETION_EVENT_MAP.get(job_type)
        if not event_type:
            return
        with self._app_context():
            from src.database import db
            from src.models import Recording
            from src.services.webhook_dispatch import emit_webhook_event
            recording = db.session.get(Recording, recording_id)
            if not recording:
                return
            if getattr(recording, 'status', None) == 'FAILED':
                # The transcription job returned, but the recording ended
                # FAILED: its auto-summary failed (recording.summary.failed
                # was already sent, #595) or the transcript came back empty
                # (recording.transcription.failed is sent instead, #406).
                return
            # Both of these were documented from #275 and neither was ever
            # sent. audio_duration_seconds read `recording.audio_duration`,
            # which is not a column, and `language` read a per-recording
            # language that did not exist either. getattr's default made both
            # None and the None-filter below then dropped the keys.
            #
            # The language is now recorded at transcription time from what the
            # service reports, so it describes this audio rather than the
            # user's current preference. It stays absent for recordings
            # transcribed before that column existed, and for backends that
            # report no language.
            data = {
                'recording_id': recording.id,
                'title': recording.title,
                'language': recording.transcription_language,
                'audio_duration_seconds': recording.audio_duration_seconds,
                'transcription_duration_seconds': recording.transcription_duration_seconds,
                'summarization_duration_seconds': recording.summarization_duration_seconds,
            }
            emit_webhook_event(
                user_id=recording.user_id,
                event_type=event_type,
                data={k: v for k, v in data.items() if v is not None},
            )

    # Only transcription reaches the inbox. A summary finishing is not an
    # event a user waits on the way they wait on a transcript, and mailing
    # both would double the volume for no extra signal.
    _EMAIL_JOB_TYPES = ('transcribe', 'reprocess_transcription')

    def _load_recording_and_owner(self, recording_id: int):
        from src.database import db
        from src.models import Recording, User
        recording = db.session.get(Recording, recording_id)
        if not recording:
            return None, None
        return recording, db.session.get(User, recording.user_id)

    def _emit_completion_email(self, job_type: str, recording_id: int):
        if job_type not in self._EMAIL_JOB_TYPES:
            return
        with self._app_context():
            from src.services.email import send_transcription_complete_email
            recording, owner = self._load_recording_and_owner(recording_id)
            if not recording or not owner:
                return
            if getattr(recording, 'status', None) == 'FAILED':
                # "Transcription ready" would contradict the library (#595).
                return
            if send_transcription_complete_email(owner, recording):
                logger.info(f"Sent completion email for recording {recording_id} to user {owner.id}")

    def _emit_failure_email(self, job_type: str, recording_id: int, error: str):
        # A failed conversion (#543), merge (#592), deferred sliced-upload
        # ingest or meeting audio download means the transcript will never come.
        if job_type not in self._EMAIL_JOB_TYPES + ('convert', 'merge', 'ingest_upload', 'meeting_bot_fetch'):
            return
        with self._app_context():
            from src.services.email import send_transcription_failed_email
            recording, owner = self._load_recording_and_owner(recording_id)
            if not recording or not owner:
                return
            if send_transcription_failed_email(owner, recording, error):
                logger.info(f"Sent failure email for recording {recording_id} to user {owner.id}")

    def _emit_failure_webhook(self, job_type: str, recording_id: int, error: str):
        event_type = self._FAILURE_EVENT_MAP.get(job_type)
        if not event_type:
            return
        with self._app_context():
            from src.database import db
            from src.models import Recording
            from src.services.webhook_dispatch import emit_webhook_event
            recording = db.session.get(Recording, recording_id)
            if not recording:
                return
            emit_webhook_event(
                user_id=recording.user_id,
                event_type=event_type,
                data={
                    'recording_id': recording.id,
                    'title': recording.title,
                    'error': (error or '')[:500],
                },
            )


# Global job queue instance
job_queue = FairJobQueue()
