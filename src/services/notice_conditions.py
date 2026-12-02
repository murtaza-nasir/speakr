"""The notices about a user's own recordings, budgets and shares.

Three kinds are raised here, next to the instance notices of the admins:

- a recording whose transcription or summary failed (recording.failed);
- a monthly token or transcription budget over 80% or used up (budget.*);
- recordings another user shared with you, one notice per person
  (share.received).

Each kind has one producer and one place that ends it:

- A failure is raised by the job queue's failure fan-out, beside its webhook
  and email, and ended by the next job of the recording that succeeds.
- A share is raised by a session hook on every InternalShare written, in the
  transaction of the share, whichever code path adds it.
- refresh_for(), called by the notification endpoints before they answer,
  raises and ends the budget notices (usage is recorded in many places) and
  ends the notices whose recording was deleted, processed again or
  unshared. No code path that deletes, reprocesses or unshares has to know
  about notices.

All rows are written through notifications.upsert().
"""

import logging

from sqlalchemy import event
from sqlalchemy.orm import Session

from src.database import db
from src.models import InternalShare, Notification, Recording, User
from src.services import notifications as notification_service

logger = logging.getLogger(__name__)

KIND_RECORDING_FAILED = 'recording.failed'
KIND_SHARE_RECEIVED = 'share.received'
KIND_TOKEN_BUDGET = 'budget.token'
KIND_TRANSCRIPTION_BUDGET = 'budget.transcription'
BUDGET_KINDS = (KIND_TOKEN_BUDGET, KIND_TRANSCRIPTION_BUDGET)
CHECKED_KINDS = (KIND_RECORDING_FAILED, KIND_SHARE_RECEIVED) + BUDGET_KINDS

SUMMARY_JOB_TYPES = ('summarize', 'reprocess_summary')
# The recordings one share notice keeps, to count and check them
MAX_SHARE_IDS = 200
BUDGET_WARNING_PERCENT = 80


def _title(recording):
    return (getattr(recording, 'title', None) or getattr(recording, 'original_filename', None)
            or f'#{recording.id}')


def _person(user):
    return (getattr(user, 'name', None) or '').strip() or user.username


# --- failures ------------------------------------------------------------

def failure_key(recording_id):
    return f'{KIND_RECORDING_FAILED}:{recording_id}'


def note_recording_failed(recording, job_type):
    """Tell the owner that processing of a recording failed. Commits."""
    stage = 'summary' if job_type in SUMMARY_JOB_TYPES else 'transcription'
    notification_service.notify(
        KIND_RECORDING_FAILED,
        'notifications.summaryFailed' if stage == 'summary' else 'notifications.transcriptionFailed',
        user_ids=[recording.user_id], level='error',
        params={'title': _title(recording), 'recording_id': recording.id, 'stage': stage},
        link=f'/recordings/{recording.id}', dedupe_key=failure_key(recording.id),
        # Each failure is news, also after the last one was dismissed
        reopen=True)


def note_recording_succeeded(recording_id):
    """A later job on the recording succeeded: its failure notice ends. Commits."""
    notification_service.resolve(failure_key(recording_id))


# --- shares --------------------------------------------------------------

def share_key(owner_id):
    return f'{KIND_SHARE_RECEIVED}:{owner_id}'


def _share_message(params):
    """The message key and link of a share notice with these params."""
    if params.get('count', 0) > 1:
        return 'notifications.recordingsShared', None
    rid = (params.get('recording_ids') or [None])[0]
    return 'notifications.recordingShared', (f'/recordings/{rid}' if rid else None)


def _note_shares(session, owner_id, recipient_id, recording_ids):
    """Count new shares of one person with one recipient into one notice.

    The notice counts while it is unread, so a group tag that shares forty
    recordings raises one notice, not forty. Once read, dismissed or ended,
    the next share starts a new count.
    """
    owner = session.get(User, owner_id)
    if owner is None:
        return
    key = share_key(owner_id)
    notice = session.query(Notification).filter_by(user_id=recipient_id, dedupe_key=key).first()
    counting = notice is not None and notice.is_active and notice.read_at is None
    params = dict(notice.params or {}) if counting else {}
    ids = list(params.get('recording_ids') or [])
    new = [rid for rid in recording_ids if rid not in ids]
    if not new:
        return
    recording = session.get(Recording, new[-1])
    params.update(name=_person(owner), title=_title(recording) if recording else '',
                  count=params.get('count', 0) + len(new),
                  recording_ids=(ids + new)[-MAX_SHARE_IDS:])
    message_key, link = _share_message(params)
    notification_service.upsert(
        recipient_id, KIND_SHARE_RECEIVED, message_key, dedupe_key=key, params=params,
        link=link, existing=notice, reopen=True, session=session)


