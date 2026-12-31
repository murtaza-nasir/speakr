"""Saved Ambrose chats: storage, limits, lifecycle, and serialization.

No Flask request context is needed here. Callers pass the user and ids; route
gates live in src/api/chats.py. Every delete removes messages before chats so
SQLite behaves like PostgreSQL even without foreign-key actions.
"""

import hashlib
import json
import logging
import math
import re
from datetime import datetime, timedelta

from sqlalchemy import exists, func, or_, select

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage, Recording
from src.services.assistant_events import FilterError, checked_filters
from src.utils import system_settings
from src.utils.request_body import DB_INT_MAX, is_db_id, is_int

logger = logging.getLogger(__name__)

STALE_REASONS = ('trim', 'transcription', 'edit')
EMPTY_CHAT_TTL_HOURS = 24
MAX_ACTIVE_STREAM_MINUTES = 30
MAX_IMPORT_CHATS = 20
MAX_IMPORT_MESSAGES_PER_CHAT = 200
MAX_IMPORT_CONTENT_CHARS = 100_000
TITLE_MAX = 120
AUTO_TITLE_MAX = 72

_CITE_RE = re.compile(r'\[S(\d+)(?:\s+"([^"\]]*)")?\]')
_LIBRARY_RE = re.compile(r'\[([^\]\n]+)\]\((/recordings/(\d+)(?:\?t=(\d+))?)\)')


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


def _now():
    return datetime.utcnow()


def admin_enabled():
    return bool(system_settings.get('enable_persistent_chats'))


def history_days():
    return int(system_settings.get('chat_history_days') or 0)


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


def _queue_filters(raw):
    return validate_filters(raw) if raw is not None else None


def _message_count(chat_id, session=None):
    sess = session or db.session
    return sess.query(AmbroseChatMessage.id).filter_by(chat_id=chat_id).count()


def _has_active_stream(chat_id):
    return db.session.query(AmbroseChatMessage.id).filter_by(
        chat_id=chat_id, role='assistant', status='streaming').first() is not None


def _limit_reached(user, kind, recording_id, exclude_chat_id=None, session=None):
    sess = session or db.session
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
    query = sess.query(model.id).join(
        AmbroseChatMessage, AmbroseChatMessage.chat_id == model.id).filter(*criteria).distinct()
    return query.count() >= limit


def _check_create_limit(user, kind, recording_id, session=None):
    if _limit_reached(user, kind, recording_id, session=session):
        raise ChatError('chat_limit_reached', 409)


def ensure_can_add_message(user, chat, session=None):
    """Check the chat cap before the first message turns a draft into a chat."""
    if _message_count(chat.id, session=session) > 0:
        return
    if _limit_reached(user, chat.kind, chat.recording_id, exclude_chat_id=chat.id, session=session):
        raise ChatError('chat_limit_reached', 409)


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
        stored_filters = _queue_filters(filters)
        if stored_filters is None:
            stored_filters = validate_filters({})
    checked_title = _checked_title(title)
    _check_create_limit(user, kind, recording_id)
    now = _now()
    chat = AmbroseChat(
        user_id=user.id, kind=kind, recording_id=recording_id, title=checked_title,
        title_source='user' if checked_title is not None else 'auto',
        filters_json=json.dumps(stored_filters, ensure_ascii=False, separators=(',', ':')) if kind == 'ask' else None,
        created_at=now, updated_at=now, last_activity_at=now, citation_next=1)
    db.session.add(chat)
    db.session.commit()
    return chat


def get_chat(user, chat_id):
    valid_id = isinstance(chat_id, int) and not isinstance(chat_id, bool)
    chat = db.session.get(AmbroseChat, chat_id) if valid_id else None
    if chat is None or chat.user_id != user.id:
        raise ChatNotFound()
    return chat


