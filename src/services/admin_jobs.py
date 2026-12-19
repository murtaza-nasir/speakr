"""The Jobs tab of the admin page: the list, the overview and their rules. One owner.

Everything is read on the server, in SQL, from ``processing_job`` joined once
to ``user``:

- the list (list_page): one grouped count query for the status chips under
  the other filters, one joined page query with the filters, the order and
  the slice, and the places in line, computed once per queue with the turn
  order of the queue (job_queue.turn_order) for the waiting jobs on the page.
  No query per row; tests/test_admin_jobs.py counts them.
- the overview (overview): one grouped query for the counts, ages and
  activity of every queue, and the rules below.
- one job (details): the job, the other jobs of its recording, its place.

The rules:

- A job's state as the tab shows it (STATES): running, canceling (a cancel
  was asked for), waiting, retrying (waiting for its next attempt after a
  temporary error), failed and completed.
- The kind of a failure: temporary when the queue retried it until no
  attempt was left (retry_count reached JOB_MAX_RETRIES), else permanent
  (not retried).
- Stuck: a running job past the transcription timeout (asr_timeout_seconds)
  in the transcription queue, past 30 minutes in the others.
- Backlog: more than twice as many waiting jobs as workers, or the oldest
  has waited more than 10 minutes.
- Stalled: jobs wait, no job of the queue started or ended for 10 minutes,
  and a worker is free or a running job is stuck.

Privacy (serialize): the answer names a job by its id, its recording by id
and its owner by username and id. It never holds the title or the file name
of the recording, its transcript or summary, the parameters of the job
(prompts, languages, hotwords), the task handle of a transcription service,
the restore snapshot or the full error text. The error is passed through the
redaction of secrets and server paths and then cut to 500 characters. The
page query does not even load the columns it may not show.
"""

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, case, false, func, literal_column, or_
from sqlalchemy.orm import load_only

from src.database import db
from src.models import ProcessingJob, User
from src.models.recording_status import ACTIVE_JOB_STATES
from src.services import job_queue as queue_module
from src.services.job_queue import QUEUES, jobs_for_queue, queue_name_for
from src.utils import system_settings
from src.utils.dates import utc_iso
from src.utils.request_body import DB_INT_MAX

RUNNING, CANCELING, WAITING, RETRYING, FAILED, COMPLETED = (
    'running', 'canceling', 'waiting', 'retrying', 'failed', 'completed')
STATES = (RUNNING, CANCELING, WAITING, RETRYING, FAILED, COMPLETED)
# The status filter and its chips; Running includes the jobs being canceled.
STATUS_FILTERS = (RUNNING, WAITING, RETRYING, FAILED, COMPLETED)
QUEUE_ORDER = ('transcription', 'summary', 'index', 'convert')
JOB_TYPES = tuple(job_type for name in QUEUE_ORDER for job_type in QUEUES[name])
SINCE_HOURS = {'1h': 1, '24h': 24}
SINCE_CHOICES = ('1h', '24h', 'all')
PER_PAGE_CHOICES = (25, 50, 100)
DEFAULT_PER_PAGE = 25
MAX_PER_PAGE = 100

TEMPORARY, PERMANENT = 'temporary', 'permanent'
ERROR_MAX_CHARS = 500
OTHER_STUCK_SECONDS = 30 * 60
STALL_SECONDS = 10 * 60
BACKLOG_WAIT_SECONDS = 10 * 60
BACKLOG_FACTOR = 2
IDLE, WORKING, BACKLOG, STALLED = 'idle', 'working', 'backlog', 'stalled'

# The columns the tab may show. params, provider_task and restore_state are
# never loaded.
_SHOWN_COLUMNS = (
    ProcessingJob.id, ProcessingJob.user_id, ProcessingJob.recording_id, ProcessingJob.session_id,
    ProcessingJob.job_type,
    ProcessingJob.status, ProcessingJob.error_message, ProcessingJob.retry_count, ProcessingJob.retry_after_at,
    ProcessingJob.is_new_upload, ProcessingJob.progress_done, ProcessingJob.progress_total,
    ProcessingJob.progress_kind, ProcessingJob.stage, ProcessingJob.stage_detail,
    ProcessingJob.cancel_requested_at, ProcessingJob.created_at, ProcessingJob.started_at,
    ProcessingJob.completed_at,
)


