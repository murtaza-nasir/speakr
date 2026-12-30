"""Saved Ambrose chats: web API routes and streaming turn setup."""

import json
import math
import re
from datetime import datetime

from flask import Blueprint, Response, current_app, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from src.api.access_http import authorized_response
from src.config import settings_spec
from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage
from src.services import ambrose_chats as chats
from src.services import audit, llm_config
from src.services.ambrose_answer import AnswerRequest, answer_events
from src.services.ambrose_answer.errors import failure_response
from src.services.ambrose_chat_stream import ChatTurnRecorder
from src.services.assistant_events import serialize_events
from src.services.recording_access import ASK_MODEL, VIEW
from src.utils import is_transcription_error
from src.utils.assistant_limits import checked_question
from src.utils.localization import api_error
from src.utils.request_body import (DB_INT_MAX, DB_INT_MIN, is_db_id, is_int,
                                    json_object_body)

chats_bp = Blueprint('chats', __name__)

ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()

_SEND_ALLOWED = {'message', 'client_message_id'}
_SEND_HISTORY_KEYS = ('message_history', 'conversation_memory', 'filters')
_MAX_IMPORT_CONTENT = 100_000


def _error_response(code, status, **params):
    return jsonify(api_error(code, **params)), status


def _chat_error_response(error):
    return jsonify(api_error(error.code, **error.params)), error.status


def _parse_query_int(name, default, low, high):
    raw = request.args.get(name)
    if raw is None:
        return default
    text = raw.strip()
    if not re.fullmatch(r'[+-]?\d+', text):
        raise chats.ChatError('invalid_parameter', 400)
    value = int(text)
    if value < low or (high is not None and value > high):
        raise chats.ChatError('invalid_parameter', 400)
    return value


def _owned_chat(chat_id):
    if not is_db_id(chat_id):
        raise chats.ChatNotFound()
    return chats.get_chat(current_user, chat_id)


def _recording_refusal(chat, effect=ASK_MODEL):
    if chat.kind != 'recording':
        return None
    _, error = authorized_response(chat.recording_id, current_user, effect)
    return error


def _replay_body(chat, client_message_id):
    """The JSON answer for a client_message_id that already has a user row."""
    existing_user = AmbroseChatMessage.query.filter_by(
        chat_id=chat.id, client_message_id=client_message_id, role='user').first()
    if existing_user is None:
        return None
    assistant = AmbroseChatMessage.query.filter(
        AmbroseChatMessage.chat_id == chat.id,
        AmbroseChatMessage.role == 'assistant',
        AmbroseChatMessage.seq > existing_user.seq).order_by(
            AmbroseChatMessage.seq.asc()).first()
    messages = [chats.serialize_message(existing_user, current_user)]
    if assistant is not None:
        messages.append(chats.serialize_message(assistant, current_user))
    return {
        'replayed': True,
        'chat': chats.serialize_chat(chat, current_user),
        'messages': messages,
    }


def _auto_title(question):
    text = re.sub(r'\s+', ' ', question or '').strip()
    if len(text) > chats.AUTO_TITLE_MAX:
        text = text[:chats.AUTO_TITLE_MAX].rstrip()
    return text or None


def _json_load(raw, default):
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _history_sources(raw):
    sources = _json_load(raw, [])
    out = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        number = source.get('n')
        if not is_int(number) or number < 1:
            continue
        if source.get('kind') == 'library' or source.get('recording_id') is not None:
            recording_id = source.get('recording_id')
            if not is_int(recording_id):
                continue
            out.append({'n': number, 'recording_id': recording_id})
            continue
        item = {'n': number, 'segment_index': source.get('segment_index')}
        if 'start_time' in source:
            item['start_time'] = source.get('start_time')
        if 'speaker' in source:
            item['speaker'] = source.get('speaker')
        out.append(item)
    return out


def _usable_message(message):
    if message.role == 'user':
        return message.status == 'complete' and isinstance(message.content, str) and bool(message.content.strip())
    if message.role == 'assistant':
        if message.status not in ('complete', 'stopped', 'truncated', 'interrupted'):
            return False
        return isinstance(message.content, str) and bool(message.content.strip())
    return False


