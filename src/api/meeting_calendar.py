"""Meeting calendar routes (src/services/meeting_calendar/service.py holds the rules).

- GET    /api/meeting-calendar                       state, settings and coming meetings
- GET    /calendar/microsoft/connect                 to the Microsoft sign-in (Calendars.Read)
- GET    /calendar/microsoft/callback                back from it; to Account settings
- DELETE /api/meeting-calendar                       disconnect
- PUT    /api/meeting-calendar/settings              {mode, keyword}
- PUT    /api/meeting-calendar/meetings/<id>         {choice: auto | on | off}
- POST   /api/meeting-calendar/meetings/<id>/resume  the series gets bots again

A calendar is connected in a browser session only: the connection stays when
an API token expires or is revoked. No answer holds a token or a meeting
link. Refusals are api_error() bodies; the callback answers with a redirect
to the Calendar tab of Account settings, whose address names the result
(?calendar=<code>).
"""

from flask import Blueprint, jsonify, redirect, request, session, url_for
from flask_login import current_user, login_required

from src.services.meeting_calendar import service
from src.services.meeting_calendar.service import CalendarRefused
from src.utils.localization import api_error
from src.utils.request_body import json_object_body
from src.utils.token_auth import browser_session_refusal

meeting_calendar_bp = Blueprint('meeting_calendar', __name__)


def _refused(e):
    return jsonify(api_error(e.code)), e.status


def _account_tab(result):
    return redirect(url_for('auth.account', calendar=result) + '#calendar')


@meeting_calendar_bp.route('/api/meeting-calendar', methods=['GET'])
@login_required
def meeting_calendar_state():
    return jsonify(service.config_for(current_user))


@meeting_calendar_bp.route('/calendar/microsoft/connect', methods=['GET'])
@login_required
def connect_microsoft_calendar():
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    try:
        return redirect(service.start_connect(current_user, session))
    except CalendarRefused as e:
        return _account_tab(e.code)


@meeting_calendar_bp.route('/calendar/microsoft/callback', methods=['GET'])
@login_required
def microsoft_calendar_callback():
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    try:
        service.finish_connect(current_user, request.args, session)
    except CalendarRefused as e:
        return _account_tab(e.code)
    return _account_tab('connected')


@meeting_calendar_bp.route('/api/meeting-calendar', methods=['DELETE'])
@login_required
def disconnect_meeting_calendar():
    if not service.disconnect(current_user):
        return jsonify(api_error('calendar_not_connected')), 404
    return jsonify(service.config_for(current_user))


@meeting_calendar_bp.route('/api/meeting-calendar/settings', methods=['PUT'])
@login_required
def save_meeting_calendar_settings():
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        service.save_settings(current_user, data)
    except CalendarRefused as e:
        return _refused(e)
    return jsonify(service.config_for(current_user))


@meeting_calendar_bp.route('/api/meeting-calendar/meetings/<int:meeting_id>', methods=['PUT'])
@login_required
def set_meeting_calendar_choice(meeting_id):
    data, body_error = json_object_body()
    if body_error:
        return body_error
    try:
        service.set_choice(current_user, meeting_id, data.get('choice'))
    except CalendarRefused as e:
        return _refused(e)
    return jsonify(service.config_for(current_user))


@meeting_calendar_bp.route('/api/meeting-calendar/meetings/<int:meeting_id>/resume', methods=['POST'])
@login_required
def resume_meeting_calendar_series(meeting_id):
    try:
        service.resume_series(current_user, meeting_id)
    except CalendarRefused as e:
        return _refused(e)
    return jsonify(service.config_for(current_user))
