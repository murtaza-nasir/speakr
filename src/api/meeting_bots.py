"""Meeting bot routes (src/services/meeting_bots/service.py holds the rules).

- GET  /api/meeting-bots/config        what the form needs
- POST /api/meeting-bots/detect        {url} -> {platform}
- POST /api/meeting-bots               send a bot -> 201 {bot, joined}; 409
  when one is there already: bot_in_meeting, and with {join: true} the user
  joins the request for it, or bot_ask_first, and with {join: true} the user
  asks for the recording (bot.state asked)
- POST /api/meeting-bots/<id>/answer   {request_id, accept} -> {bot}: the answer
  to a user who asked
- GET  /api/meeting-bots               {bots}: active and ended in the last 7 days
- POST /api/meeting-bots/<id>/leave    {bot}: the bot leaves when nobody else holds it;
  a user who asked withdraws the question, and bot is null
- PUT  /api/meeting-bots/preferences   the user's default bot name and notice
- POST /admin/meeting-bots/test        site admin: a read-only call to the provider
- POST /api/meeting-bots/webhook/<provider>   the provider's signed webhooks

No answer holds the meeting URL or the provider's handle of a bot. Refusals
are api_error() bodies.
"""

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from src.services.meeting_bots import service
from src.services.meeting_bots.service import MeetingBotRefused
from src.utils.localization import api_error, translate
from src.utils.request_body import json_object_body

meeting_bots_bp = Blueprint('meeting_bots', __name__)


def _refused(e):
    return jsonify(e.body or api_error(e.code)), e.status


@meeting_bots_bp.route('/api/meeting-bots/config', methods=['GET'])
@login_required
def meeting_bot_config():
    return jsonify(service.config_for(current_user))


@meeting_bots_bp.route('/api/meeting-bots/detect', methods=['POST'])
@login_required
def detect_meeting_platform():
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        return jsonify({'platform': service.detect(data.get('url'))})
    except MeetingBotRefused as e:
        return _refused(e)


@meeting_bots_bp.route('/api/meeting-bots', methods=['POST'])
@login_required
def send_meeting_bot():
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        bot, joined = service.ask(current_user, data)
        answer = {'bot': service.view_of(current_user, bot.id), 'joined': joined}
    except MeetingBotRefused as e:
        return _refused(e)
    return jsonify(answer), 201


@meeting_bots_bp.route('/api/meeting-bots', methods=['GET'])
@login_required
def list_meeting_bots():
    return jsonify({'bots': [service.view(asked, current_user) for asked in service.bots_for(current_user)]})


@meeting_bots_bp.route('/api/meeting-bots/<int:bot_id>/leave', methods=['POST'])
@login_required
def leave_meeting(bot_id):
    try:
        bot_request = service.leave(current_user, bot_id)
    except MeetingBotRefused as e:
        return _refused(e)
    return jsonify({'bot': service.view(bot_request, current_user) if bot_request is not None else None})


@meeting_bots_bp.route('/api/meeting-bots/<int:bot_id>/answer', methods=['POST'])
@login_required
def answer_meeting_question(bot_id):
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        bot_request = service.answer(current_user, bot_id, data.get('request_id'), data.get('accept'))
    except MeetingBotRefused as e:
        return _refused(e)
    return jsonify({'bot': service.view(bot_request, current_user)})


@meeting_bots_bp.route('/api/meeting-bots/<int:bot_id>/notes', methods=['PUT'])
@login_required
def save_meeting_notes(bot_id):
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        bot_request = service.save_notes(current_user, bot_id, data.get('notes'))
    except MeetingBotRefused as e:
        return _refused(e)
    return jsonify({'bot': service.view(bot_request, current_user)})


@meeting_bots_bp.route('/api/meeting-bots/preferences', methods=['PUT'])
@login_required
def save_meeting_bot_preferences():
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        service.save_preferences(current_user, data)
    except MeetingBotRefused as e:
        return _refused(e)
    return jsonify(service.config_for(current_user))


@meeting_bots_bp.route('/admin/meeting-bots/test', methods=['POST'])
@login_required
def test_meeting_bot_connection():
    """Test connection on the admin page: a read-only call to the provider."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    try:
        provider = service.check_connection()
    except MeetingBotRefused as e:
        return _refused(e)
    label = {'attendee': 'Attendee', 'vexa': 'Vexa'}.get(provider, provider)
    return jsonify({'success': True, 'provider': provider,
                    'message': translate('server.apiMessage.meetingBotConnectionOk', provider=label)})


@meeting_bots_bp.route('/api/meeting-bots/webhook/<provider>', methods=['POST'])
def meeting_bot_webhook(provider):
    """Signed state changes from the provider; no session, CSRF-exempt (src/app.py)."""
    # Refuse a disabled or foreign provider before reading any of the body.
    if not service.webhook_ready(provider):
        return jsonify(api_error('not_configured')), 404
    if request.content_length is not None and request.content_length > service.WEBHOOK_MAX_BODY_BYTES:
        return jsonify(api_error('file_too_large')), 413
    body, too_large = service.read_webhook_body(request.stream)
    if too_large:
        return jsonify(api_error('file_too_large')), 413
    status, code = service.handle_webhook(provider, request.headers, body)
    if code:
        return jsonify(api_error(code)), status
    return jsonify({'ok': True}), status