def max_attempts():
    """The attempts a job gets before it fails for good (JOB_MAX_RETRIES)."""
    return queue_module.MAX_RETRIES


def workers(queue):
    """The workers of a queue."""
    return {
        'transcription': queue_module.TRANSCRIPTION_WORKERS,
        'summary': queue_module.SUMMARY_WORKERS,
        'index': queue_module.INDEX_WORKERS,
        'convert': queue_module.CONVERT_WORKERS,
    }[queue]


def stuck_after_seconds(queue):
    """Seconds after which a running job of the queue counts as stuck: the
    transcription timeout for the transcription queue, 30 minutes for the
    others."""
    if queue == 'transcription':
        try:
            return max(int(system_settings.get('asr_timeout_seconds')), 1)
        except (TypeError, ValueError):
            return 1800
    return OTHER_STUCK_SECONDS


# --- state -------------------------------------------------------------------------

def _state_sql():
    """The tab state of a row, in SQL; failed is split by its kind."""
    pj = ProcessingJob
    return case(
        (and_(pj.status == 'processing', pj.cancel_requested_at.isnot(None)), CANCELING),
        (pj.status == 'processing', RUNNING),
        (and_(pj.status == 'queued', pj.retry_after_at.isnot(None)), RETRYING),
        (pj.status == 'queued', WAITING),
        (and_(pj.status == 'failed', pj.retry_count >= max_attempts()), 'failed_temporary'),
        else_=pj.status,
    )


def state_of(job):
    """The tab state of a loaded job (the same rule as _state_sql)."""
    if job.status == 'processing':
        return CANCELING if job.cancel_requested_at is not None else RUNNING
    if job.status == 'queued':
        return RETRYING if job.retry_after_at is not None else WAITING
    return job.status


def error_kind(job):
    """temporary or permanent for a failed job, else None."""
    if job.status != 'failed':
        return None
    return TEMPORARY if (job.retry_count or 0) >= max_attempts() else PERMANENT


def safe_error(text):
    """The error as the tab may show it: secrets and server paths redacted,
    whitespace collapsed, then at most 500 characters."""
    if not text:
        return None
    from src.utils.error_body import redact_secrets
    from src.utils.error_formatting import sanitize_error_message
    cleaned = sanitize_error_message(redact_secrets(str(text))) or ''
    return cleaned[:ERROR_MAX_CHARS] or None


# --- filters -----------------------------------------------------------------------

@dataclass(frozen=True)
class Filters:
    status: Optional[str] = None
    queue: Optional[str] = None
    job_type: Optional[str] = None
    user_id: Optional[int] = None
    search: Optional[tuple] = None      # ('job' | 'recording' | 'any', id)
    since: str = 'all'

    def used(self):
        """The names of the filters in use, for the audit log."""
        names = []
        for name in ('status', 'queue', 'job_type', 'user_id', 'search'):
            if getattr(self, name) is not None:
                names.append('q' if name == 'search' else name)
        if self.since != 'all':
            names.append('since')
        return names


_SEARCH_FORMS = (
    (re.compile(r'#\s*(\d+)'), 'job'),
    (re.compile(r'(?:job|j)\s*#?\s*(\d+)'), 'job'),
    (re.compile(r'(?:recording|rec|r)\s*#?\s*(\d+)'), 'recording'),
    (re.compile(r'(\d+)'), 'any'),
)


def parse_search(text):
    """('job', id) for "#123" or "job 123", ('recording', id) for "rec 456",
    ('any', id) for a bare number; None for anything else."""
    value = (text or '').strip().lower()
    if not value or len(value) > 40:
        return None
    for pattern, kind in _SEARCH_FORMS:
        match = pattern.fullmatch(value)
        if match:
            return kind, int(match.group(1))
    return None


