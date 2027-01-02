"""Saved Ambrose chats: storage, limits, lifecycle, and serialization.

No Flask request context is needed here. Callers pass the user and ids; route
gates live in src/api/chats.py. Every delete removes messages before chats so
SQLite behaves like PostgreSQL even without foreign-key actions.
"""

import json
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy import exists, func, or_, select

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage, AmbroseChatRecording, Recording, User
from src.services.assistant_events import FilterError, checked_filters
from src.services.citations import CITE_RE
from src.utils import system_settings
from src.utils.search import text_contains

logger = logging.getLogger(__name__)

STALE_REASONS = ('trim', 'transcription', 'edit')
EMPTY_CHAT_TTL_HOURS = 24
MAX_EMPTY_CHATS = 20
MAX_FILTER_SPEAKERS = 200
MAX_SPEAKER_NAME = 200
# The process that runs an answer refreshes its row this often; a row without
# a refresh for STREAM_DEAD_SECONDS was left by a process that ended.
HEARTBEAT_SECONDS = 20
STREAM_DEAD_SECONDS = 90
MAX_SOURCES = 100
TITLE_MAX = 120
MAX_HISTORY_DAYS = 36500  # a larger number of days has no date
AUTO_TITLE_MAX = 72

# A link to a recording in an answer. The text has no bracket and a bound length,
# so an answer full of opening brackets is read in linear time.
_LIBRARY_RE = re.compile(r'(?<!\[)\[+([^\[\]\n]{1,500})\]\((/recordings/(\d{1,10})(?:\?t=(\d{1,9}))?)\)')


class ChatError(Exception):
    """A service refusal with the API error code and HTTP status."""

    def __init__(self, code, status=400, **params):
        super().__init__(code)
        self.code = code
        self.status = status
        self.params = params


class ChatNotFound(ChatError):
    def __init__(self):
        super().__init__('chat_not_found', 404)


def now():
    return datetime.utcnow()


def to_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def admin_enabled():
    return bool(system_settings.get('enable_persistent_chats'))


def history_days():
    return min(int(system_settings.get('chat_history_days') or 0), MAX_HISTORY_DAYS)


def max_chats_per_recording():
    return int(system_settings.get('max_chats_per_recording') or 0)


def max_ask_chats_per_user():
    return int(system_settings.get('max_ask_chats_per_user') or 0)


def user_enabled(user):
    return user is not None and user.keep_chat_history is not False


def can_use(user):
    return admin_enabled() and user_enabled(user)


def require_enabled(user):
    """Raise the 403 refusal when persistence is off for this user."""
    if not admin_enabled():
        raise ChatError('persistent_chats_disabled', 403)
    if not user_enabled(user):
        raise ChatError('chat_history_disabled', 403)


def chat_history_config(user):
    """The chat history bootstrap state for the templates and routes."""
    admin_on = admin_enabled()
    user_on = user_enabled(user)
    return {
        'adminEnabled': admin_on,
        'userEnabled': user_on,
        'enabled': admin_on and user_on,
        'days': history_days(),
        'userId': user.id if user is not None else None,
    }


def _iso(dt):
    return dt.isoformat() + 'Z' if dt is not None else None


def load_json(raw, default):
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _checked_title(title):
    if title is None:
        return None
    if not isinstance(title, str):
        raise ChatError('invalid_title', 400)
    value = title.strip()
    if not value or len(value) > TITLE_MAX:
        raise ChatError('invalid_title', 400)
    return value


