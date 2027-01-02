"""Saved Ambrose chats: web API routes and streaming turn setup."""

import re

from flask import Blueprint, Response, current_app, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, OperationalError
from werkzeug.exceptions import RequestEntityTooLarge

from src.api.access_http import authorized_response
from src.config import settings_spec
from src.database import db
from src.models import AmbroseChatMessage
from src.services import ambrose_chat_import as chat_import
from src.services import ambrose_chats as chats
from src.services import llm_config
from src.services.ambrose_answer import AnswerRequest, answer_events
from src.services.ambrose_answer.errors import failure_response
from src.services.ambrose_chat_stream import ChatTurnRecorder
from src.services.assistant_events import serialize_events
from src.services.recording_access import ASK_MODEL
from src.utils import is_transcription_error
from src.utils.assistant_limits import MAX_HISTORY_MESSAGES, checked_question
from src.utils.localization import api_error
from src.utils.rate_limit import make_rate_limit
from src.utils.request_body import DB_INT_MAX, DB_INT_MIN, is_db_id, json_object_body

chats_bp = Blueprint('chats', __name__)

limiter = None
rate_limit = make_rate_limit(lambda: limiter)
SEND_RATE_LIMIT = '60 per minute'
IMPORT_RATE_LIMIT = '10 per minute'


def init_chats_helpers(**kwargs):
    """Initialize extensions from app."""
    global limiter
    limiter = kwargs.get('limiter')


@chats_bp.url_value_preprocessor
def _bound_import(endpoint, values):
    # A body sent in chunks has no Content-Length. Set before Flask-WTF can
    # read the body (as in src/api/live_text.py).
    if endpoint == 'chats.import_chats':
        request.max_content_length = chat_import.MAX_BODY_BYTES


def _user_key():
    return f'saved-chats:{current_user.id}' if current_user.is_authenticated else request.remote_addr

ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()

_SEND_ALLOWED = {'message', 'client_message_id'}
_SEND_HISTORY_KEYS = ('message_history', 'conversation_memory', 'filters')


def _error_response(code, status, **params):
    return jsonify(api_error(code, **params)), status


def _chat_error_response(error):
    return jsonify(api_error(error.code, **error.params)), error.status


def _unexpected_error(error, action):
    """Log a failure by type only and answer the generic error."""
    current_app.logger.error(
        "Saved Ambrose chat %s failed: %s", action, type(error).__name__)
    return _error_response('unexpected_error', 500)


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


def _replay_body(chat, stored):
    """The JSON answer for a question that already has its answer."""
    resolver = chats.SourceResolver(current_user)
    return {
        'replayed': True,
        'chat': chats.serialize_chat(chat, current_user),
        'messages': [chats.serialize_message(message, current_user, resolver)
                     for message in stored if message is not None],
    }


_HISTORY_SOURCE_KEYS = {'library': ('n', 'recording_id'), 'segment': ('n', 'segment_index', 'start_time', 'speaker')}


def _build_history(chat, before_seq, include_activity):
    """The earlier messages for the model, with their numbers: from the end of
    the summarized part on, and only as many as the limits of a request allow."""
    query = AmbroseChatMessage.query.filter(
        AmbroseChatMessage.chat_id == chat.id, AmbroseChatMessage.seq < before_seq)
    if chat.kind == 'ask' and chat.memory_start_seq is not None:
        query = query.filter(AmbroseChatMessage.seq >= chat.memory_start_seq)
    rows = query.order_by(AmbroseChatMessage.seq.desc()).limit(MAX_HISTORY_MESSAGES + 1).all()
    history, seqs = [], []
    for message in reversed(rows):
        if message.status == 'failed' or not (message.content or '').strip():
            continue
        entry = {'role': message.role, 'content': message.content}
        if message.role == 'assistant':
            if include_activity and message.activity_summary:
                entry['activity'] = message.activity_summary
            sources = [{key: source.get(key) for key in _HISTORY_SOURCE_KEYS[source['kind']]}
                       for source in chats.load_json(message.sources_json, [])]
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
        chats.settle_user(current_user)
        items, total = chats.list_chats(
            current_user, kind=kind, recording_id=recording_id, q=query,
            limit=limit, offset=offset)
        return jsonify({
            'chats': chats.serialize_chats(items, current_user),
            'total': total,
            'has_more': offset + len(items) < total,
        })
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception as error:
        return _unexpected_error(error, 'list')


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
    except Exception as error:
        return _unexpected_error(error, 'create')


# -------------------------------------------------------------- get/patch ---


@chats_bp.route('/api/chats/<int:chat_id>', methods=['GET'])
@login_required
def get_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        chats.require_readable(current_user, chat)
        chats.settle_chat(chat.id)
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
    except Exception as error:
        return _unexpected_error(error, 'get')


@chats_bp.route('/api/chats/<int:chat_id>', methods=['PATCH'])
@login_required
def update_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        chats.require_readable(current_user, chat)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        updated = chats.update_chat(current_user, chat.id, data)
        return jsonify({'chat': chats.serialize_chat(updated, current_user)})
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception as error:
        return _unexpected_error(error, 'update')