def _build_history(chat, before_seq, memory_start_seq, include_activity):
    query = AmbroseChatMessage.query.filter(
        AmbroseChatMessage.chat_id == chat.id,
        AmbroseChatMessage.seq < before_seq)
    if chat.kind == 'ask' and memory_start_seq is not None:
        query = query.filter(AmbroseChatMessage.seq >= memory_start_seq)
    rows = query.order_by(AmbroseChatMessage.seq.asc()).all()
    history = []
    seqs = []
    for message in rows:
        if not _usable_message(message):
            continue
        entry = {'role': message.role, 'content': message.content}
        if message.role == 'assistant':
            if include_activity and message.activity_summary:
                entry['activity'] = message.activity_summary
            sources = _history_sources(message.sources_json)
            if sources:
                entry['sources'] = sources
        history.append(entry)
        seqs.append(message.seq)
    return history, seqs


# ------------------------------------------------------------------ list ----


@chats_bp.route('/api/chats', methods=['GET'])
@login_required
def list_chats():
    try:
        chats.require_enabled(current_user)
        kind = request.args.get('kind')
        if kind is not None and kind not in ('recording', 'ask'):
            raise chats.ChatError('invalid_parameter', 400)
        recording_id = None
        if request.args.get('recording_id') is not None:
            if kind == 'ask':
                raise chats.ChatError('invalid_parameter', 400)
            recording_id = _parse_query_int('recording_id', None, 1, DB_INT_MAX)
        limit = _parse_query_int('limit', 50, 1, 100)
        offset = _parse_query_int('offset', 0, 0, DB_INT_MAX)
        query = request.args.get('q')
        items, total = chats.list_chats(
            current_user, kind=kind, recording_id=recording_id, q=query,
            limit=limit, offset=offset)
        return jsonify({
            'chats': [chats.serialize_chat(chat, current_user) for chat in items],
            'total': total,
            'has_more': offset + len(items) < total,
        })
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


# ---------------------------------------------------------------- create ----


@chats_bp.route('/api/chats', methods=['POST'])
@login_required
def create_chat():
    try:
        chats.require_enabled(current_user)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if any(key not in {'kind', 'recording_id', 'filters', 'title'} for key in data):
            raise chats.ChatError('invalid_parameter', 400)
        kind = data.get('kind')
        if kind not in ('recording', 'ask'):
            raise chats.ChatError('invalid_parameter', 400)
        if kind == 'ask' and not ENABLE_INQUIRE_MODE:
            return _error_response('inquire_disabled', 403)
        recording_id = data.get('recording_id')
        filters = data.get('filters')
        if kind == 'recording':
            if not is_db_id(recording_id) or recording_id < 1:
                raise chats.ChatError('invalid_parameter', 400)
            if filters is not None:
                raise chats.ChatError('invalid_parameter', 400)
            _, error = authorized_response(recording_id, current_user, ASK_MODEL)
            if error:
                return error
        else:
            if recording_id is not None:
                raise chats.ChatError('invalid_parameter', 400)
        chat = chats.create_chat(
            current_user, kind, recording_id=recording_id if kind == 'recording' else None,
            filters=filters, title=data.get('title'))
        return jsonify({'chat': chats.serialize_chat(chat, current_user)}), 201
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


# -------------------------------------------------------------- get/patch ---


@chats_bp.route('/api/chats/<int:chat_id>', methods=['GET'])
@login_required
def get_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        error = _recording_refusal(chat, VIEW)
        if error:
            return error
        limit = _parse_query_int('limit', 100, 1, 200)
        before_seq = _parse_query_int('before_seq', None, DB_INT_MIN, DB_INT_MAX)
        after_seq = _parse_query_int('after_seq', None, DB_INT_MIN, DB_INT_MAX)
        if before_seq is not None and after_seq is not None:
            raise chats.ChatError('invalid_parameter', 400)
        query = AmbroseChatMessage.query.filter_by(chat_id=chat.id)
        if before_seq is not None:
            rows = query.filter(AmbroseChatMessage.seq < before_seq).order_by(
                AmbroseChatMessage.seq.desc()).limit(limit).all()
            messages = list(reversed(rows))
        elif after_seq is not None:
            messages = query.filter(AmbroseChatMessage.seq > after_seq).order_by(
                AmbroseChatMessage.seq.asc()).limit(limit).all()
        else:
            rows = query.order_by(AmbroseChatMessage.seq.desc()).limit(limit).all()
            messages = list(reversed(rows))
        has_more_older = False
        if messages:
            smallest = messages[0].seq
            has_more_older = db.session.query(AmbroseChatMessage.id).filter(
                AmbroseChatMessage.chat_id == chat.id,
                AmbroseChatMessage.seq < smallest).first() is not None
        payload = chats.serialize_chat(
            chat, current_user, with_messages=True, messages=messages,
            has_more_older=has_more_older)
        page_messages = payload.pop('messages')
        payload.pop('has_more_older', None)
        return jsonify({
            'chat': payload,
            'messages': page_messages,
            'has_more_older': bool(has_more_older),
        })
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


