"""In-app notification endpoints.

Everything here is scoped to the signed-in user. There is no admin view of
somebody else's notices: instance-level notices are fanned out to each admin
at raise time, so an admin reads their own copy.
"""

from flask import Blueprint, jsonify
from flask_login import login_required, current_user

from src.services import notifications as notification_service
from src.services.notice_conditions import refresh_for
from src.utils.localization import api_error
from src.utils.request_body import is_int_list, json_object_body

notifications_bp = Blueprint('notifications', __name__)


@notifications_bp.route('/api/notifications', methods=['GET'])
@login_required
def list_notifications():
    """The dropdown's contents, plus the badge count in the same response.

    Returned together so opening the panel does not need a second request and
    cannot show a list that disagrees with the badge beside it.
    """
    refresh_for(current_user)
    notices = notification_service.active_for(current_user)
    return jsonify({
        'notifications': [n.to_dict() for n in notices],
        **_counts(),
    })


@notifications_bp.route('/api/notifications/count', methods=['GET'])
@login_required
def notification_count():
    """The badge, and whether the menu shows the section. Polled, so it
    stays cheap: the budget sums run only for a user with a budget."""
    refresh_for(current_user)
    return jsonify(_counts())


def _counts():
    """The counts every response has: unread for the badge, active for
    whether the menu shows the section."""
    return {
        'unread_count': notification_service.unread_count(current_user),
        'active_count': notification_service.active_count(current_user),
    }


@notifications_bp.route('/api/notifications/read', methods=['POST'])
@login_required
def mark_notifications_read():
    """Mark the given ids read, or everything when none are given."""
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    ids = data.get('ids')
    # A list of ids in the column range, checked before the update (#687)
    if ids is not None and not is_int_list(ids):
        return jsonify(api_error('invalid_ids_list')), 400

    marked = notification_service.mark_read(current_user, ids)
    return jsonify({
        'marked': marked,
        **_counts(),
    })


@notifications_bp.route('/api/notifications/<int:notification_id>', methods=['DELETE'])
@login_required
def dismiss_notification(notification_id):
    """Clear one notice away.

    404 rather than 403 when it belongs to somebody else: whether an id exists
    is not something to confirm to a user who does not own it.
    """
    if not notification_service.dismiss(current_user, notification_id):
        return jsonify(api_error('notification_not_found')), 404
    return jsonify({
        'dismissed': notification_id,
        **_counts(),
    })
