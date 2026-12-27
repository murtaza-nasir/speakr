"""Live text of a running recording, for the recorder in the web app.

POST /live-text starts one, POST /live-text/<id>/pieces/<n> adds the sound of
a few seconds and answers with its text, POST /live-text/<id>/end marks the
recording as stopped, and DELETE /live-text/<id> removes the text. API tokens
read the text through /api/v1/live-text (src/api/api_v1.py).
"""

from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from src.database import db
from src.models.live_text import LiveText
from src.services import live_text
from src.utils.localization import api_error
from src.utils.request_body import json_object_body

live_text_bp = Blueprint('live_text', __name__)


def owned(live_id):
    """The live text of the caller with this id, or None."""
    return LiveText.query.filter_by(id=live_id, user_id=current_user.id).first()


@live_text_bp.route('/live-text', methods=['POST'])
@login_required
def start_live_text():
    """Start the live text of a recording. language is optional."""
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    language = data.get('language')
    if language is not None and not isinstance(language, str):
        return jsonify(api_error('field_must_be_string', field='language')), 400
    language = (language or '').strip().lower()
    if len(language) > 20:
        return jsonify(api_error('field_too_long', field='language', max=20)), 400
    if not live_text.enabled():
        return jsonify(api_error('live_text_disabled')), 403
    live = live_text.start(current_user, language=None if language in ('', 'auto') else language)
    if live is None:
        return jsonify(api_error('live_text_too_many')), 409
    return jsonify({'id': live.id, 'max_piece_seconds': live_text.MAX_PIECE_SECONDS}), 201


@live_text_bp.route('/live-text/<string:live_id>/pieces/<int:number>', methods=['POST'])
@login_required
def add_live_text_piece(live_id, number):
    """Transcribe one piece: a mono 16-bit 16 kHz WAV file as the raw body.

    start_ms in the query is the position of the piece in the recording. A
    number that was received before is answered with the stored text. A 503
    means that the same piece can be sent again.
    """
    live = owned(live_id)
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
        return _text(live_text.segments_of(live, piece=number))
    data = request.get_data(cache=False)
    try:
        seconds = live_text.read_piece(data)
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
        return jsonify(api_error(code)), 403 if code == 'live_text_budget_used' else 502
    if rows is None:
        live = owned(live_id)
        if live is None:
            return jsonify(api_error('live_text_not_found')), 404
        return _text(live_text.segments_of(live, piece=number))
    return _text(rows)


def _text(rows):
    return jsonify({'segments': [row.to_dict() for row in rows]})


@live_text_bp.route('/live-text/<string:live_id>/end', methods=['POST'])
@login_required
def end_live_text(live_id):
    """Mark the recording as stopped. The text stays readable for a day."""
    live = owned(live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    if live.ended_at is None:
        live.ended_at = live.last_seen_at = datetime.utcnow()
        db.session.commit()
    return '', 204


@live_text_bp.route('/live-text/<string:live_id>', methods=['DELETE'])
@login_required
def delete_live_text(live_id):
    """Remove the text, when the recording is discarded or processed without being saved."""
    live = owned(live_id)
    if live is None:
        return jsonify(api_error('live_text_not_found')), 404
    live_text.remove(live)
    return '', 204