def _escaped_like(term):
    value = term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{value.lower()}%'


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
            pattern = _escaped_like(term)
            message_match = exists(select(AmbroseChatMessage.id).where(
                AmbroseChatMessage.chat_id == AmbroseChat.id,
                func.lower(AmbroseChatMessage.content).like(pattern, escape='\\')))
            criteria.append(or_(
                func.lower(func.coalesce(AmbroseChat.title, '')).like(pattern, escape='\\'),
                message_match))
    query = AmbroseChat.query.filter(*criteria)
    total = query.order_by(None).count()
    items = query.order_by(AmbroseChat.pinned.desc(), AmbroseChat.last_activity_at.desc(),
                           AmbroseChat.id.desc()).offset(offset).limit(limit).all()
    return items, total


def rename_chat(user, chat_id, title):
    chat = get_chat(user, chat_id)
    value = _checked_title(title)
    if value is None:
        raise ChatError('invalid_title', 400)
    chat.title = value
    chat.title_source = 'user'
    chat.updated_at = _now()
    db.session.commit()
    return chat


def set_pinned(user, chat_id, pinned):
    if not isinstance(pinned, bool):
        raise ChatError('invalid_parameter', 400)
    chat = get_chat(user, chat_id)
    chat.pinned = pinned
    chat.updated_at = _now()
    db.session.commit()
    return chat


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
        chat.filters_json = json.dumps(new_filters, ensure_ascii=False, separators=(',', ':'))
    chat.updated_at = _now()
    db.session.commit()
    return chat


def _delete_ids(ids, session=None):
    sess = session or db.session
    ids = list(dict.fromkeys(int(i) for i in ids))
    if not ids:
        return 0, 0
    chats = messages = 0
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        messages += sess.query(AmbroseChatMessage).filter(
            AmbroseChatMessage.chat_id.in_(chunk)).delete(synchronize_session='fetch')
        chats += sess.query(AmbroseChat).filter(
            AmbroseChat.id.in_(chunk)).delete(synchronize_session='fetch')
    return chats, messages


def delete_chat(user, chat_id, reason='user'):
    chat = get_chat(user, chat_id)
    kind = chat.kind
    messages = _message_count(chat.id)
    _delete_ids([chat.id])
    if reason == 'user':
        from src.services import audit
        audit.record_in_tx('chat.deleted', details={'kind': kind, 'message_count': messages})
    db.session.commit()
    return 1


def delete_for_recording(recording_id, reason='recording_deleted', session=None):
    sess = session or db.session
    ids = [row[0] for row in sess.query(AmbroseChat.id).filter_by(
        recording_id=recording_id, kind='recording').all()]
    return _delete_ids(ids, session=sess)[0]


def delete_for_recording_recipient(recording_id, user_id, reason='share_revoked', session=None):
    sess = session or db.session
    ids = [row[0] for row in sess.query(AmbroseChat.id).filter_by(
        recording_id=recording_id, user_id=user_id, kind='recording').all()]
    return _delete_ids(ids, session=sess)[0]


def delete_for_user(user_id, reason='account_deleted', session=None):
    sess = session or db.session
    ids = [row[0] for row in sess.query(AmbroseChat.id).filter_by(user_id=user_id).all()]
    return _delete_ids(ids, session=sess)[0]


def mark_stale(recording_id, reason, now=None, session=None):
    if reason not in STALE_REASONS:
        raise ValueError(f'unknown stale reason: {reason}')
    sess = session or db.session
    stamp = now or _now()
    return sess.query(AmbroseChat).filter(
        AmbroseChat.kind == 'recording', AmbroseChat.recording_id == recording_id,
        AmbroseChat.stale_at.is_(None)).update(
            {'stale_at': stamp, 'stale_reason': reason, 'updated_at': stamp},
            synchronize_session=False)