@chats_bp.route('/api/chats/<int:chat_id>', methods=['DELETE'])
@login_required
def delete_chat(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        chats.delete_chat(current_user, chat.id)
        return jsonify({'deleted': True, 'id': chat_id})
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception as error:
        return _unexpected_error(error, 'delete')


# ------------------------------------------------------------- send/stop ----


@chats_bp.route('/api/chats/<int:chat_id>/messages', methods=['POST'])
@login_required
@rate_limit(SEND_RATE_LIMIT, key_func=_user_key)
def send_message(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if any(key in data for key in _SEND_HISTORY_KEYS):
            return _error_response('history_not_allowed', 400)
        if any(key not in _SEND_ALLOWED for key in data):
            return _error_response('invalid_parameter', 400)
        message, message_error = checked_question(
            data.get('message'), api_error('no_message_provided'))
        if message_error:
            return jsonify(message_error), 400
        client_message_id = data.get('client_message_id')
        if (not isinstance(client_message_id, str) or '\x00' in client_message_id
                or not 8 <= len(client_message_id) <= 64):
            return _error_response('invalid_client_message_id', 400)
        if chat.kind == 'ask' and not ENABLE_INQUIRE_MODE:
            return _error_response('inquire_disabled', 403)
        recording = None
        if chat.kind == 'recording':
            recording, error = authorized_response(chat.recording_id, current_user, ASK_MODEL)
            if error:
                return error
            if not recording.transcription or len(recording.transcription.strip()) < 10:
                return _error_response('no_transcription_for_recording', 400)
            if is_transcription_error(recording.transcription):
                return _error_response('chat_blocked_transcription_failed', 400)
        if not llm_config.is_configured('chat'):
            return _error_response('chat_client_not_configured' if chat.kind == 'recording'
                                   else 'chat_openrouter_not_configured', 503)
        filters = {}
        if chat.kind == 'ask':
            filters = chats.validate_filters(chats.load_json(chat.filters_json, {}))
        turn = _begin_turn(chat.id, message, client_message_id)
        if not isinstance(turn, chats.Turn):
            return jsonify(_replay_body(chat, turn))
        return _answer(chat, recording, filters, turn)
    except chats.ChatError as error:
        db.session.rollback()
        return _chat_error_response(error)
    except Exception as error:
        db.session.rollback()
        return _unexpected_error(error, 'send')


def _begin_turn(chat_id, message, client_message_id):
    """chats.begin_turn(); a second request that stored its question at the
    same moment is seen by a later try (SQLite has no row lock and a stale
    read snapshot can fail the write)."""
    attempts = 3
    for attempt in range(attempts):
        try:
            return chats.begin_turn(current_user, chat_id, message, client_message_id)
        except (IntegrityError, OperationalError):
            db.session.rollback()
            if attempt == attempts - 1:
                raise


def _answer(chat, recording, filters, turn):
    """The event stream of a turn that begin_turn() stored."""
    ask = chat.kind == 'ask'
    surface = 'saved_ask' if ask else 'saved_recording'
    recorder = ChatTurnRecorder(
        current_app._get_current_object(), chat.id, turn.assistant_message_id, current_user.id, chat.kind,
        turn_token=turn.token, prior_citation_next=int(chat.citation_next or 1),
        user_message_id=turn.user_message_id, user_seq=turn.user_seq, assistant_seq=turn.assistant_seq,
        title=chat.title, title_source=chat.title_source)
    try:
        history, recorder.history_seqs = _build_history(chat, turn.user_seq, ask)
        if ask:
            filters = dict(filters, conversation_memory=chat.memory)
        events = answer_events(AnswerRequest(
            surface=surface, target=recording, question=turn.question, history=history,
            filters=filters if ask else None, mode=None, user=current_user,
            on_recordings=recorder.note_recordings))
    except Exception as error:
        db.session.rollback()
        recorder.finalize_before_stream(error)
        payload, status = failure_response(error, surface, target=recording, question=turn.question)
        return jsonify(payload), status
    # The connection goes back to the pool while the answer streams.
    db.session.rollback()
    response = Response(serialize_events(recorder.wrap(events)), mimetype='text/event-stream')
    response.call_on_close(recorder.finalize_on_close)
    return response


@chats_bp.route('/api/chats/<int:chat_id>/stop', methods=['POST'])
@login_required
def stop_message(chat_id):
    try:
        chats.require_enabled(current_user)
        chat = _owned_chat(chat_id)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if any(key != 'message_id' for key in data):
            raise chats.ChatError('invalid_parameter', 400)
        message_id = data.get('message_id')
        if not is_db_id(message_id):
            return _error_response('invalid_message', 400)
        chats.settle_chat(chat.id)
        message = db.session.get(AmbroseChatMessage, message_id)
        if message is None or message.chat_id != chat.id or message.role != 'assistant':
            return _error_response('invalid_message', 400)
        if message.status != 'streaming':
            return jsonify({'stopping': False, 'status': message.status}), 202
        message.stop_requested = True
        db.session.commit()
        return jsonify({
            'stopping': True,
            'message_id': message.id,
            'status': 'streaming',
        }), 202
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception as error:
        return _unexpected_error(error, 'stop')


# ----------------------------------------------------------------- import ---


@chats_bp.route('/api/chats/import', methods=['POST'])
@login_required
@rate_limit(IMPORT_RATE_LIMIT, key_func=_user_key)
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
                or len(raw_chats) > chat_import.MAX_CHATS):
            raise chats.ChatError('invalid_parameter', 400)
        for raw_chat in raw_chats:
            if not isinstance(raw_chat, dict):
                raise chats.ChatError('invalid_parameter', 400)
            if any(key not in ('recording_id', 'messages') for key in raw_chat):
                raise chats.ChatError('invalid_parameter', 400)
        return jsonify(chat_import.import_chats(current_user, raw_chats))
    except RequestEntityTooLarge:
        return _error_response('body_too_large', 413)
    except chats.ChatError as error:
        return _chat_error_response(error)
    except Exception as error:
        return _unexpected_error(error, 'import')