def validate_filters(raw):
    """Validate the six Ask filter fields and return the canonical dict."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ChatError('invalid_parameter', 400)
    try:
        checked = checked_filters(raw, keep_disabled_folders=True)
    except FilterError as error:
        raise ChatError(error.code, 400) from None
    speakers = checked['filter_speakers']
    if len(speakers) > MAX_FILTER_SPEAKERS or any(len(name) > MAX_SPEAKER_NAME for name in speakers):
        raise ChatError('invalid_parameter', 400)
    return {
        'filter_tags': checked['filter_tags'],
        'filter_folders': checked['filter_folders'],
        'filter_speakers': checked['filter_speakers'],
        'filter_recording_ids': checked['filter_recording_ids'],
        'filter_date_from': checked['filter_date_from'].isoformat() if checked['filter_date_from'] else None,
        'filter_date_to': checked['filter_date_to'].isoformat() if checked['filter_date_to'] else None,
    }


def _stored_filters(chat):
    return load_json(chat.filters_json, {}) if chat.kind == 'ask' else None


def _message_count(chat_id):
    return db.session.query(AmbroseChatMessage.id).filter_by(chat_id=chat_id).count()


def _has_active_stream(chat_id):
    return db.session.query(AmbroseChatMessage.id).filter_by(
        chat_id=chat_id, role='assistant', status='streaming').first() is not None


def _lock_user(user):
    """Hold the user's chat cap until the transaction ends.

    Both caps count only the chats of one user, so one lock on the user row
    serializes them across processes. On SQLite the lock is the database
    write lock, taken by an UPDATE that changes no column; elsewhere it is a
    row lock on the user (SELECT ... FOR UPDATE).
    """
    table = User.__table__
    if db.engine.dialect.name == 'sqlite':
        values = {'storage_quota_mb': table.c.storage_quota_mb}
        # An onupdate column would still be written when left out.
        if 'updated_at' in table.c:
            values['updated_at'] = table.c.updated_at
        db.session.execute(table.update().where(table.c.id == user.id).values(values))
    else:
        db.session.query(User.id).filter(User.id == user.id).with_for_update().scalar()


def _limit_reached(user, kind, recording_id, exclude_chat_id=None):
    model = AmbroseChat
    if kind == 'recording':
        limit = max_chats_per_recording()
        if limit <= 0:
            return False
        criteria = [model.user_id == user.id, model.kind == 'recording',
                    model.recording_id == recording_id]
    else:
        limit = max_ask_chats_per_user()
        if limit <= 0:
            return False
        criteria = [model.user_id == user.id, model.kind == 'ask']
    if exclude_chat_id is not None:
        criteria.append(model.id != exclude_chat_id)
    query = db.session.query(model.id).join(
        AmbroseChatMessage, AmbroseChatMessage.chat_id == model.id).filter(*criteria).distinct()
    return query.count() >= limit


def check_create_limit(user, kind, recording_id):
    _lock_user(user)
    if _limit_reached(user, kind, recording_id):
        raise ChatError('chat_limit_reached', 409)


def ensure_can_add_message(user, chat):
    """Check the chat cap before the first message turns a draft into a chat."""
    _lock_user(user)
    if _message_count(chat.id) > 0:
        return
    if _limit_reached(user, chat.kind, chat.recording_id, exclude_chat_id=chat.id):
        raise ChatError('chat_limit_reached', 409)


def _without_messages():
    return ~exists(select(AmbroseChatMessage.id).where(AmbroseChatMessage.chat_id == AmbroseChat.id))


def _drop_old_drafts(user):
    """A chat is created just before its first question. Chats that never got
    one are not listed; only the newest of them are kept until the cleanup."""
    ids = [row[0] for row in db.session.query(AmbroseChat.id).filter(
        AmbroseChat.user_id == user.id, _without_messages()).order_by(
            AmbroseChat.id.desc()).offset(MAX_EMPTY_CHATS - 1).limit(500)]
    delete_ids(ids)


def create_chat(user, kind, recording_id=None, filters=None, title=None):
    if kind not in ('recording', 'ask'):
        raise ChatError('invalid_parameter', 400)
    if kind == 'recording':
        if recording_id is None or isinstance(recording_id, bool) or not isinstance(recording_id, int):
            raise ChatError('invalid_parameter', 400)
        if filters is not None:
            raise ChatError('invalid_parameter', 400)
        stored_filters = None
    else:
        if recording_id is not None:
            raise ChatError('invalid_parameter', 400)
        stored_filters = validate_filters(filters)
    checked_title = _checked_title(title)
    check_create_limit(user, kind, recording_id)
    _drop_old_drafts(user)
    created = now()
    chat = AmbroseChat(
        user_id=user.id, kind=kind, recording_id=recording_id, title=checked_title,
        title_source='user' if checked_title is not None else 'auto',
        filters_json=to_json(stored_filters) if kind == 'ask' else None,
        created_at=created, updated_at=created, last_activity_at=created, citation_next=1)
    db.session.add(chat)
    db.session.commit()
    return chat


def get_chat(user, chat_id):
    valid_id = isinstance(chat_id, int) and not isinstance(chat_id, bool)
    chat = db.session.get(AmbroseChat, chat_id) if valid_id else None
    if chat is None or chat.user_id != user.id:
        raise ChatNotFound()
    return chat


def require_readable(user, chat):
    """A chat about a recording is shown only while its owner can open the recording.
    The chat remains when internal sharing is switched off for everybody, and can be deleted."""
    if chat.recording_id is not None and not _visible_recording_ids(user, [chat.recording_id]):
        raise ChatNotFound()


def recording_ids_with_chats(user, recording_ids):
    """The visible recordings of ``recording_ids`` that hold a chat with messages for ``user``.

    List rows only need to know whether a recording has a saved chat before
    the user opens it, so this mirrors the non-empty rule of :func:`list_chats`
    (chats without messages are ignored) in one query for the whole page.
    """
    if not can_use(user) or not recording_ids:
        return set()
    ids = []
    for value in recording_ids:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            ids.append(value)
    if not ids:
        return set()
    has_messages = exists(select(AmbroseChatMessage.id).where(
        AmbroseChatMessage.chat_id == AmbroseChat.id))
    rows = db.session.query(AmbroseChat.recording_id).filter(
        AmbroseChat.user_id == user.id,
        AmbroseChat.kind == 'recording',
        AmbroseChat.recording_id.in_(ids),
        has_messages).distinct().all()
    return {recording_id for (recording_id,) in rows if recording_id is not None}


def list_chats(user, kind=None, recording_id=None, q=None, limit=50, offset=0):
    criteria = [AmbroseChat.user_id == user.id]
    if kind is not None:
        if kind not in ('recording', 'ask'):
            raise ChatError('invalid_parameter', 400)
        criteria.append(AmbroseChat.kind == kind)
    if recording_id is not None:
        if kind == 'ask':
            raise ChatError('invalid_parameter', 400)
        if isinstance(recording_id, bool) or not isinstance(recording_id, int) or recording_id < 1:
            raise ChatError('invalid_parameter', 400)
        if not _visible_recording_ids(user, [recording_id]):
            return [], 0
        criteria.append(AmbroseChat.recording_id == recording_id)
        criteria.append(AmbroseChat.kind == 'recording')
    elif kind != 'ask':
        about = {rid for (rid,) in db.session.query(AmbroseChat.recording_id).filter(
            AmbroseChat.user_id == user.id, AmbroseChat.recording_id.isnot(None)).distinct()}
        hidden = about - _visible_recording_ids(user, about)
        if hidden:
            criteria.append(or_(AmbroseChat.recording_id.is_(None), AmbroseChat.recording_id.notin_(hidden)))
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 100:
        raise ChatError('invalid_parameter', 400)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ChatError('invalid_parameter', 400)
    has_messages = exists(select(AmbroseChatMessage.id).where(AmbroseChatMessage.chat_id == AmbroseChat.id))
    criteria.append(has_messages)
    if q:
        if not isinstance(q, str) or len(q.strip()) > 200:
            raise ChatError('invalid_parameter', 400)
        term = q.strip()
        if term:
            message_match = exists(select(AmbroseChatMessage.id).where(
                AmbroseChatMessage.chat_id == AmbroseChat.id,
                text_contains(AmbroseChatMessage.content, term)))
            criteria.append(or_(text_contains(AmbroseChat.title, term), message_match))
    query = AmbroseChat.query.filter(*criteria)
    total = query.order_by(None).count()
    items = query.order_by(AmbroseChat.pinned.desc(), AmbroseChat.last_activity_at.desc(),
                           AmbroseChat.id.desc()).offset(offset).limit(limit).all()
    return items, total


def update_chat(user, chat_id, data):
    if not isinstance(data, dict) or not data:
        raise ChatError('no_data_provided', 400)
    allowed = {'title', 'pinned', 'filters'}
    if any(key not in allowed for key in data):
        raise ChatError('invalid_parameter', 400)
    chat = get_chat(user, chat_id)
    new_title = _checked_title(data['title']) if 'title' in data else None
    if 'title' in data and new_title is None:
        raise ChatError('invalid_title', 400)
    if 'pinned' in data and not isinstance(data['pinned'], bool):
        raise ChatError('invalid_parameter', 400)
    new_filters = None
    if 'filters' in data:
        if chat.kind != 'ask':
            raise ChatError('invalid_parameter', 400)
        if _message_count(chat.id) > 0:
            raise ChatError('chat_not_empty', 409)
        new_filters = validate_filters(data['filters'])
    if 'title' in data:
        chat.title = new_title
        chat.title_source = 'user'
    if 'pinned' in data:
        chat.pinned = data['pinned']
    if 'filters' in data:
        chat.filters_json = to_json(new_filters)
    chat.updated_at = now()
    db.session.commit()
    return chat


def delete_messages(condition, session=None):
    """Delete the messages of a condition with what is stored for them; no commit."""
    session = session or db.session
    ids = select(AmbroseChatMessage.id).where(condition)
    session.query(AmbroseChatRecording).filter(
        AmbroseChatRecording.message_id.in_(ids)).delete(synchronize_session='fetch')
    return session.query(AmbroseChatMessage).filter(condition).delete(synchronize_session='fetch')


def delete_ids(ids, session=None):
    """Delete chats with their messages; (chats, messages), no commit."""
    session = session or db.session
    ids = list(ids)
    chats = messages = 0
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        messages += delete_messages(AmbroseChatMessage.chat_id.in_(chunk), session=session)
        chats += session.query(AmbroseChat).filter(AmbroseChat.id.in_(chunk)).delete(synchronize_session='fetch')
    return chats, messages


def _delete_where(session, *criteria):
    session = session or db.session
    return delete_ids([row[0] for row in session.query(AmbroseChat.id).filter(*criteria)], session=session)


def delete_chat(user, chat_id):
    from src.services import audit
    chat = get_chat(user, chat_id)
    kind = chat.kind
    _, messages = delete_ids([chat.id])
    audit.record_in_tx('chat.deleted', details={'kind': kind, 'message_count': messages})
    db.session.commit()


def delete_for_recording(recording_id, session=None):
    """The recording is deleted: the chats about it go for everyone, and the
    answers others got from it as the setting chat_lost_access says."""
    from src.services.ambrose_chat_access import access_lost, forget_id
    deleted = _delete_where(session, AmbroseChat.recording_id == recording_id)[0]
    access_lost(recording_id, session=session)
    forget_id(recording_id, session=session)
    return deleted


def delete_for_recording_recipient(recording_id, user_id, session=None):
    """The same for one person whose share has ended."""
    from src.services.ambrose_chat_access import access_lost
    deleted = _delete_where(session, AmbroseChat.recording_id == recording_id, AmbroseChat.user_id == user_id)[0]
    access_lost(recording_id, user_id, session=session)
    return deleted


def delete_for_user(user_id):
    return _delete_where(None, AmbroseChat.user_id == user_id)[0]


def count_for_user(user_id):
    """Chats with messages, also while saved chats are turned off."""
    return db.session.query(AmbroseChat.id).filter(AmbroseChat.user_id == user_id, ~_without_messages()).count()


# ------------------------------------------------------- changed transcript ---


def _segments_without_speakers(transcription):
    try:
        segments = json.loads(transcription)
    except (TypeError, ValueError):
        return transcription
    if not isinstance(segments, list):
        return segments
    return [{key: value for key, value in segment.items() if not key.startswith('speaker')}
            if isinstance(segment, dict) else segment for segment in segments]


def transcript_changed(recording_id, previous, current, session):
    """Mark the chats of a recording when a change of its transcript can move
    or change a cited passage. A new speaker name does neither."""
    if not current or session.query(AmbroseChat.id).filter_by(recording_id=recording_id).first() is None:
        return
    if not previous:
        mark_stale(recording_id, 'transcription', session=session)
    elif _segments_without_speakers(previous) != _segments_without_speakers(current):
        mark_stale(recording_id, 'edit', session=session)


def mark_stale(recording_id, reason, session=None):
    """The transcript changed now: the times cited in earlier answers may no
    longer match. The chats stay usable."""
    if reason not in STALE_REASONS:
        raise ValueError(f'unknown stale reason: {reason}')
    stamp = now()
    return (session or db.session).query(AmbroseChat).filter(AmbroseChat.recording_id == recording_id).update(
        {'stale_at': stamp, 'stale_reason': reason, 'updated_at': stamp}, synchronize_session=False)


# ------------------------------------------------------------- answer turns ---


class Turn(NamedTuple):
    """The stored question and the empty answer of a turn that starts now."""
    question: str
    user_message_id: int
    user_seq: int
    assistant_message_id: int
    assistant_seq: int
    token: str


def settle_dead_turns(*criteria):
    """Close the answers whose process ended; the number closed, no commit."""
    dead = [AmbroseChatMessage.status == 'streaming',
            AmbroseChatMessage.updated_at < now() - timedelta(seconds=STREAM_DEAD_SECONDS), *criteria]
    if db.session.query(AmbroseChatMessage.id).filter(*dead).first() is None:
        return 0
    closed = 0
    for stopped, status in ((True, 'stopped'), (False, 'interrupted')):
        closed += db.session.query(AmbroseChatMessage).filter(
            *dead, AmbroseChatMessage.stop_requested.is_(stopped)).update(
                {'status': status, 'finished_at': now(), 'updated_at': now()}, synchronize_session=False)
    return closed


def settle_chat(chat_id):
    if settle_dead_turns(AmbroseChatMessage.chat_id == chat_id):
        db.session.commit()


def settle_user(user):
    if settle_dead_turns(AmbroseChatMessage.chat_id.in_(
            select(AmbroseChat.id).where(AmbroseChat.user_id == user.id))):
        db.session.commit()


def answered_turn(chat_id, client_message_id):
    """(question, answer) already stored for the id of a question, or None."""
    question = AmbroseChatMessage.query.filter_by(
        chat_id=chat_id, client_message_id=client_message_id, role='user').first()
    if question is None:
        return None
    return question, AmbroseChatMessage.query.filter_by(
        chat_id=chat_id, role='assistant', seq=question.seq + 1).first()


def _can_run_again(answer):
    """An answer that failed before its first word is run again by a retry."""
    return answer.status in ('failed', 'interrupted') and not (answer.content or '').strip()


def begin_turn(user, chat_id, message, client_message_id):
    """Store a question with its empty answer, in one transaction.

    Returns a Turn, or the stored (question, answer) when the same question was
    sent before and has an answer or gets one now. Raises turn_in_progress while another answer
    runs in the chat.
    """
    settle_chat(chat_id)
    _lock_user(user)
    chat = db.session.query(AmbroseChat).filter_by(id=chat_id).populate_existing().with_for_update().first()
    if chat is None:
        raise ChatNotFound()
    stored = answered_turn(chat_id, client_message_id)
    if stored is None and _has_active_stream(chat_id):
        raise ChatError('turn_in_progress', 409)
    last_seq = db.session.query(func.max(AmbroseChatMessage.seq)).filter_by(chat_id=chat_id).scalar() or 0
    stamp = now()
    token = secrets.token_hex(16)
    if stored is not None:
        question, answer = stored
        if answer is None or answer.seq != last_seq or not _can_run_again(answer):
            return stored
        answer.status = 'streaming'
        answer.error_code = answer.finished_at = None
        answer.stop_requested, answer.turn_token = False, token
        answer.created_at = answer.updated_at = stamp
    else:
        ensure_can_add_message(user, chat)
        question = AmbroseChatMessage(
            chat_id=chat_id, seq=last_seq + 1, role='user', content=message, status='complete',
            client_message_id=client_message_id, created_at=stamp, updated_at=stamp, finished_at=stamp)
        answer = AmbroseChatMessage(
            chat_id=chat_id, seq=last_seq + 2, role='assistant', content='', status='streaming',
            turn_token=token, created_at=stamp, updated_at=stamp)
        db.session.add_all([question, answer])
        if chat.title_source == 'auto' and chat.title is None:
            chat.title = auto_title(message)
    chat.last_activity_at = chat.updated_at = stamp
    db.session.commit()
    return Turn(question=question.content, user_message_id=question.id, user_seq=question.seq,
                assistant_message_id=answer.id, assistant_seq=answer.seq, token=token)


# ------------------------------------------------------------------ cleanup ---


def recover_stale_streams():
    recovered = settle_dead_turns()
    db.session.commit()
    return recovered


def prune():
    """The hourly cleanup."""
    from src.services.ambrose_chat_access import sweep
    result = {'recovered': settle_dead_turns(), 'lost_access': sweep()}
    has_recording = exists(select(Recording.id).where(Recording.id == AmbroseChat.recording_id))
    gone = _delete_where(None, AmbroseChat.kind == 'recording', ~has_recording)
    expired = (0, 0)
    if history_days() > 0:
        # Pinned chats too
        expired = _delete_where(None, AmbroseChat.last_activity_at < now() - timedelta(days=history_days()))
    result['empty'] = _delete_where(
        None, _without_messages(), AmbroseChat.created_at < now() - timedelta(hours=EMPTY_CHAT_TTL_HOURS))[0]
    result['chats'] = gone[0] + expired[0] + result['empty']
    result['messages'] = gone[1] + expired[1]
    db.session.commit()
    return result


def _visible_recording_ids(user, ids):
    if not ids:
        return set()
    from src.services.recording_access import get_accessible_recording_ids
    accessible = set(get_accessible_recording_ids(user.id))
    return accessible & set(ids)


class SourceResolver:
    """Per-request cache of recording access and titles for message sources."""

    def __init__(self, user):
        self.user = user
        self._accessible = None
        self._titles = {}

    def resolve(self, library_ids):
        accessible = self._accessible
        if accessible is None:
            from src.services.recording_access import get_accessible_recording_ids
            accessible = set(get_accessible_recording_ids(self.user.id))
            self._accessible = accessible
        wanted = {rid for rid in library_ids
                  if isinstance(rid, int) and not isinstance(rid, bool) and rid in accessible}
        missing = wanted - set(self._titles)
        if missing:
            rows = db.session.query(Recording.id, Recording.title).filter(
                Recording.id.in_(missing)).all()
            fetched = {rid: title for rid, title in rows}
            for rid in missing:
                self._titles[rid] = fetched.get(rid)
        return accessible, self._titles


def _serialize_sources(raw, user, resolver=None):
    sources = [source for source in load_json(raw, []) if isinstance(source, dict)]
    library_ids = [source['recording_id'] for source in sources if source.get('kind') == 'library']
    accessible, titles = (resolver or SourceResolver(user)).resolve(library_ids) if library_ids else ((), {})
    out = []
    for source in sources:
        if source.get('kind') == 'library':
            available = source['recording_id'] in accessible
            out.append(dict(source, available=available,
                            title=titles.get(source['recording_id']) if available else None))
        else:
            marker = CITE_RE.fullmatch(source.get('marker') or '')
            out.append(dict(source, quote=(marker.group(2) or None) if marker else None))
    return out


def serialize_message(message, user, resolver=None):
    if message.role == 'user':
        return {
            'id': message.id,
            'seq': message.seq,
            'role': 'user',
            'content': message.content or '',
            'status': 'complete',
            'client_message_id': message.client_message_id,
            'created_at': _iso(message.created_at),
            'finished_at': _iso(message.finished_at),
        }
    payload = {
        'id': message.id,
        'seq': message.seq,
        'role': 'assistant',
        'content': message.content or '',
        'status': message.status,
        'error_code': message.error_code,
        'thinking': message.thinking or '',
        'steps': load_json(message.steps_json, []),
        'steps_label': message.steps_label,
        'activity_summary': message.activity_summary,
        'agent_step_count': message.agent_step_count,
        'keyword_search': bool(message.keyword_search),
        'sources': _serialize_sources(message.sources_json, user, resolver),
        'client_message_id': message.client_message_id,
        'created_at': _iso(message.created_at),
        'finished_at': _iso(message.finished_at),
    }
    if message.stop_requested and message.status == 'streaming':
        payload['stop_requested'] = True
    return payload


def serialize_chat(chat, user, with_messages=False, messages=None, has_more_older=False,
                   message_count=None, has_active_stream=None, source_resolver=None):
    count = message_count if message_count is not None else _message_count(chat.id)
    active = has_active_stream if has_active_stream is not None else _has_active_stream(chat.id)
    payload = {
        'id': chat.id,
        'kind': chat.kind,
        'recording_id': chat.recording_id,
        'title': chat.title,
        'title_source': chat.title_source,
        'pinned': bool(chat.pinned),
        'message_count': count,
        'has_active_stream': active,
        'stale_at': _iso(chat.stale_at),
        'stale_reason': chat.stale_reason,
        'created_at': _iso(chat.created_at),
        'updated_at': _iso(chat.updated_at),
        'last_activity_at': _iso(chat.last_activity_at),
        'citation_next': chat.citation_next,
    }
    if chat.kind == 'ask':
        payload['filters'] = _stored_filters(chat)
        payload['memory_start_seq'] = chat.memory_start_seq
        payload['context_usage'] = chat.context_usage
        if with_messages and chat.memory_start_seq is not None:
            payload['memory'] = chat.memory
    if with_messages:
        items = messages
        if items is None:
            items = AmbroseChatMessage.query.filter_by(chat_id=chat.id).order_by(
                AmbroseChatMessage.seq.asc()).all()
        resolver = source_resolver or SourceResolver(user)
        payload['messages'] = [serialize_message(m, user, resolver) for m in items]
        payload['has_more_older'] = bool(has_more_older)
    return payload


def serialize_chats(items, user):
    """Serialize chat summaries with one count and one active-stream query."""
    items = list(items)
    if not items:
        return []
    ids = [chat.id for chat in items]
    counts = dict(db.session.query(
        AmbroseChatMessage.chat_id, func.count(AmbroseChatMessage.id)).filter(
            AmbroseChatMessage.chat_id.in_(ids)).group_by(AmbroseChatMessage.chat_id).all())
    active = {row[0] for row in db.session.query(AmbroseChatMessage.chat_id).filter(
        AmbroseChatMessage.chat_id.in_(ids), AmbroseChatMessage.role == 'assistant',
        AmbroseChatMessage.status == 'streaming').distinct().all()}
    return [serialize_chat(chat, user, message_count=counts.get(chat.id, 0),
                           has_active_stream=chat.id in active) for chat in items]


def segment_reference(source):
    """The stored fields of a cited passage. `marker` is its text in the answer."""
    index = source.get('segment_index')
    speaker = source.get('speaker')
    return {
        'marker': source['marker'],
        'segment_index': index if isinstance(index, int) and not isinstance(index, bool) else None,
        'start_time': source.get('start_time'),
        'end_time': source.get('end_time'),
        'speaker': speaker[:MAX_SPEAKER_NAME] if isinstance(speaker, str) else None,
        'verified': bool(source.get('verified')),
    }


_STATED_TIME_RE = re.compile(r'@\s*(\d+(?::\d{1,2}){0,2})\s*$')


def _stated_seconds(text):
    match = _STATED_TIME_RE.search(text or '')
    if not match:
        return None
    total = 0
    for part in match.group(1).split(':'):
        total = total * 60 + int(part)
    return total


def linked_recordings(content):
    """The ids of the recordings an answer links to."""
    return {int(match.group(3)) for match in _LIBRARY_RE.finditer(content or '')}


def number_citation_sources(content, observed_sources, prior_next=1):
    """Number the citations of an answer; (sources, next number).

    `observed_sources` are the segment references seen while streaming. A
    marker without one is left as text, as in citations.js. A passage is
    listed once per quote and a recording once; both kinds share one order,
    that of their first place in the answer.
    """
    observed = {source['marker']: source for source in observed_sources}
    found = [(match.start(), 'segment', match) for match in CITE_RE.finditer(content)]
    found += [(match.start(), 'library', match) for match in _LIBRARY_RE.finditer(content)]
    stored = {}
    for _, kind, match in sorted(found, key=lambda item: item[0]):
        if len(stored) >= MAX_SOURCES:
            break
        number = prior_next + len(stored)
        if kind == 'segment':
            reference = observed.get(match.group(0))
            if reference is None:
                continue
            index = reference['segment_index']
            quote = ' '.join((match.group(2) or '').split()).lower()
            key = ('segment', index if index is not None else match.group(0), quote)
            stored.setdefault(key, {'n': number, 'kind': 'segment', **reference})
        else:
            seconds = int(match.group(4)) if match.group(4) else _stated_seconds(match.group(1))
            stored.setdefault(('library', match.group(3)), {
                'n': number, 'kind': 'library', 'recording_id': int(match.group(3)), 'seconds': seconds})
    return list(stored.values()), prior_next + len(stored)


def auto_title(question):
    """The stored title of a chat whose title_source is 'auto'."""
    text = re.sub(r'\s+', ' ', question or '').strip()
    if len(text) > AUTO_TITLE_MAX:
        text = text[:AUTO_TITLE_MAX].rstrip()
    return text or None
