"""Import of the chats a browser tab still holds (temporary).

Before saved chats, a chat with a recording lived in the browser tab only. This
module and its route POST /api/chats/import take such chats over once saved
chats are on. Both, with static/js/modules/composables/chat-import.js, are to be
removed a few releases after the feature.
"""

import logging
import math

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage
from src.services import ambrose_chat_access as chat_access
from src.services import ambrose_chats as chats
from src.utils.request_body import DB_INT_MAX, is_db_id, is_int

logger = logging.getLogger(__name__)

MAX_CHATS = 20
MAX_MESSAGES = 200
MAX_CONTENT_CHARS = 100_000
MAX_SOURCES = 100
MAX_BODY_BYTES = 5 * 1024 * 1024


def _time(value):
    """A time in seconds, or None: a JSON integer can be too large for a float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) and 0 <= value <= DB_INT_MAX else None
    except OverflowError:
        return None


def _source(raw, content):
    """One stored source reference, or None for one that cannot be used."""
    if not isinstance(raw, dict):
        return None
    number = raw.get('n')
    if not is_int(number) or not 1 <= number <= chats.MAX_IMPORTED_SOURCE_N:
        return None
    if raw.get('kind') == 'library':
        recording_id = raw.get('recording_id')
        if not is_db_id(recording_id) or recording_id < 1:
            return None
        return {'n': number, 'kind': 'library', 'recording_id': recording_id, 'seconds': _time(raw.get('seconds'))}
    marker = raw.get('marker')
    if raw.get('kind') != 'segment' or not isinstance(marker, str) or not chats.CITE_RE.fullmatch(marker) \
            or marker not in content:
        return None
    reference = chats.segment_reference(raw)
    reference.update(start_time=_time(raw.get('start_time')), end_time=_time(raw.get('end_time')))
    return {'n': number, 'kind': 'segment', **reference}


def _messages(raw_messages):
    """The checked messages of one chat; ValueError when they are not a list of
    finished questions and answers in turn."""
    if not isinstance(raw_messages, list) or not 2 <= len(raw_messages) <= MAX_MESSAGES or len(raw_messages) % 2:
        raise ValueError
    parsed = []
    for index, raw in enumerate(raw_messages):
        role = 'user' if index % 2 == 0 else 'assistant'
        content = raw.get('content') if isinstance(raw, dict) and raw.get('role') == role else None
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT_CHARS \
                or '\x00' in content:
            raise ValueError
        entry = {'role': role, 'content': content.strip(), 'sources': [], 'activity': None}
        if role == 'assistant':
            raw_sources = raw.get('sources') or []
            if not isinstance(raw_sources, list):
                raise ValueError
            entry['sources'] = [s for s in (_source(r, content) for r in raw_sources[:MAX_SOURCES]) if s]
            if isinstance(raw.get('activity'), str):
                entry['activity'] = raw['activity'].replace('\x00', '').strip()[:240] or None
        parsed.append(entry)
    return parsed


def _create(user, recording_id, parsed):
    chats.check_create_limit(user, 'recording', recording_id)
    now = chats.now()
    numbers = [s['n'] for entry in parsed for s in entry['sources']]
    chat = AmbroseChat(
        user_id=user.id, kind='recording', recording_id=recording_id,
        title=chats.auto_title(parsed[0]['content']), title_source='auto',
        created_at=now, updated_at=now, last_activity_at=now,
        citation_next=min(max(numbers, default=0) + 1, chats.MAX_CITATION_NEXT))
    db.session.add(chat)
    db.session.flush()
    for seq, entry in enumerate(parsed, start=1):
        answer = entry['role'] == 'assistant'
        message = AmbroseChatMessage(
            chat_id=chat.id, seq=seq, role=entry['role'], content=entry['content'], status='complete',
            activity_summary=entry['activity'], sources_json=chats.to_json(entry['sources']) if answer else None,
            created_at=now, updated_at=now, finished_at=now)
        db.session.add(message)
        if answer:
            db.session.flush()
            used = {s['recording_id'] for s in entry['sources'] if s['kind'] == 'library'}
            chat_access.record_use(db.session, message, chat, used | chats.linked_recordings(entry['content']))
    db.session.commit()
    return chat


def _import_one(user, raw_chat):
    """The new chat with its number of messages; ChatError when it is refused."""
    from src.services.recording_access import ASK_MODEL, authorized
    recording_id = raw_chat.get('recording_id')
    if not is_db_id(recording_id) or recording_id < 1:
        raise chats.ChatError('invalid_parameter')
    _, refusal = authorized(recording_id, user, ASK_MODEL)
    if refusal is not None:
        raise chats.ChatError('recording_not_found' if refusal.status == 404 else 'not_authorized')
    try:
        parsed = _messages(raw_chat.get('messages'))
    except ValueError:
        raise chats.ChatError('invalid_parameter') from None
    return _create(user, recording_id, parsed), len(parsed)


def import_chats(user, raw_chats):
    """Import tab chats, each in its own transaction."""
    from src.services import audit
    errors, summaries, messages = [], [], 0
    for index, raw_chat in enumerate(raw_chats):
        try:
            chat, count = _import_one(user, raw_chat)
        except chats.ChatError as error:
            db.session.rollback()
            errors.append({'index': index, 'code': error.code})
            continue
        except Exception as error:
            db.session.rollback()
            logger.error("Saved Ambrose chat import failed for user %s: %s", user.id, type(error).__name__)
            errors.append({'index': index, 'code': 'unexpected_error'})
            continue
        messages += count
        summaries.append(chats.serialize_chat(chat, user, message_count=count, has_active_stream=False))
    try:
        audit.record_in_tx('chat.imported', details={
            'count': len(summaries), 'messages': messages, 'skipped': len(errors)})
        db.session.commit()
    except Exception as error:
        db.session.rollback()
        logger.error("Saved Ambrose chat import audit failed: %s", type(error).__name__)
    return {'imported': len(summaries), 'skipped': len(errors), 'chats': summaries, 'errors': errors}
