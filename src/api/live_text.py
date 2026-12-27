"""Live text of a running recording, for the recorder in the web app.

POST /live-text starts one, POST /live-text/<id>/pieces/<n> adds the sound of
a few seconds and answers with its text, POST /live-text/<id>/end marks the
recording as stopped, POST /live-text/<id>/chat answers a question about the
text so far, and DELETE /live-text/<id> removes the text. API tokens
read the text through /api/v1/live-text (src/api/api_v1.py).
"""

import json
from datetime import datetime

from flask import Blueprint, Response, current_app, jsonify, request
from flask_login import current_user, login_required

from src.database import db
from src.services import live_text, live_transcript
from src.services.folder_assign import folders_enabled
from src.services.recording_ingestion import select_tags_and_folder
from src.utils.localization import api_error
from src.utils.request_body import is_db_id, json_object_body

live_text_bp = Blueprint('live_text', __name__)
FAILURE_STATUS = {'live_text_budget_used': 403, 'live_text_timeout': 504}
MAX_NOTES_CHARS = 200_000
MAX_HINT_CHARS = 10_000
MAX_MODEL_CHARS = 255
MAX_TAGS = 50


@live_text_bp.url_value_preprocessor
def _bound_piece(endpoint, values):
    # A body sent in chunks has no Content-Length. Set before Flask-WTF can
    # read the body (as in src/api/attachments.py).
    if endpoint == 'live_text.add_live_text_piece':
        request.max_content_length = live_text.MAX_PIECE_BYTES


@live_text_bp.route('/live-text', methods=['POST'])
@login_required
def start_live_text():
    """Start the live text of a recording.

    All fields are optional: language, hotwords, initial_prompt,
    transcription_model, tag_ids and folder_id, as chosen for the recording
    so far. The live text is made with the settings the recording would get.
    """
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    options = {name: data.get(name) for name in ('language', 'hotwords', 'initial_prompt', 'transcription_model')}
    for name, value in options.items():
        if value is not None and not isinstance(value, str):
            return jsonify(api_error('field_must_be_string', field=name)), 400
        if value and (len(value) > (MAX_MODEL_CHARS if name == 'transcription_model' else MAX_HINT_CHARS)
                      or '\0' in value):
            return jsonify(api_error('live_text_invalid_options')), 400
    tag_ids, folder_id = data.get('tag_ids') or [], data.get('folder_id')
    if not isinstance(tag_ids, list) or len(tag_ids) > MAX_TAGS or not all(is_db_id(i) for i in tag_ids) \
            or folder_id is not None and not is_db_id(folder_id):
        return jsonify(api_error('live_text_invalid_options')), 400
    if not live_text.enabled():
        return jsonify(api_error('live_text_disabled')), 403
    # A tag or folder the user may not use is left out, as for an upload.
    chosen = select_tags_and_folder(
        form={'folder_id': folder_id, **{f'tag_ids[{n}]': tag for n, tag in enumerate(tag_ids)}}, owner=current_user)
    live = live_text.start(current_user, options, tags=chosen.selected_tags,
                           folder=chosen.selected_folder if folders_enabled() else None)
    if live is None:
        return jsonify(api_error('live_text_too_many')), 409
    return jsonify({'id': live.id, 'max_piece_seconds': live_text.MAX_PIECE_SECONDS,
                    'used_as_transcript': live_transcript.enabled()}), 201