def _recover_streams(now):
    cutoff = now - timedelta(minutes=MAX_ACTIVE_STREAM_MINUTES)
    stopped = AmbroseChatMessage.query.filter(
        AmbroseChatMessage.role == 'assistant', AmbroseChatMessage.status == 'streaming',
        AmbroseChatMessage.updated_at < cutoff, AmbroseChatMessage.stop_requested.is_(True)).update(
            {'status': 'stopped', 'error_code': 'stream_timeout', 'finished_at': now,
             'updated_at': now}, synchronize_session=False)
    interrupted = AmbroseChatMessage.query.filter(
        AmbroseChatMessage.role == 'assistant', AmbroseChatMessage.status == 'streaming',
        AmbroseChatMessage.updated_at < cutoff).update(
            {'status': 'interrupted', 'error_code': 'stream_timeout', 'finished_at': now,
             'updated_at': now}, synchronize_session=False)
    return int(stopped or 0) + int(interrupted or 0)


def recover_stale_streams(now=None):
    stamp = now or _now()
    recovered = _recover_streams(stamp)
    db.session.commit()
    return recovered


def prune(now=None):
    stamp = now or _now()
    result = {'chats': 0, 'empty': 0, 'recovered': 0, 'messages': 0}
    result['recovered'] = _recover_streams(stamp)

    # Recording chats whose recording is gone.
    has_recording = exists(select(Recording.id).where(Recording.id == AmbroseChat.recording_id))
    ids = [row[0] for row in db.session.query(AmbroseChat.id).filter(
        AmbroseChat.kind == 'recording', ~has_recording).all()]
    chats, messages = _delete_ids(ids)
    result['chats'] += chats
    result['messages'] += messages

    # Age retention includes pinned chats.
    days = history_days()
    if days > 0:
        cutoff = stamp - timedelta(days=days)
        ids = [row[0] for row in db.session.query(AmbroseChat.id).filter(
            AmbroseChat.last_activity_at < cutoff).all()]
        chats, messages = _delete_ids(ids)
        result['chats'] += chats
        result['messages'] += messages

    # Empty chats are removed after a day regardless of retention.
    cutoff = stamp - timedelta(hours=EMPTY_CHAT_TTL_HOURS)
    has_messages = exists(select(AmbroseChatMessage.id).where(AmbroseChatMessage.chat_id == AmbroseChat.id))
    ids = [row[0] for row in db.session.query(AmbroseChat.id).filter(
        ~has_messages, AmbroseChat.created_at < cutoff).all()]
    chats, messages = _delete_ids(ids)
    result['empty'] = chats
    result['chats'] += chats
    result['messages'] += messages
    db.session.commit()
    return result


def _visible_recording_ids(user, ids):
    if not ids:
        return set()
    from src.services.recording_access import get_accessible_recording_ids
    accessible = set(get_accessible_recording_ids(user.id))
    return accessible & set(ids)


