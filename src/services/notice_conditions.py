"""The notices about a user's own recordings, budgets and shares.

Two kinds are raised here, next to the instance notices of the admins:

- a monthly token or transcription budget over 80% or used up (budget.*);
- recordings another user shared with you, one notice per person
  (share.received);
- a user who asks for the recording of a meeting bot, for the user who answers
  (meeting_bot.question), and the answer, for the user who asked
  (meeting_bot.answer).

A failed transcription or summary has no notice: the processing queue
shows it.

Each kind has one producer and one place that ends it:

- A share is raised by a session hook on every InternalShare written, in the
  transaction of the share, whichever code path adds it.
- A question is raised when it is asked and when another user has to answer it
  (raise_questions), and ends with the answer, which raises a notice of its own.
- refresh_for(), called by the notification endpoints before they answer,
  raises and ends the budget notices (usage is recorded in many places), ends
  the questions that cannot be answered any more, and
  ends the share notices whose recordings were unshared. No code path that
  deletes or unshares has to know about notices.

All rows are written through notifications.upsert().
"""

import logging

from sqlalchemy import event
from sqlalchemy.orm import Session

from src.database import db
from src.models import InternalShare, Notification, Recording, User
from src.services import notifications as notification_service

logger = logging.getLogger(__name__)

KIND_SHARE_RECEIVED = 'share.received'
KIND_TOKEN_BUDGET = 'budget.token'
KIND_TRANSCRIPTION_BUDGET = 'budget.transcription'
BUDGET_KINDS = (KIND_TOKEN_BUDGET, KIND_TRANSCRIPTION_BUDGET)
KIND_QUESTION = 'meeting_bot.question'
KIND_ANSWER = 'meeting_bot.answer'
CHECKED_KINDS = (KIND_SHARE_RECEIVED, KIND_QUESTION) + BUDGET_KINDS

# The recordings one share notice keeps, to count and check them
MAX_SHARE_IDS = 200


def _title(recording):
    return (getattr(recording, 'title', None) or getattr(recording, 'original_filename', None)
            or f'#{recording.id}')


def person_name(user):
    """The name the application shows for a user, never the address."""
    return (getattr(user, 'name', None) or '').strip() or user.username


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
    params.update(name=person_name(owner), title=_title(recording) if recording else '',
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


# --- questions for the recording of a meeting bot ------------------------

def _question_key(request_id):
    return f'{KIND_QUESTION}:{request_id}'


def _platform(bot):
    from src.services.meeting_bots.delivery import PLATFORM_LABELS
    return PLATFORM_LABELS.get(bot.platform, '')


def raise_questions(bot, asked_id=None):
    """Raise a notice of every open question of bot for each user who answers
    it: called when somebody asks (asked_id), and when others answer than before.
    A notice that is there stays as it is. No commit."""
    from src.services.meeting_bots import service as bots
    questions = bots.open_questions(bot)
    if not questions:
        return
    for user in bots.answerers(bot):
        for request, person in questions:
            key = _question_key(request.id)
            notice = Notification.query.filter_by(user_id=user.id, dedupe_key=key).first()
            if notice is None or notice.resolved_at is not None or request.id == asked_id:
                notification_service.upsert(
                    user.id, KIND_QUESTION, 'notifications.meetingBotAsked', dedupe_key=key, existing=notice,
                    params={'name': person_name(person), 'platform': _platform(bot)}, reopen=request.id == asked_id)


def question_ended(request_id):
    """End the notices of a question that was answered or withdrawn. No commit."""
    for notice in Notification.query.filter_by(dedupe_key=_question_key(request_id), resolved_at=None):
        notification_service.end(notice)


def question_answered(bot, request, accepted):
    """Tell the user who asked what the answer is. No commit."""
    question_ended(request.id)
    notification_service.upsert(
        request.user_id, KIND_ANSWER,
        'notifications.meetingBotAccepted' if accepted else 'notifications.meetingBotDeclined',
        params={'platform': _platform(bot)}, dedupe_key=f'{KIND_ANSWER}:{request.id}', reopen=True)


def _ended_questions(user, notices):
    """The notices whose question the user can no longer answer: the bot has no
    recording to give, its row is gone, or somebody else answers now."""
    from src.services.meeting_bots import service as bots
    if not notices:
        return []
    still = {_question_key(request.id) for request, _ in bots.questions_for(user)}
    return [notice for notice in notices if notice.dedupe_key not in still]


# --- what still applies --------------------------------------------------

def _budget_message(user, kind):
    """(message_key, level) of a budget at the warning level or used up, else
    None. The levels are those of src/services/budget.py."""
    from src.services import budget
    if kind == KIND_TOKEN_BUDGET:
        lvl = budget.budget_level(user, budget.TOKENS)
        keys = ('notifications.tokenBudgetWarning', 'notifications.tokenBudgetReached')
    else:
        lvl = budget.budget_level(user, budget.TRANSCRIPTION)
        keys = ('notifications.transcriptionBudgetWarning', 'notifications.transcriptionBudgetReached')
    if lvl == budget.LEVEL_EXCEEDED:
        return keys[1], 'error'
    if lvl == budget.LEVEL_WARNING:
        return keys[0], 'warning'
    return None


def _share_ended(notice):
    """Drop the recordings no longer shared; True when none is left."""
    params = dict(notice.params or {})
    ids = params.get('recording_ids') or []
    if not ids:
        return True
    from src.services.recording_access import still_shared_ids
    still = still_shared_ids(notice.user_id, ids)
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
            if notice.dismissed_at is not None or notice.kind in BUDGET_KINDS or notice.kind == KIND_QUESTION:
                continue
            if notice.kind == KIND_SHARE_RECEIVED and _share_ended(notice):
                ended.append(notice)
        ended += _ended_questions(user, [n for n in rows if n.kind == KIND_QUESTION])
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