@event.listens_for(Session, 'before_flush')
def _shares_raise_notices(session, _flush_context, _instances):
    """Every internal share written raises its notice in the same flush.

    The shares of one flush are grouped by owner and recipient first: a
    group tag adds many in one flush, and the notice row of a pair must be
    written once.
    """
    shares = [obj for obj in session.new if isinstance(obj, InternalShare)]
    if not shares:
        return
    pairs = {}
    for share in shares:
        if share.owner_id and share.shared_with_user_id and share.owner_id != share.shared_with_user_id:
            pairs.setdefault((share.owner_id, share.shared_with_user_id), []).append(share.recording_id)
    with session.no_autoflush:
        for (owner_id, recipient_id), recording_ids in pairs.items():
            try:
                _note_shares(session, owner_id, recipient_id, recording_ids)
            except Exception as e:  # a notice never fails a share
                logger.warning('Could not write the share notice for user %s: %s', recipient_id, e)


# --- what still applies --------------------------------------------------

def _budget_message(user, kind):
    """(message_key, level) of a budget over 80% or used up, else None."""
    if kind == KIND_TOKEN_BUDGET:
        budget = user.monthly_token_budget
        if not budget:
            return None
        from src.services.token_tracking import token_tracker
        used = token_tracker.get_monthly_usage(user.id)
        keys = ('notifications.tokenBudgetWarning', 'notifications.tokenBudgetReached')
    else:
        budget = user.monthly_transcription_budget
        if not budget:
            return None
        from src.services.transcription_tracking import transcription_tracker
        used = transcription_tracker.get_monthly_usage(user.id)
        keys = ('notifications.transcriptionBudgetWarning', 'notifications.transcriptionBudgetReached')
    percent = (used or 0) * 100.0 / budget
    if percent >= 100:
        return keys[1], 'error'
    if percent >= BUDGET_WARNING_PERCENT:
        return keys[0], 'warning'
    return None


def _failure_ended(notice):
    params = notice.params or {}
    recording = db.session.get(Recording, params.get('recording_id'))
    if recording is None or recording.user_id != notice.user_id:
        return True
    # A transcription failure ends when the recording is processed again. A
    # summary failure leaves the recording COMPLETED and ends with the next
    # job that succeeds (note_recording_succeeded).
    return params.get('stage') != 'summary' and recording.status != 'FAILED'


def _share_ended(notice):
    """Drop the recordings no longer shared; True when none is left."""
    params = dict(notice.params or {})
    ids = params.get('recording_ids') or []
    if not ids:
        return True
    still = {rid for (rid,) in db.session.query(InternalShare.recording_id).filter(
        InternalShare.shared_with_user_id == notice.user_id,
        InternalShare.recording_id.in_(ids))}
    if len(still) == len(set(ids)):
        return False
    if not still:
        return True
    kept = [rid for rid in ids if rid in still]
    params['count'] = max(1, params.get('count', len(ids)) - (len(ids) - len(kept)))
    params['recording_ids'] = kept
    if params['count'] == 1:
        recording = db.session.get(Recording, kept[0])
        if recording is not None:
            params['title'] = _title(recording)
    message_key, link = _share_message(params)
    notification_service.upsert(notice.user_id, notice.kind, message_key,
                                dedupe_key=notice.dedupe_key, params=params, link=link,
                                existing=notice)
    return False


def refresh_for(user):
    """Raise the budget notices of a user and end the notices that no longer
    apply, in one commit. Never raises: the badge answers when a check fails."""
    try:
        rows = (Notification.query
                .filter(Notification.user_id == user.id,
                        Notification.kind.in_(CHECKED_KINDS),
                        Notification.resolved_at.is_(None))
                .all())
        ended = []
        for notice in rows:
            if notice.dismissed_at is not None or notice.kind in BUDGET_KINDS:
                continue
            if notice.kind == KIND_RECORDING_FAILED and _failure_ended(notice):
                ended.append(notice)
            elif notice.kind == KIND_SHARE_RECEIVED and _share_ended(notice):
                ended.append(notice)
        budgets = {n.kind: n for n in rows if n.kind in BUDGET_KINDS}
        for kind in BUDGET_KINDS:
            state = _budget_message(user, kind)
            notice = budgets.get(kind)
            if state is None:
                if notice is not None:
                    ended.append(notice)
            elif notice is None or notice.message_key != state[0]:
                # A warning that became a used-up budget is news again; the
                # same message, shown or dismissed, is left as it is.
                notification_service.upsert(user.id, kind, state[0], level=state[1],
                                            existing=notice)
        for notice in ended:
            notification_service.end(notice)
        if db.session.new or db.session.dirty:
            db.session.commit()
    except Exception as e:
        db.session.rollback()
        logger.warning('Could not refresh the notices of user %s: %s', user.id, e)