def _int(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= DB_INT_MAX else None


def parse_filters(args):
    """Filters from the query string or a JSON object. Unknown values are ignored."""
    def get(name):
        value = args.get(name) if hasattr(args, 'get') else None
        return value.strip() if isinstance(value, str) else value

    status = get('status')
    queue = get('queue')
    job_type = get('job_type')
    since = get('since')
    return Filters(
        status=status if status in STATUS_FILTERS else None,
        queue=queue if queue in QUEUE_ORDER else None,
        job_type=job_type if job_type in JOB_TYPES else None,
        user_id=_int(get('user_id')) if get('user_id') not in (None, '') else None,
        search=parse_search(get('q') if isinstance(get('q'), str) else None),
        since=since if since in SINCE_CHOICES else 'all',
    )


def _status_condition(status):
    pj = ProcessingJob
    return {
        RUNNING: pj.status == 'processing',
        WAITING: and_(pj.status == 'queued', pj.retry_after_at.is_(None)),
        RETRYING: and_(pj.status == 'queued', pj.retry_after_at.isnot(None)),
        FAILED: pj.status == 'failed',
        COMPLETED: pj.status == 'completed',
    }[status]


def conditions(filters, now=None, with_status=True):
    """The SQL conditions of the filters, as a list."""
    pj = ProcessingJob
    now = now or datetime.utcnow()
    out = []
    if with_status and filters.status:
        out.append(_status_condition(filters.status))
    if filters.queue:
        out.append(pj.job_type.in_(jobs_for_queue(filters.queue)))
    if filters.job_type:
        out.append(pj.job_type == filters.job_type)
    if filters.user_id is not None:
        out.append(pj.user_id == filters.user_id)
    if filters.search:
        kind, number = filters.search
        if number > DB_INT_MAX:
            out.append(false())
        elif kind == 'job':
            out.append(pj.id == number)
        elif kind == 'recording':
            out.append(pj.recording_id == number)
        else:
            out.append(or_(pj.id == number, pj.recording_id == number))
    if filters.since in SINCE_HOURS:
        # Waiting and running jobs are current whenever they started.
        cutoff = now - timedelta(hours=SINCE_HOURS[filters.since])
        out.append(or_(pj.status.in_(ACTIVE_JOB_STATES), pj.completed_at >= cutoff))
    return out


def condition(filters, now=None):
    """The filters as one SQL condition (for the clear and retry of a selection)."""
    parts = conditions(filters, now)
    return and_(*parts) if parts else None


# --- order ---------------------------------------------------------------------------

def _order():
    """Running (longest first), then waiting and retrying (oldest first, the
    order the queue serves them), then failed and completed (newest first);
    the id breaks ties."""
    pj = ProcessingJob
    rank = case((pj.status == 'processing', 0), (pj.status == 'queued', 1), else_=2)
    active_time = case((pj.status == 'processing', func.coalesce(pj.started_at, pj.created_at)),
                       (pj.status == 'queued', pj.created_at))
    ended_time = case((pj.status.notin_(ACTIVE_JOB_STATES), func.coalesce(pj.completed_at, pj.created_at)))
    tie = case((pj.status.in_(ACTIVE_JOB_STATES), pj.id), else_=-pj.id)
    return rank, active_time.asc(), ended_time.desc(), tie.asc()


# --- serialize ------------------------------------------------------------------------

def _seconds(later, earlier):
    if later is None or earlier is None:
        return None
    return max(int((later - earlier).total_seconds()), 0)


def serialize(job, username, position=None, now=None):
    """One job as the tab shows it (the privacy rules of the module docstring)."""
    now = now or datetime.utcnow()
    queue = queue_name_for(job.job_type)
    state = state_of(job)
    running = job.status == 'processing'
    queued = job.status == 'queued'
    ended = not (running or queued)
    stuck_after = stuck_after_seconds(queue)
    run_seconds = _seconds(now if running else job.completed_at, job.started_at) if (running or ended) else None
    cancelable = job.can_cancel()
    return {
        'id': job.id,
        'recording_id': job.recording_id,
        'user_id': job.user_id,
        'username': username,
        'job_type': job.job_type,
        'queue': queue,
        'status': job.status,
        'state': state,
        'is_new_upload': bool(job.is_new_upload),
        'stage': job.job_stage() if running else None,
        'stage_detail': job.stage_detail if running else None,
        'progress': job.progress(),
        'progress_kind': job.progress_kind_or_default(),
        'position': position if queued else None,
        # retry_count: the attempts that failed. A failed job's last attempt
        # is one of them; any other job is on (or past) attempt retry_count + 1.
        'attempts': job.retry_count or 0,
        'attempt': max(job.retry_count or 0, 1) if job.status == 'failed' else (job.retry_count or 0) + 1,
        'max_attempts': max_attempts(),
        'next_attempt_at': utc_iso(job.retry_after_at) if queued else None,
        'cancel_requested_at': utc_iso(job.cancel_requested_at) if running else None,
        'created_at': utc_iso(job.created_at),
        'started_at': utc_iso(job.started_at),
        'completed_at': utc_iso(job.completed_at) if ended else None,
        'age_seconds': _seconds(now, job.created_at),
        'wait_seconds': _seconds(now if queued else job.started_at, job.created_at),
        'run_seconds': run_seconds,
        'total_seconds': _seconds(job.completed_at, job.created_at) if ended else None,
        'stuck': bool(running and run_seconds is not None and run_seconds > stuck_after),
        'stuck_after_seconds': stuck_after,
        'error_kind': error_kind(job),
        'error': safe_error(job.error_message) if ended else None,
        'actions': {
            'retry': job.status == 'failed',
            'retry_now': queued and job.retry_after_at is not None,
            'cancel': cancelable and job.cancel_requested_at is None,
            'delete': ended,
        },
    }


def _positions(jobs):
    """job id -> place in line (1 = next), for the waiting jobs given, with
    the turn order computed once per queue."""
    places = {}
    waiting = [job for job in jobs if job.status == 'queued']
    for queue in sorted({queue_name_for(job.job_type) for job in waiting}):
        order = queue_module.job_queue.turn_order(jobs_for_queue(queue))
        for place, queued in enumerate(order, 1):
            places[queued.id] = place
    return places


def _shown(query):
    return query.options(load_only(*_SHOWN_COLUMNS))


# --- the list ------------------------------------------------------------------------------

def counts(filters, now=None):
    """The status chips: the number of jobs of each status under the other
    filters, and of the failed ones with a temporary error. One query."""
    # Grouped by the name of the column: PostgreSQL does not match the CASE
    # of GROUP BY with the one of SELECT when their parameters differ.
    query = db.session.query(_state_sql().label('job_state'), func.count(ProcessingJob.id))
    parts = conditions(filters, now, with_status=False)
    if parts:
        query = query.filter(*parts)
    rows = dict(query.group_by(literal_column('job_state')).all())
    out = {
        RUNNING: rows.get(RUNNING, 0) + rows.get(CANCELING, 0),
        WAITING: rows.get(WAITING, 0),
        RETRYING: rows.get(RETRYING, 0),
        FAILED: rows.get(FAILED, 0) + rows.get('failed_temporary', 0),
        COMPLETED: rows.get(COMPLETED, 0),
        'temporary_failed': rows.get('failed_temporary', 0),
    }
    out['all'] = out[RUNNING] + out[WAITING] + out[RETRYING] + out[FAILED] + out[COMPLETED]
    return out


def page_size(value):
    """25, 50 or 100; 25 for anything else, at most 100."""
    number = _int(value)
    return DEFAULT_PER_PAGE if number is None else min(number, MAX_PER_PAGE)


def list_page(filters, page=1, per_page=DEFAULT_PER_PAGE, now=None):
    """One page of the list with its counts and paging."""
    db.session.expire_all()
    now = now or datetime.utcnow()
    chip_counts = counts(filters, now)
    total = chip_counts[filters.status] if filters.status else chip_counts['all']
    per_page = page_size(per_page)
    pages = max(math.ceil(total / per_page), 1)
    page = min(max(_int(page) or 1, 1), pages)

    query = _shown(db.session.query(ProcessingJob, User.username)
                   .join(User, User.id == ProcessingJob.user_id))
    parts = conditions(filters, now)
    if parts:
        query = query.filter(*parts)
    rows = query.order_by(*_order()).offset((page - 1) * per_page).limit(per_page).all()
    places = _positions([job for job, _ in rows])
    return {
        'jobs': [serialize(job, username, places.get(job.id), now) for job, username in rows],
        'counts': chip_counts,
        'pagination': {'page': page, 'per_page': per_page, 'total': total, 'pages': pages,
                       'has_prev': page > 1, 'has_next': page < pages},
        'filters': {'status': filters.status, 'queue': filters.queue, 'job_type': filters.job_type,
                    'user_id': filters.user_id, 'since': filters.since,
                    'q': list(filters.search) if filters.search else None},
        'server_time': utc_iso(now),
    }


def _job_row_with_job(job_id, now=None):
    """The serialized row and the loaded job row, or (None, None)."""
    db.session.expire_all()
    found = _shown(db.session.query(ProcessingJob, User.username)
                   .join(User, User.id == ProcessingJob.user_id)
                   .filter(ProcessingJob.id == job_id)).first()
    if found is None:
        return None, None
    job, username = found
    return serialize(job, username, _positions([job]).get(job.id), now), job


def job_row(job_id, now=None):
    """One job as a row of the list, or None when it is gone."""
    row, _job = _job_row_with_job(job_id, now)
    return row


def details(job_id, now=None):
    """One job with its timeline and the other jobs of its recording, or None."""
    now = now or datetime.utcnow()
    row, job = _job_row_with_job(job_id, now)
    if row is None:
        return None
    if job.recording_id is not None:
        query = ProcessingJob.query.filter(ProcessingJob.recording_id == job.recording_id,
                                           ProcessingJob.id != job_id)
    elif job.session_id is not None:
        # A recording-less job (a deferred join part) has no recording to
        # share; its siblings are the jobs of the same session, never every
        # job whose recording_id is NULL.
        query = ProcessingJob.query.filter(ProcessingJob.recording_id.is_(None),
                                           ProcessingJob.session_id == job.session_id,
                                           ProcessingJob.id != job_id)
    else:
        query = None
    others = (_shown(query).order_by(ProcessingJob.created_at.desc(), ProcessingJob.id.desc())
              .limit(20).all() if query is not None else [])
    row['timeline'] = timeline(row)
    row['other_jobs'] = [{
        'id': other.id, 'job_type': other.job_type, 'state': state_of(other),
        'created_at': utc_iso(other.created_at),
        'completed_at': utc_iso(other.completed_at) if other.status not in ACTIVE_JOB_STATES else None,
    } for other in others]
    return row


def timeline(row):
    """The steps of a job, oldest first: queued, the attempts that failed
    before this one, started, the next attempt, the cancel, the end."""
    steps = [{'event': 'queued', 'at': row['created_at']}]
    ended = row['status'] in ('completed', 'failed')
    # One count: the attempt the job is on, or ended with (serialize).
    earlier = row['attempt'] - 1
    if earlier > 0:
        steps.append({'event': 'attempts_failed', 'count': earlier, 'at': None})
    if row['started_at']:
        steps.append({'event': 'started', 'at': row['started_at'], 'attempt': row['attempt']})
    if row['next_attempt_at']:
        steps.append({'event': 'next_attempt', 'at': row['next_attempt_at'], 'attempt': row['attempt']})
    if row['cancel_requested_at']:
        steps.append({'event': 'cancel_requested', 'at': row['cancel_requested_at']})
    if ended and row['completed_at']:
        steps.append({'event': row['status'], 'at': row['completed_at']})
    return steps


# --- the overview ----------------------------------------------------------------------------

def overview(now=None):
    """One card per queue with its counts, ages and state, and the totals. One query."""
    db.session.expire_all()
    now = now or datetime.utcnow()
    pj = ProcessingJob
    day_ago = now - timedelta(hours=24)
    transcription_stuck = now - timedelta(seconds=stuck_after_seconds('transcription'))
    other_stuck = now - timedelta(seconds=OTHER_STUCK_SECONDS)

    def count_if(cond):
        return func.sum(case((cond, 1), else_=0))

    rows = db.session.query(
        pj.job_type, pj.status, func.count(pj.id), func.min(pj.created_at), func.max(pj.started_at),
        func.max(pj.completed_at), count_if(pj.completed_at >= day_ago),
        count_if(pj.started_at < transcription_stuck), count_if(pj.started_at < other_stuck),
        count_if(pj.cancel_requested_at.isnot(None)), count_if(pj.retry_after_at.isnot(None)),
    ).group_by(pj.job_type, pj.status).all()

    cards = {name: {'name': name, 'job_types': jobs_for_queue(name), 'workers': workers(name), 'running': 0, 'canceling': 0, 'waiting': 0,
                    'retrying': 0, 'failed_24h': 0, 'completed_24h': 0, 'stuck': 0,
                    'stuck_after_seconds': stuck_after_seconds(name), 'oldest_waiting_at': None,
                    'last_started_at': None, 'last_ended_at': None}
             for name in QUEUE_ORDER}
    for (job_type, status, count, oldest, started, ended, ended_24h, stuck_long, stuck_short,
         canceling, retrying) in rows:
        queue = queue_name_for(job_type)
        card = cards.get(queue)
        if card is None:
            continue
        count, ended_24h = int(count or 0), int(ended_24h or 0)
        if status == 'processing':
            card['running'] += count
            card['canceling'] += int(canceling or 0)
            card['stuck'] += int((stuck_long if queue == 'transcription' else stuck_short) or 0)
        elif status == 'queued':
            card['waiting'] += count
            card['retrying'] += int(retrying or 0)
            if oldest and (card['oldest_waiting_at'] is None or oldest < card['oldest_waiting_at']):
                card['oldest_waiting_at'] = oldest
        elif status == 'failed':
            card['failed_24h'] += ended_24h
        elif status == 'completed':
            card['completed_24h'] += ended_24h
        if started and (card['last_started_at'] is None or started > card['last_started_at']):
            card['last_started_at'] = started
        if ended and (card['last_ended_at'] is None or ended > card['last_ended_at']):
            card['last_ended_at'] = ended

    queues = []
    for name in QUEUE_ORDER:
        card = cards[name]
        card['state'] = queue_state(card, now)
        card['oldest_waiting_seconds'] = _seconds(now, card['oldest_waiting_at']) if card['waiting'] else None
        for key in ('oldest_waiting_at', 'last_started_at', 'last_ended_at'):
            card[key] = utc_iso(card[key])
        queues.append(card)
    totals = {key: sum(card[key] for card in queues)
              for key in ('running', 'waiting', 'failed_24h', 'completed_24h')}
    return {
        'queues': queues,
        'totals': totals,
        'stalled': any(card['state'] == STALLED for card in queues),
        'server_time': utc_iso(now),
    }


def queue_state(card, now):
    """idle, working, backlog or stalled, by the rules of the module docstring.
    card: running, waiting, workers, stuck, oldest_waiting_at, last_started_at,
    last_ended_at (naive UTC)."""
    running, waiting = card['running'], card['waiting']
    if not running and not waiting:
        return IDLE
    if waiting:
        moments = [m for m in (card['last_started_at'], card['last_ended_at'], card['oldest_waiting_at']) if m]
        quiet = moments and (now - max(moments)).total_seconds() >= STALL_SECONDS
        if quiet and (running < card['workers'] or card['stuck'] > 0):
            return STALLED
        oldest = card['oldest_waiting_at']
        if waiting > BACKLOG_FACTOR * card['workers'] or (
                oldest is not None and (now - oldest).total_seconds() > BACKLOG_WAIT_SECONDS):
            return BACKLOG
    return WORKING