@chats_bp.route('/api/chats/<int:chat_id>', methods=['PATCH'])
@login_required
def update_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        error = _recording_refusal(chat)
        if error:
            return error
        data, body_error = json_object_body()
        if body_error:
            return body_error
        updated = chats.update_chat(current_user, chat.id, data)
        return jsonify({'chat': chats.serialize_chat(updated, current_user)})
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


@chats_bp.route('/api/chats/<int:chat_id>', methods=['DELETE'])
@login_required
def delete_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        error = _recording_refusal(chat)
        if error:
            return error
        chats.delete_chat(current_user, chat.id)
        return jsonify({'deleted': True, 'id': chat_id})
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


# ------------------------------------------------------------- send/stop ----


@chats_bp.route('/api/chats/<int:chat_id>/messages', methods=['POST'])
@login_required
def send_message(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        for key in _SEND_HISTORY_KEYS:
            if key in data:
                return _error_response('history_not_allowed', 400)
        if any(key not in _SEND_ALLOWED for key in data):
            return _error_response('invalid_parameter', 400)
        message, message_error = checked_question(
            data.get('message'), api_error('no_message_provided'))
        if message_error:
            return jsonify(message_error), 400
        client_message_id = data.get('client_message_id')
        if (not isinstance(client_message_id, str)
                or not 8 <= len(client_message_id) <= 64):
            return _error_response('invalid_client_message_id', 400)
        if chat.kind == 'ask' and not ENABLE_INQUIRE_MODE:
            return _error_response('inquire_disabled', 403)
        recording = None
        if chat.kind == 'recording':
            recording, error = authorized_response(chat.recording_id, current_user, ASK_MODEL)
            if error:
                return error
            if chat.stale_at is not None:
                return _error_response('chat_context_stale', 409)
            if not recording.transcription or len(recording.transcription.strip()) < 10:
                return _error_response('no_transcription_for_recording', 400)
            if is_transcription_error(recording.transcription):
                return _error_response('chat_blocked_transcription_failed', 400)
            if not llm_config.is_configured('chat'):
                return _error_response('chat_client_not_configured', 503)
        else:
            if chat.stale_at is not None:
                return _error_response('chat_context_stale', 409)
            if not llm_config.is_configured('chat'):
                return _error_response('chat_openrouter_not_configured', 503)
        replay = _replay_body(chat, client_message_id)
        if replay is not None:
            return jsonify(replay)
        active = AmbroseChatMessage.query.filter_by(
            chat_id=chat.id, role='assistant', status='streaming').first()
        if active is not None:
            return _error_response('turn_in_progress', 409)

        now = datetime.utcnow()
        try:
            locked = db.session.query(AmbroseChat).filter_by(
                id=chat.id).with_for_update().first()
            if locked is None:
                raise chats.ChatNotFound()
            replay = _replay_body(locked, client_message_id)
            if replay is not None:
                db.session.rollback()
                return jsonify(replay)
            active = AmbroseChatMessage.query.filter_by(
                chat_id=locked.id, role='assistant', status='streaming').first()
            if active is not None:
                raise chats.ChatError('turn_in_progress', 409)
            chats.ensure_can_add_message(current_user, locked, session=db.session)
            max_seq = db.session.query(func.coalesce(func.max(AmbroseChatMessage.seq), 0)).filter_by(
                chat_id=locked.id).scalar() or 0
            user_seq = int(max_seq) + 1
            assistant_seq = user_seq + 1
            user_message = AmbroseChatMessage(
                chat_id=locked.id, seq=user_seq, role='user', content=message,
                status='complete', client_message_id=client_message_id,
                created_at=now, updated_at=now, finished_at=now)
            assistant_message = AmbroseChatMessage(
                chat_id=locked.id, seq=assistant_seq, role='assistant', content='',
                status='streaming', thinking='', keyword_search=False,
                stop_requested=False, created_at=now, updated_at=now)
            db.session.add_all([user_message, assistant_message])
            locked.last_activity_at = now
            locked.updated_at = now
            if locked.title_source == 'auto' and locked.title is None:
                locked.title = _auto_title(message)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                fresh = db.session.get(AmbroseChat, chat.id)
                replay = _replay_body(fresh, client_message_id) if fresh is not None else None
                if replay is not None:
                    return jsonify(replay)
                raise
            kind = locked.kind
            title = locked.title
            title_source = locked.title_source
            memory_start_seq = locked.memory_start_seq
            stored_filters = _json_load(locked.filters_json, {}) if kind == 'ask' else {}
            chat_memory = locked.memory
            citation_next = int(locked.citation_next or 1)
            user_message_id = user_message.id
            assistant_message_id = assistant_message.id
            chat_id_value = locked.id
        except chats.ChatError as error:
            db.session.rollback()
            return _chat_error_response(error)
        except Exception:
            db.session.rollback()
            current_app.logger.error(
                "Ambrose chat send setup failed for chat %s", chat.id)
            return _error_response('unexpected_error', 500)

        app = current_app._get_current_object()
        recorder = ChatTurnRecorder(
            app, chat_id_value, assistant_message_id, current_user.id, kind,
            prior_citation_next=citation_next, user_message_id=user_message_id,
            user_seq=user_seq, assistant_seq=assistant_seq, title=title,
            title_source=title_source)
        surface = 'recording_panel' if kind == 'recording' else 'ask'
        try:
            history, history_seqs = _build_history(
                chat, user_seq, memory_start_seq, kind == 'ask')
            recorder.history_seqs = history_seqs
            if kind == 'recording':
                request_obj = AnswerRequest(
                    surface=surface, target=recording, question=message,
                    history=history, filters=None, mode=None, user=current_user)
            else:
                filters = dict(stored_filters)
                filters['conversation_memory'] = chat_memory
                request_obj = AnswerRequest(
                    surface=surface, target=None, question=message,
                    history=history, filters=filters, mode=None, user=current_user)
            events = answer_events(request_obj)
        except Exception as error:
            try:
                db.session.rollback()
            except Exception:
                pass
            recorder.finalize_before_stream(error)
            payload, status = failure_response(
                error, surface,
                target=recording if kind == 'recording' else None,
                question=message)
            return jsonify(payload), status
        try:
            db.session.rollback()
        except Exception:
            pass
        response = Response(serialize_events(recorder.wrap(events)), mimetype='text/event-stream')
        response.call_on_close(recorder.finalize_on_close)
        return response
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


@chats_bp.route('/api/chats/<int:chat_id>/stop', methods=['POST'])
@login_required
def stop_message(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        error = _recording_refusal(chat)
        if error:
            return error
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if any(key != 'message_id' for key in data):
            raise chats.ChatError('invalid_parameter', 400)
        message_id = data.get('message_id')
        if not is_db_id(message_id):
            return _error_response('invalid_message', 400)
        message = db.session.get(AmbroseChatMessage, message_id)
        if message is None or message.chat_id != chat.id or message.role != 'assistant':
            return _error_response('invalid_message', 400)
        if message.status != 'streaming':
            return jsonify({'stopping': False, 'status': message.status}), 202
        message.stop_requested = True
        message.updated_at = datetime.utcnow()
        db.session.commit()
        return jsonify({
            'stopping': True,
            'message_id': message.id,
            'status': 'streaming',
        }), 202
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)


# ----------------------------------------------------------------- import ---


def _import_messages_payload(raw_messages):
    """Validate one imported chat's messages and sanitize its sources.

    Returns (messages, max_n) or raises ValueError for a malformed chat.
    """
    if not isinstance(raw_messages, list):
        raise ValueError
    length = len(raw_messages)
    if length < 2 or length > chats.MAX_IMPORT_MESSAGES_PER_CHAT or length % 2 != 0:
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
        if not isinstance(content, str) or len(content) > _MAX_IMPORT_CONTENT:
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
    for match in chats._CITE_RE.finditer(content or ''):
        segment_index = int(match.group(1))
        quote = match.group(2) or ''
        candidates = by_index.setdefault(segment_index, [])
        normalized = chats.normalize_quote(quote)
        if all(chats.normalize_quote(existing) != normalized for existing in candidates):
            candidates.append(quote)
    return by_index


def _pick_import_quote(segment_index, raw, candidates, used):
    """Match one source to a quote from the assistant content markers."""
    marker = raw.get('marker')
    if isinstance(marker, str) and marker:
        match = chats._CITE_RE.fullmatch(marker.strip())
        if match is not None and int(match.group(1)) == segment_index:
            marker_quote = match.group(2) or ''
            normalized = chats.normalize_quote(marker_quote)
            for candidate in candidates:
                if chats.normalize_quote(candidate) == normalized:
                    used.add(normalized)
                    return candidate
        return None
    quote = raw.get('quote')
    if isinstance(quote, str):
        normalized = chats.normalize_quote(quote)
        for candidate in candidates:
            if chats.normalize_quote(candidate) == normalized:
                used.add(normalized)
                return candidate
        return None
    for candidate in candidates:
        normalized = chats.normalize_quote(candidate)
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
        if not is_int(number) or number < 1:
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
        entry['quote_hash'] = chats.quote_hash(quote) if quote else None
        sources.append(entry)
        max_n = max(max_n, number)
    return sources, max_n


@chats_bp.route('/api/chats/import', methods=['POST'])
@login_required
def import_chats():
    try:
        chats.require_enabled(current_user)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if any(key != 'chats' for key in data):
            raise chats.ChatError('invalid_parameter', 400)
        raw_chats = data.get('chats')
        if (not isinstance(raw_chats, list) or not raw_chats
                or len(raw_chats) > chats.MAX_IMPORT_CHATS):
            raise chats.ChatError('invalid_parameter', 400)
        for raw_chat in raw_chats:
            if not isinstance(raw_chat, dict):
                raise chats.ChatError('invalid_parameter', 400)
            if any(key not in ('recording_id', 'messages') for key in raw_chat):
                raise chats.ChatError('invalid_parameter', 400)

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
            _, refusal = authorized_response(recording_id, current_user, ASK_MODEL)
            if refusal:
                status = refusal[1] if isinstance(refusal, tuple) and len(refusal) > 1 else None
                skip('recording_not_found' if status == 404 else 'not_authorized')
                continue
            auto_title = _auto_title(parsed[0]['content'])
            created_chat = None
            created_id = None
            try:
                created_chat = chats.create_chat(
                    current_user, 'recording', recording_id=recording_id)
                created_id = created_chat.id
                now = datetime.utcnow()
                created_chat.title = auto_title
                created_chat.title_source = 'auto'
                created_chat.citation_next = max_n + 1
                created_chat.created_at = now
                created_chat.updated_at = now
                created_chat.last_activity_at = now
                for seq, entry in enumerate(parsed, start=1):
                    source_json = None
                    if entry['role'] == 'assistant':
                        source_json = json.dumps(
                            entry['sources'], ensure_ascii=False, separators=(',', ':'))
                    db.session.add(AmbroseChatMessage(
                        chat_id=created_id, seq=seq, role=entry['role'],
                        content=entry['content'], status='complete',
                        error_code=None, thinking=None, steps_json=None,
                        steps_label=None,
                        activity_summary=entry.get('activity'),
                        agent_step_count=None, keyword_search=False,
                        sources_json=source_json, client_message_id=None,
                        stop_requested=False, created_at=now, updated_at=now,
                        finished_at=now))
                db.session.commit()
                imported_count += 1
                imported_messages += len(parsed)
                summaries.append(chats.serialize_chat(created_chat, current_user))
            except chats.ChatError as error:
                db.session.rollback()
                if created_id is not None:
                    try:
                        chats.delete_chat(current_user, created_id, reason='import_failed')
                    except Exception:
                        db.session.rollback()
                skip(error.code)
            except Exception:
                db.session.rollback()
                if created_id is not None:
                    try:
                        chats.delete_chat(current_user, created_id, reason='import_failed')
                    except Exception:
                        db.session.rollback()
                skip('invalid_parameter')

        try:
            audit.record_in_tx('chat.imported', details={
                'count': imported_count,
                'messages': imported_messages,
                'skipped': skipped_count,
            })
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.error("Saved Ambrose chat import audit failed")
        return jsonify({
            'imported': imported_count,
            'skipped': skipped_count,
            'chats': summaries,
            'errors': errors,
        })
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception:
        return _error_response('unexpected_error', 500)