@live_text_bp.route('/live-text/<string:live_id>/pieces/<int:number>', methods=['POST'])
@login_required
def add_live_text_piece(live_id, number):
    """Transcribe one piece: a mono 16-bit 16 kHz WAV file as the raw body.

    start_ms in the query is the position of the piece in the recording. A
    number that was received before is answered with the stored text. A 503
    means that the same piece can be sent again.
    """
    live = live_text.owned(current_user, live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    if live.ended_at is not None:
        return jsonify(api_error('live_text_ended')), 409
    if not live_text.enabled():
        return jsonify(api_error('live_text_disabled')), 403
    start_ms = request.args.get('start_ms', type=int)
    if start_ms is None or not 0 <= start_ms <= live_text.MAX_START_MS or not 1 <= number <= 1_000_000:
        return jsonify(api_error('live_text_invalid_piece')), 400
    if (request.content_length or 0) > live_text.MAX_PIECE_BYTES:
        return jsonify(api_error('live_text_invalid_piece')), 413
    if number <= live.piece_count:
        return _text(live, live_text.segments_of(live, piece=number))
    data = request.get_data(cache=False)
    try:
        data, seconds = live_text.read_piece(data)
    except live_text.PieceError:
        return jsonify(api_error('live_text_invalid_piece')), 400
    try:
        rows = live_text.add_piece(live, number, data, seconds, start_ms)
    except live_text.ServiceBusy:
        response = jsonify(api_error('live_text_busy'))
        response.headers['Retry-After'] = '5'
        return response, 503
    except Exception as e:
        db.session.rollback()
        code = live_text.failure_code(e)
        return jsonify(api_error(code)), FAILURE_STATUS.get(code, 502)
    if rows is None:
        live = live_text.owned(current_user, live_id)
        if live is None:
            return jsonify(api_error('live_text_not_found')), 404
        return _text(live, live_text.segments_of(live, piece=number))
    return _text(live, rows)


def _text(live, rows):
    return jsonify({'segments': [row.to_dict() for row in rows], 'speakers': live_text.names_of(live)})


@live_text_bp.route('/live-text/<string:live_id>/end', methods=['POST'])
@login_required
def end_live_text(live_id):
    """Mark the recording as stopped. The text stays readable for a day."""
    live = live_text.owned(current_user, live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    if live.ended_at is None:
        live.ended_at = live.last_seen_at = datetime.utcnow()
        db.session.commit()
    return '', 204


@live_text_bp.route('/live-text/<string:live_id>', methods=['DELETE'])
@login_required
def delete_live_text(live_id):
    """Remove the text, when the recording is uploaded or discarded."""
    live = live_text.owned(current_user, live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    live_text.remove(live)
    return '', 204


@live_text_bp.route('/live-text/<string:live_id>/chat', methods=['POST'])
@login_required
def chat_live_text(live_id):
    """Answer a question about the text so far, as an event stream like /chat.

    notes are the notes of the recording screen, which are not saved yet.
    """
    from src.services.assistant_events import panel_history, recording_events, serialize_event
    from src.services.llm import (TokenBudgetExceeded, call_chat_completion, get_chat_config,
                                  process_streaming_with_thinking)
    from src.services.llm_config import is_configured
    from src.services.llm_settings import get_temperature
    from src.services.recording_chat import build_chat_messages
    from src.utils.assistant_limits import checked_history, checked_question, history_trimmed_event
    from src.utils.error_text import describe_error
    from src.utils.localization import request_language

    data, body_error = json_object_body()
    if body_error:
        return body_error
    live = live_text.owned(current_user, live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    if not live_text.enabled():
        return jsonify(api_error('live_text_disabled')), 403
    question, message_error = checked_question(data.get('message'), api_error('no_message_provided'))
    if message_error:
        return jsonify(message_error), 400
    history, bad_history = checked_history(data.get('message_history', []))
    if bad_history:
        return jsonify(bad_history), 400
    notes = data.get('notes')
    if notes is not None and not isinstance(notes, str):
        return jsonify(api_error('field_must_be_string', field='notes')), 400
    transcript = live_text.transcript_for_chat(live, (notes or '')[:MAX_NOTES_CHARS])
    if not transcript.transcription:
        return jsonify(api_error('live_text_empty')), 409
    if not is_configured('chat'):
        return jsonify(api_error('chat_client_not_configured')), 503

    notice = history_trimmed_event(data.get('message_history', []), history, request_language())
    messages, segments = build_chat_messages(transcript, current_user, question, panel_history(history),
                                             with_sources=True)
    app, user_id, temperature = current_app._get_current_object(), current_user.id, get_temperature('chat')
    db.session.commit()

    def generate():
        with app.app_context():
            try:
                answer = call_chat_completion(messages, temperature=temperature, stream=True, user_id=user_id,
                                              operation_type='chat')
                stream = process_streaming_with_thinking(answer, user_id=user_id, operation_type='chat',
                                                         model_name=get_chat_config()['model_name'], app=app)
                if notice:
                    yield serialize_event(notice)
                for event in recording_events(stream, segments):
                    yield serialize_event(event)
            except TokenBudgetExceeded as e:
                yield serialize_event({'error': str(e), 'budget_exceeded': True})
            except Exception as e:
                app.logger.error(f"Live text chat failed: {describe_error(e)}")
                unreachable = any(word in str(e).lower() for word in ('connect', 'refused'))
                yield serialize_event(api_error('llm_connection_failed' if unreachable else 'chat_error'))

    return Response(generate(), mimetype='text/event-stream')