class _SourceResolver:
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
    sources = load_json(raw, [])
    if not isinstance(sources, list):
        return []
    library_ids = [s.get('recording_id') for s in sources
                   if isinstance(s, dict) and s.get('kind') == 'library'
                   and isinstance(s.get('recording_id'), int)]
    accessible = set()
    titles = {}
    if library_ids:
        accessible, titles = (resolver or _SourceResolver(user)).resolve(library_ids)
    out = []
    for source in sources[:100]:
        if not isinstance(source, dict):
            continue
        kind = source.get('kind')
        if kind == 'library':
            rid = source.get('recording_id')
            available = rid in accessible
            out.append({
                'n': source.get('n'), 'kind': 'library', 'recording_id': rid,
                'seconds': source.get('seconds'), 'title': titles.get(rid) if available else None,
                'available': available,
            })
        else:
            item = {key: source.get(key) for key in (
                'n', 'kind', 'segment_index', 'start_time', 'end_time', 'speaker', 'verified',
                'quote_hash') if key in source}
            item['kind'] = 'segment'
            out.append(item)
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
    steps = load_json(message.steps_json, [])
    payload = {
        'id': message.id,
        'seq': message.seq,
        'role': 'assistant',
        'content': message.content or '',
        'status': message.status,
        'error_code': message.error_code,
        'thinking': message.thinking or '',
        'steps': steps,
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
        resolver = source_resolver or _SourceResolver(user)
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


def normalize_quote(text):
    return re.sub(r'\s+', ' ', text or '').strip().lower()


def quote_hash(text):
    return hashlib.sha256(normalize_quote(text).encode('utf-8')).hexdigest()[:16]


_STATED_TIME_RE = re.compile(r'@\s*(\d+(?::\d{1,2}){0,2})\s*$')


def _stated_seconds(text):
    match = _STATED_TIME_RE.search(text or '')
    if not match:
        return None
    total = 0
    for part in match.group(1).split(':'):
        total = total * 60 + int(part)
    return total


def number_citation_sources(content, observed_sources, prior_next=1):
    """Assign numbers across a chat and return (sources, next_number).

    observed_sources is the list of source events seen while streaming; each
    has the marker text or the marker fields. Segment sources store only the
    reference and quote_hash. Library links in the answer are numbered and
    deduplicated by recording id. Both kinds share one numbered order, taken
    from first occurrence in the final content, matching citations.js.
    """
    text = content or ''
    by_marker = {}
    for source in observed_sources or []:
        if not isinstance(source, dict):
            continue
        marker = source.get('marker')
        if marker:
            by_marker[marker] = source
    numbers = {}
    next_n = int(prior_next or 1)
    stored = []

    def add(key, build):
        nonlocal next_n
        if key in numbers:
            return numbers[key]
        if len(stored) >= 100:
            return None
        numbers[key] = next_n
        entry = build(next_n)
        stored.append(entry)
        next_n += 1
        return numbers[key]

    matches = [(m.start(), 'segment', m) for m in _CITE_RE.finditer(text)]
    matches.extend((m.start(), 'library', m) for m in _LIBRARY_RE.finditer(text))
    matches.sort(key=lambda item: item[0])
    for _pos, kind, match in matches:
        if kind == 'segment':
            quote = match.group(2) or ''
            observed = by_marker.get(match.group(0))
            if observed is None:
                continue
            seg_index = observed.get('segment_index')
            where = seg_index if seg_index is not None else match.group(0)
            key = ('segment', where, normalize_quote(quote))

            def build_segment(n, seg_index=seg_index, observed=observed, quote=quote):
                return {
                    'n': n, 'kind': 'segment', 'segment_index': seg_index,
                    'start_time': observed.get('start_time'),
                    'end_time': observed.get('end_time'),
                    'speaker': observed.get('speaker'),
                    'verified': bool(observed.get('verified')),
                    'quote_hash': quote_hash(quote) if quote else None,
                }
            add(key, build_segment)
        else:
            rid = int(match.group(3))
            seek = int(match.group(4)) if match.group(4) is not None else _stated_seconds(match.group(1))
            key = ('library', rid)

            def build_library(n, rid=rid, seek=seek):
                return {'n': n, 'kind': 'library', 'recording_id': rid, 'seconds': seek}
            add(key, build_library)
    return stored, next_n


def auto_title(question):
    """The stored title of a chat whose title_source is 'auto'."""
    text = re.sub(r'\s+', ' ', question or '').strip()
    if len(text) > AUTO_TITLE_MAX:
        text = text[:AUTO_TITLE_MAX].rstrip()
    return text or None


# ------------------------------------------------------------------ import ---


def _import_messages_payload(raw_messages):
    """Validate one imported chat's messages and sanitize its sources.

    Returns (messages, max_n) or raises ValueError for a malformed chat.
    """
    if not isinstance(raw_messages, list):
        raise ValueError
    length = len(raw_messages)
    if length < 2 or length > MAX_IMPORT_MESSAGES_PER_CHAT or length % 2 != 0:
        raise ValueError
    parsed = []
    max_n = 0
    for index, raw in enumerate(raw_messages):
        if not isinstance(raw, dict):
            raise ValueError
        expected_role = 'user' if index % 2 == 0 else 'assistant'
        if raw.get('role') != expected_role:
            raise ValueError
        content = raw.get('content')
        if not isinstance(content, str) or len(content) > MAX_IMPORT_CONTENT_CHARS:
            raise ValueError
        content = content.strip()
        if not content:
            raise ValueError
        if expected_role == 'user':
            parsed.append({'role': 'user', 'content': content, 'sources': [], 'activity': None})
            continue
        raw_sources = raw.get('sources')
        if raw_sources is None:
            raw_sources = []
        if not isinstance(raw_sources, list):
            raise ValueError
        sources, source_max = _import_sources(raw_sources, content)
        if source_max > max_n:
            max_n = source_max
        activity = raw.get('activity')
        if isinstance(activity, str):
            activity = activity.strip()[:240] or None
        else:
            activity = None
        parsed.append({
            'role': 'assistant', 'content': content,
            'sources': sources, 'activity': activity,
        })
    return parsed, max_n


def _content_quotes(content):
    """Distinct marker quotes per segment, in first-occurrence order."""
    by_index = {}
    for match in _CITE_RE.finditer(content or ''):
        segment_index = int(match.group(1))
        quote = match.group(2) or ''
        candidates = by_index.setdefault(segment_index, [])
        normalized = normalize_quote(quote)
        if all(normalize_quote(existing) != normalized for existing in candidates):
            candidates.append(quote)
    return by_index


def _pick_import_quote(segment_index, raw, candidates, used):
    """Match one source to a quote from the assistant content markers."""
    marker = raw.get('marker')
    if isinstance(marker, str) and marker:
        match = _CITE_RE.fullmatch(marker.strip())
        if match is not None and int(match.group(1)) == segment_index:
            marker_quote = match.group(2) or ''
            normalized = normalize_quote(marker_quote)
            for candidate in candidates:
                if normalize_quote(candidate) == normalized:
                    used.add(normalized)
                    return candidate
        return None
    quote = raw.get('quote')
    if isinstance(quote, str):
        normalized = normalize_quote(quote)
        for candidate in candidates:
            if normalize_quote(candidate) == normalized:
                used.add(normalized)
                return candidate
        return None
    for candidate in candidates:
        normalized = normalize_quote(candidate)
        if normalized not in used:
            used.add(normalized)
            return candidate
    return candidates[0] if candidates else None


def _import_sources(raw_sources, content):
    quotes_by_index = _content_quotes(content)
    used_quotes = {}
    sources = []
    max_n = 0
    for raw in raw_sources:
        if len(sources) >= 100:
            break
        if not isinstance(raw, dict):
            continue
        number = raw.get('n')
        if not is_int(number) or number < 1 or number > DB_INT_MAX - 1:
            continue
        kind = raw.get('kind')
        if kind == 'library' or (kind is None and raw.get('recording_id') is not None):
            recording_id = raw.get('recording_id')
            if not is_db_id(recording_id) or recording_id < 1:
                continue
            entry = {'n': number, 'kind': 'library', 'recording_id': recording_id}
            seconds = raw.get('seconds')
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
                seconds = None
            if seconds is not None and math.isfinite(seconds):
                entry['seconds'] = seconds
            sources.append(entry)
            max_n = max(max_n, number)
            continue
        if kind != 'segment' and not (kind is None and any(
                key in raw for key in ('segment_index', 'start_time', 'speaker'))):
            continue
        segment_index = raw.get('segment_index')
        if isinstance(segment_index, bool) or not isinstance(segment_index, int):
            segment_index = None
        entry = {'n': number, 'kind': 'segment', 'segment_index': segment_index}
        for key in ('start_time', 'end_time'):
            if key in raw:
                value = raw.get(key)
                if (isinstance(value, (int, float)) and not isinstance(value, bool)
                        and math.isfinite(value)):
                    entry[key] = value
        if isinstance(raw.get('speaker'), str):
            entry['speaker'] = raw['speaker'][:120]
        entry['verified'] = bool(raw.get('verified'))
        if segment_index is not None:
            candidates = quotes_by_index.get(segment_index, [])
            used = used_quotes.setdefault(segment_index, set())
            quote = _pick_import_quote(segment_index, raw, candidates, used)
        else:
            quote = None
        entry['quote_hash'] = quote_hash(quote) if quote else None
        sources.append(entry)
        max_n = max(max_n, number)
    return sources, max_n


def _create_imported_chat(user, recording_id, title, parsed, max_n):
    """Create one imported recording chat and its messages in one transaction."""
    if not parsed:
        raise ChatError('invalid_parameter', 400)
    now = _now()
    _check_create_limit(user, 'recording', recording_id)
    chat = AmbroseChat(
        user_id=user.id, kind='recording', recording_id=recording_id, title=title,
        title_source='auto', filters_json=None, created_at=now, updated_at=now,
        last_activity_at=now, citation_next=int(max_n) + 1)
    db.session.add(chat)
    db.session.flush()
    rows = []
    for seq, entry in enumerate(parsed, start=1):
        source_json = None
        if entry['role'] == 'assistant':
            source_json = json.dumps(
                entry['sources'], ensure_ascii=False, separators=(',', ':'))
        rows.append(AmbroseChatMessage(
            chat_id=chat.id, seq=seq, role=entry['role'], content=entry['content'],
            status='complete', error_code=None, thinking=None, steps_json=None,
            steps_label=None, activity_summary=entry.get('activity'),
            agent_step_count=None, keyword_search=False, sources_json=source_json,
            client_message_id=None, stop_requested=False,
            created_at=now, updated_at=now, finished_at=now))
    db.session.add_all(rows)
    db.session.commit()
    return chat


def import_chats(user, raw_chats):
    """Import validated tab chats; each chat commits on its own transaction."""
    imported_count = 0
    imported_messages = 0
    skipped_count = 0
    errors = []
    summaries = []
    for index, raw_chat in enumerate(raw_chats):
        def skip(code):
            nonlocal skipped_count
            skipped_count += 1
            errors.append({'index': index, 'code': code})

        recording_id = raw_chat.get('recording_id')
        if not is_db_id(recording_id) or recording_id < 1:
            skip('invalid_parameter')
            continue
        try:
            parsed, max_n = _import_messages_payload(raw_chat.get('messages'))
        except ValueError:
            skip('invalid_parameter')
            continue
        from src.services.recording_access import ASK_MODEL, authorized
        _, refusal = authorized(recording_id, user, ASK_MODEL)
        if refusal is not None:
            skip('recording_not_found' if refusal.status == 404 else 'not_authorized')
            continue
        try:
            created_chat = _create_imported_chat(
                user, recording_id, auto_title(parsed[0]['content']), parsed, max_n)
        except ChatError as error:
            db.session.rollback()
            skip(error.code)
            continue
        except Exception as error:
            db.session.rollback()
            logger.error("Saved Ambrose chat import failed for user %s: %s",
                         user.id, type(error).__name__)
            skip('unexpected_error')
            continue
        imported_count += 1
        imported_messages += len(parsed)
        summaries.append(serialize_chat(
            created_chat, user, message_count=len(parsed), has_active_stream=False))

    try:
        from src.services import audit
        audit.record_in_tx('chat.imported', details={
            'count': imported_count,
            'messages': imported_messages,
            'skipped': skipped_count,
        })
        db.session.commit()
    except Exception as error:
        db.session.rollback()
        logger.error("Saved Ambrose chat import audit failed: %s", type(error).__name__)
    return {
        'imported': imported_count,
        'skipped': skipped_count,
        'chats': summaries,
        'errors': errors,
    }
