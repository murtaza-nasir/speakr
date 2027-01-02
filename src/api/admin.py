"""
Administrative functions and user management.

This blueprint was auto-generated from app.py route extraction.
"""

import os
import json
from datetime import datetime, timedelta

import httpx
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response, current_app
from flask_login import login_required, current_user, login_user
from wtforms.validators import ValidationError

from src.database import db
from src.models import (Group, GroupMembership, InternalShare, PermissionGrant,
                        ProcessingJob, Recording, SystemSetting, TranscriptChunk,
                        User)
from src.models.recording_status import RUNNING_STATUSES, WAITING_STATUSES
from src.utils.route_errors import internal_error
from src.utils.localization import translate, api_error
from src.utils.security import password_check
from src.utils.request_body import (DB_INT_MAX, bool_field, flag_fields, id_args_error, int_args_error, is_int,
                                    json_object_body)
from src.utils.search import text_contains, text_equals
from src.services.retention import (is_recording_exempt_from_deletion, get_retention_days_for_recording,
                                    process_auto_deletion)
from src.services.embeddings import EMBEDDINGS_AVAILABLE, process_recording_chunks
from src.services.token_tracking import token_tracker
from src.services.transcription_tracking import transcription_tracker
from src.services import budget as budget_owner
from src.services.storage_quota import default_quota_mb, storage_total, storage_used as user_storage_used
from src.services import account_approval, audit, llm_config, login_lock
from src.services.account_access import revoke_api_tokens
from src.services.account_approval import other_admins
from src.services.user_lookup import username_imitates_email
from src.utils.token_auth import browser_session_refusal
from src.auth.permissions import CREATE_GROUPS, set_user_grant, user_has_grant
from src.config import settings_spec
from src.config.startup import get_file_monitor_functions
from src.utils.error_text import describe_error

# Create blueprint
admin_bp = Blueprint('admin', __name__)

# Configuration from environment
ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()

# Global helpers (will be injected from app)
bcrypt = None
csrf = None
limiter = None

def init_admin_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global bcrypt, csrf, limiter
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')



# --- Routes ---

@admin_bp.route('/admin', methods=['GET'])
@login_required
def admin():
    # Check if user is admin OR group admin
    is_team_admin = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).first() is not None

    from src.api.groups import can_create_groups
    may_create_groups = not current_user.is_admin and can_create_groups(current_user)
    if not current_user.is_admin and not is_team_admin and not may_create_groups:
        flash(translate('server.flash.adminAccessDenied'), 'danger')
        return redirect(url_for('recordings.index'))

    # Redirect group admins, and users who may create groups, to their
    # dedicated management page
    if not current_user.is_admin:
        return redirect(url_for('admin.group_management'))

    # Full admins only get here
    user_language = current_user.ui_language if current_user.is_authenticated and current_user.ui_language else 'en'
    return render_template('admin.html',
                         title='Admin Dashboard',
                         admin_title=translate('nav.adminDashboard', user_language),
                         groups_title=translate('nav.groupManagement', user_language),
                         inquire_mode_enabled=ENABLE_INQUIRE_MODE,
                         global_retention_days=_self.GLOBAL_RETENTION_DAYS,
                         is_group_admin_only=False,
                         user_language=user_language)


@admin_bp.route('/group-management', methods=['GET'])
@login_required
def group_management():
    """Dedicated group management page for group admins (non-full admins)
    and for users who may create groups (#576)."""
    # Check if user is a group admin
    is_team_admin = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).first() is not None

    from src.api.groups import can_create_groups
    if not is_team_admin and not current_user.is_admin and not can_create_groups(current_user):
        flash(translate('server.flash.groupAccessDenied'), 'danger')
        return redirect(url_for('recordings.index'))

    # If they're a full admin, redirect to main admin dashboard
    if current_user.is_admin:
        return redirect(url_for('admin.admin'))

    user_language = current_user.ui_language if current_user.is_authenticated and current_user.ui_language else 'en'
    return render_template('group-admin.html',
                         title='Group Management',
                         groups_title=translate('nav.groupManagement', user_language),
                         global_retention_days=_self.GLOBAL_RETENTION_DAYS,
                         user_language=user_language)



def _text_order(column):
    """Order by a text column without regard to case, the same on SQLite and PostgreSQL."""
    def build(descending, _scope):
        lowered = db.func.lower(column)
        return (lowered.desc() if descending else lowered.asc(),), None
    return build


def _flag_order(column):
    """Order by a boolean column; a NULL counts as off, as it is displayed."""
    def build(descending, _scope):
        flag = db.case((column.is_(True), 1), else_=0)
        return (flag.desc() if descending else flag.asc(),), None
    return build


def _id_order(_descending, _scope):
    # The id closes every order, in the requested direction; nothing precedes it here.
    return (), None


def _last_active_order(descending, _scope):
    # A CASE, not NULLS FIRST/LAST: the same order on SQLite and PostgreSQL.
    # Accounts that were never used come first in ascending order (least
    # recently used first) and last in descending order.
    never = db.case((User.last_seen_at.is_(None), 0), else_=1)
    if descending:
        return (never.desc(), User.last_seen_at.desc()), None
    return (never.asc(), User.last_seen_at.asc()), None


def _recording_total_order(aggregate):
    """Order by a total over the recordings of each user.

    The totals are read from one grouped subquery, joined to the user list
    with a LEFT JOIN so that a user without recordings has the total 0. The
    expressions are those of the displayed numbers, so the order and the
    display agree. For a group admin the subquery is limited to the users in
    scope.
    """
    def build(descending, scope):
        totals = db.session.query(
            Recording.user_id.label('user_id'), aggregate.label('total'))
        if scope is not None:
            totals = totals.filter(Recording.user_id.in_(scope))
        totals = totals.group_by(Recording.user_id).subquery('user_recording_totals')
        total = db.func.coalesce(totals.c.total, 0)
        return (total.desc() if descending else total.asc(),), totals
    return build


# The sort keys of GET /admin/users. Each value builds the leading ORDER BY
# expressions and, for the totals, the subquery to join.
USER_LIST_SORTS = {
    'id': _id_order,
    'username': _text_order(User.username),
    'email': _text_order(User.email),
    'is_admin': _flag_order(User.is_admin),
    'can_share_publicly': _flag_order(User.can_share_publicly),
    'recordings_count': _recording_total_order(db.func.count(Recording.id)),
    'storage_used': _recording_total_order(storage_total()),
    'last_active': _last_active_order,
}
# Keys honoured for site admins only, who are the only ones given the value.
USER_LIST_SITE_ADMIN_SORTS = frozenset({'last_active'})


def _user_list_sort(scope=None):
    """The sort of the user list, from ?sort= and ?order=.

    Returns (key, order, order_by, joined): the applied key and direction,
    the ORDER BY expressions and the subquery to LEFT JOIN on its user_id, or
    None. An unknown key, and a key reserved for site admins when requested by
    a group admin, give the order by id. Ties are broken by ascending id, so
    that pages are stable. ``scope`` holds the user ids visible to a group
    admin, None for a site admin.
    """
    descending = (request.args.get('order') or '').lower() == 'desc'
    key = (request.args.get('sort') or '').lower()
    if key not in USER_LIST_SORTS or (
            key in USER_LIST_SITE_ADMIN_SORTS and not current_user.is_admin):
        key = 'id'
    leading, joined = USER_LIST_SORTS[key](descending, scope)
    if key == 'id':
        closing = User.id.desc() if descending else User.id.asc()
    else:
        closing = User.id.asc()
    return key, 'desc' if descending else 'asc', leading + (closing,), joined


@admin_bp.route('/admin/users', methods=['GET'])
@login_required
def admin_get_users():
    # Check if user is admin OR group admin
    is_team_admin = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).first() is not None

    if not current_user.is_admin and not is_team_admin:
        return jsonify(api_error('unauthorized')), 403

    member_ids = None
    if current_user.is_admin:
        base_query = User.query
    else:
        # Group admin (not a site admin): scope to members of the groups this
        # user actually administers. Returning User.query.all() here leaked the
        # entire user directory — every user's email, admin flag, and token /
        # storage budgets — to anyone who administers any single group.
        admined_group_ids = [
            gm.group_id for gm in GroupMembership.query.filter_by(
                user_id=current_user.id, role='admin').all()
        ]
        member_ids = {
            row[0] for row in db.session.query(GroupMembership.user_id)
            .filter(GroupMembership.group_id.in_(admined_group_ids)).all()
        }
        member_ids.add(current_user.id)
        base_query = User.query.filter(User.id.in_(member_ids))

    # Parse pagination params (normalize gracefully).
    page_raw = request.args.get('page', 1, type=int)
    try:
        page = int(page_raw) if page_raw is not None else 1
    except (TypeError, ValueError):
        page = 1
    if page < 1:
        page = 1
    # Clamped like per_page: a page past the column range is an empty page,
    # not an offset that overflows the query (#664)
    page = min(page, DB_INT_MAX)

    # Cap kept high enough for admin tooling/exports while still bounding
    # response size and query cost. Out-of-range values are clamped to the
    # nearest bound instead of silently falling back to the default.
    MAX_PER_PAGE = 1000
    per_page_raw = request.args.get('per_page', 15, type=int)
    try:
        per_page = int(per_page_raw) if per_page_raw is not None else 15
    except (TypeError, ValueError):
        per_page = 15
    if per_page < 1:
        per_page = 15
    elif per_page > MAX_PER_PAGE:
        per_page = MAX_PER_PAGE

    search = (request.args.get('search') or '').strip()

    if search:
        base_query = base_query.filter(db.or_(
            text_contains(User.username, search),
            text_contains(User.email, search),
        ))

    # For site admins only, like the approved field of the answer
    approved_param = request.args.get('approved') if current_user.is_admin else None
    if approved_param == 'false':
        base_query = base_query.filter(User.approved.is_(False))
    elif approved_param == 'true':
        base_query = base_query.filter(User.approved.is_(True))

    total = base_query.count()

    total_pages = (total + per_page - 1) // per_page if total > 0 else 1
    if total_pages < 1:
        total_pages = 1
    if page > total_pages:
        page = total_pages
    if page < 1:
        page = 1

    # The totals are joined for the order only, and only when a total is the
    # sort key; the count above and the other orders read the user table alone.
    sort_key, sort_order, order_by, joined = _user_list_sort(member_ids)
    page_query = base_query
    if joined is not None:
        page_query = page_query.outerjoin(joined, joined.c.user_id == User.id)
    users = (page_query.order_by(*order_by)
             .offset((page - 1) * per_page).limit(per_page).all())

    user_data = []
    # Only a site admin can unlock an account, so only a site admin sees the lock (#529)
    locked_ids = login_lock.locked_user_ids([u.id for u in users]) if current_user.is_admin else set()

    # Aggregate recordings_count and storage_used for the users on the current
    # page only, to keep the page request cheap.
    page_ids = [u.id for u in users]
    if page_ids:
        counts_by_uid = dict(
            db.session.query(Recording.user_id, db.func.count(Recording.id))
            .filter(Recording.user_id.in_(page_ids))
            .group_by(Recording.user_id)
            .all()
        )
        sizes_by_uid = dict(
            db.session.query(Recording.user_id, storage_total())
            .filter(Recording.user_id.in_(page_ids))
            .group_by(Recording.user_id)
            .all()
        )
    else:
        counts_by_uid = {}
        sizes_by_uid = {}

    # Individual create_groups grants, for the site admin's edit dialog (#576)
    create_groups_ids = set()
    if page_ids and current_user.is_admin:
        create_groups_ids = {
            row[0] for row in db.session.query(PermissionGrant.user_id).filter(
                PermissionGrant.permission == CREATE_GROUPS,
                PermissionGrant.user_id.in_(page_ids)).all()
        }

    # The month's usage of the page's users, in two queries
    summaries = budget_owner.usage_summaries(users)
    for user in users:
        recordings_count = counts_by_uid.get(user.id, 0)
        storage_used = sizes_by_uid.get(user.id) or 0

        user_data.append({
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'is_admin': user.is_admin,
            'can_share_publicly': user.can_share_publicly,
            'can_use_meeting_bot': bool(user.can_use_meeting_bot),
            'can_use_voice_identify': bool(user.can_use_voice_identify),
            'recordings_count': recordings_count,
            'storage_used': storage_used,
            'storage_quota_mb': user.storage_quota_mb,
            'storage_level': _storage_level(storage_used, user.storage_quota_mb),
            **_budget_usage_fields(summaries[user.id]),
            'login_locked': user.id in locked_ids,
            'create_groups_granted': user.id in create_groups_ids,
        })
        if current_user.is_admin:
            # The time of the last use (src/services/last_active.py), null
            # when there was none. For site admins only. Stored as naive UTC
            # like every other timestamp; the designator makes it an
            # unambiguous instant for the <time datetime> attribute.
            user_data[-1]['approved'] = bool(user.approved)
            # Turned off by the LDAP directory check (src/auth/ldap_sync.py)
            user_data[-1]['directory_disabled'] = user.directory_disabled
            user_data[-1]['last_seen_at'] = (
                user.last_seen_at.isoformat() + 'Z' if user.last_seen_at else None)

    has_next = page < total_pages
    has_prev = page > 1

    return jsonify({
        'users': user_data,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total,
            'total_pages': total_pages,
            'has_next': has_next,
            'has_prev': has_prev
        },
        # The sort that was applied, which differs from the requested one for
        # an unknown key and for a key reserved for site admins.
        'sort': sort_key,
        'order': sort_order,
    })



@admin_bp.route('/admin/users', methods=['POST'])
@login_required
def admin_add_user():
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    
    # Validate required fields
    required_fields = ['username', 'email', 'password']
    for field in required_fields:
        if field not in data:
            return jsonify(api_error('missing_required_field', field=field)), 400
    account_error = _account_fields_error(data)
    if account_error:
        return account_error
    flags, flag_error = flag_fields(data, ('is_admin',))
    if flag_error:
        return flag_error
    
    if flags.get('is_admin'):
        refusal = browser_session_refusal()
        if refusal:
            return refusal

    # The username column holds 20 characters; PostgreSQL refuses a longer
    # value, which gave a 500 instead of this message
    if not 2 <= len(str(data['username']).strip()) <= 20:
        return jsonify(api_error('invalid_username_length')), 400

    # Check if username or email already exists
    if User.query.filter_by(username=data['username']).first():
        return jsonify(api_error('username_exists')), 400
    
    email = User.normalize_email(data['email'])
    if User.find_by_email(email):
        return jsonify(api_error('email_exists')), 400
    if username_imitates_email(data['username'], email):
        return jsonify(api_error('username_not_email')), 400

    try:
        storage_quota = _quota_mb(data['storage_quota_mb']) if 'storage_quota_mb' in data else default_quota_mb()
    except (TypeError, ValueError):
        return jsonify(api_error('invalid_storage_quota')), 400
    budgets, bad_budget = _budget_fields(data)
    if bad_budget:
        return bad_budget
    # The same policy as registration, reset and change, before anything
    # is stored: an empty or null password has no current one to keep.
    password_error = _password_policy_error(data['password'])
    if password_error:
        return password_error

    # Create new user
    hashed_password = bcrypt.generate_password_hash(data['password']).decode('utf-8')
    new_user = User(
        username=data['username'],
        email=email,
        password=hashed_password,
        is_admin=flags.get('is_admin', False),
        approved=True,
        monthly_token_budget=budgets.get('monthly_token_budget'),
        monthly_transcription_budget=budgets.get('monthly_transcription_budget'),
        storage_quota_mb=storage_quota,
    )
    from src.services.user_defaults import apply_new_user_defaults
    apply_new_user_defaults(new_user)

    db.session.add(new_user)
    db.session.flush()
    # The username is stored here and at the deletion of the account, and on
    # no other row, so that a row can be attributed after the account is gone.
    audit.record_in_tx('admin.user.created', target_user_id=new_user.id,
                       details={'username': new_user.username, 'is_admin': bool(new_user.is_admin)})
    db.session.commit()

    return jsonify({
        'id': new_user.id,
        'username': new_user.username,
        'email': new_user.email,
        'is_admin': new_user.is_admin,
        'approved': bool(new_user.approved),
        'recordings_count': 0,
        'storage_used': 0,
        'storage_quota_mb': new_user.storage_quota_mb,
        'storage_level': _storage_level(0, new_user.storage_quota_mb),
        **_budget_usage_fields(budget_owner.usage_summary(new_user)),
    }), 201



@admin_bp.route('/admin/users/<int:user_id>', methods=['PUT'])
@login_required
def admin_update_user(user_id):
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    user = db.session.get(User, user_id)
    if not user:
        return jsonify(api_error('user_not_found')), 404
    
    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    # Every field is checked before the first change (#687)
    account_error = _account_fields_error(data)
    if account_error:
        return account_error
    flags, flag_error = flag_fields(data, ('is_admin', 'can_share_publicly', 'create_groups_granted',
                                           'can_use_meeting_bot', 'can_use_voice_identify', 'approved'))
    if flag_error:
        return flag_error
    budgets, bad_budget = _budget_fields(data)
    if bad_budget:
        return bad_budget
    if 'storage_quota_mb' in data:
        try:
            _quota_mb(data['storage_quota_mb'])
        except (TypeError, ValueError):
            return jsonify(api_error('invalid_storage_quota')), 400
    # A token can expire or be revoked; a password, an email address (which
    # receives the reset link) and the administrator right remain.
    if (data.get('password')
            or (flags.get('is_admin') and not user.is_admin)
            or ('email' in data and User.normalize_email(data['email']) != user.email)):
        refusal = browser_session_refusal()
        if refusal:
            return refusal
    # An account of the LDAP directory is given no local password: it would
    # be a way in that bypasses the directory.
    if data.get('password'):
        from src.auth.ldap_signin import is_ldap_managed
        if is_ldap_managed(user):
            return jsonify(api_error('password_managed_by_directory')), 400
    # A supplied replacement password meets the same policy as a
    # self-service change, checked before any field changes; an absent
    # or empty one keeps the current password.
    if data.get('password'):
        password_error = _password_policy_error(data['password'])
        if password_error:
            return password_error

    if 'approved' in data and flags['approved'] != bool(user.approved):
        # Approval is one-way through this endpoint: a pending account can
        # be approved here. To remove the access of an approved account, the
        # account is deleted.
        if not flags['approved']:
            return jsonify(api_error('cannot_unapprove_user')), 400
        refusal = browser_session_refusal()
        if refusal:
            return refusal

    audited_fields = ('username', 'email', 'can_share_publicly', 'can_use_meeting_bot', 'can_use_voice_identify',
                      'approved', 'monthly_token_budget',
                      'monthly_transcription_budget', 'storage_quota_mb')
    before = {name: getattr(user, name) for name in audited_fields}
    before['create_groups_granted'] = user_has_grant(CREATE_GROUPS, user.id)
    was_admin = bool(user.is_admin)
    was_approved = bool(user.approved)

    # Update user fields
    if 'username' in data and data['username'] != user.username:
        if not 2 <= len(str(data['username']).strip()) <= 20:
            return jsonify(api_error('invalid_username_length')), 400
        # Check if username already exists
        if User.query.filter_by(username=data['username']).first():
            return jsonify(api_error('username_exists')), 400
        own_email = User.normalize_email(data['email']) if 'email' in data else user.email
        if username_imitates_email(data['username'], own_email):
            return jsonify(api_error('username_not_email')), 400
        user.username = data['username']
    
    if 'email' in data:
        new_email = User.normalize_email(data['email'])
        if new_email != user.email:
            # Case-insensitive existence check against other accounts.
            existing = User.find_by_email(new_email)
            if existing and existing.id != user.id:
                return jsonify(api_error('email_exists')), 400
            user.email = new_email
            # A reset link went to the old address
            user.password_reset_token = None
            user.password_reset_sent_at = None
    
    if 'password' in data and data['password']:
        user.password = bcrypt.generate_password_hash(data['password']).decode('utf-8')
        # Sign the account out of every browser (#437)
        user.end_all_sessions()
        # For another account this is a reset, as with the emailed link
        if user.id != current_user.id:
            revoke_api_tokens(user)
        # A reset link sent before no longer works
        user.password_reset_token = None
        user.password_reset_sent_at = None
        # A new password ends any login lock on the account (#529)
        login_lock.clear_failures(user.id)

    if data.get('unlock_login') is True:
        login_lock.clear_failures(user.id)

    if 'is_admin' in data:
        new_is_admin = flags['is_admin']
        # Guard against demoting the last remaining admin, which would lock
        # everyone out of the admin panel with no in-app recovery.
        if user.is_admin and not new_is_admin:
            if other_admins(user) == 0:
                return jsonify(api_error('last_admin_demotion')), 400
        user.is_admin = new_is_admin

    if 'can_share_publicly' in data:
        user.can_share_publicly = flags['can_share_publicly']

    if 'can_use_meeting_bot' in data:
        user.can_use_meeting_bot = flags['can_use_meeting_bot']

    if 'can_use_voice_identify' in data:
        user.can_use_voice_identify = flags['can_use_voice_identify']

    if 'approved' in data:
        user.approved = flags['approved']

    if 'create_groups_granted' in data:
        set_user_grant(CREATE_GROUPS, user.id, flags['create_groups_granted'])

    # None, '' or 0 is no limit; the transcription budget is in seconds
    budgets, bad_budget = _budget_fields(data)
    if bad_budget:
        db.session.rollback()
        return bad_budget
    for field, value in budgets.items():
        setattr(user, field, value)

    if 'storage_quota_mb' in data:
        try:
            user.storage_quota_mb = _quota_mb(data['storage_quota_mb'])
        except (TypeError, ValueError):
            return jsonify(api_error('invalid_storage_quota')), 400

    # The names of the fields that changed, never their values.
    changed = [name for name in audited_fields if getattr(user, name) != before[name]]
    if 'create_groups_granted' in data and flags['create_groups_granted'] != before['create_groups_granted']:
        changed.append('create_groups_granted')
    if changed:
        audit.record_in_tx('admin.user.changed', target_user_id=user.id, details={'fields': sorted(changed)})
    if 'password' in data and data['password']:
        audit.record_in_tx('admin.user.password_set', target_user_id=user.id,
                           details={'self': user.id == current_user.id})
    if data.get('unlock_login') is True:
        audit.record_in_tx('admin.user.unlocked', target_user_id=user.id)
    if 'can_use_meeting_bot' in data:
        from src.services.meeting_calendar import service as meeting_calendar
        meeting_calendar.follow_permission(user)
    if bool(user.is_admin) != was_admin:
        audit.record_in_tx('admin.user.role_changed', target_user_id=user.id,
                           details={'old': was_admin, 'new': bool(user.is_admin)})
    if bool(user.approved) != was_approved:
        audit.record_in_tx('admin.user.approval_changed', target_user_id=user.id,
                           details={'old': was_approved, 'new': bool(user.approved)})
    db.session.commit()
    if user.id == current_user.id and data.get('password'):
        # An administrator who sets their own password stays signed in here
        remembered = current_app.config.get('REMEMBER_COOKIE_NAME', 'remember_token') in request.cookies
        from src.auth.sso_logout import sign_in_again
        sign_in_again(user, remember=remembered)

    # Get recordings count and storage used
    recordings_count = len(user.recordings)
    storage_used = user_storage_used(user.id)

    return jsonify({
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'is_admin': user.is_admin,
        'can_share_publicly': user.can_share_publicly,
        'can_use_meeting_bot': bool(user.can_use_meeting_bot),
        'can_use_voice_identify': bool(user.can_use_voice_identify),
        'create_groups_granted': user_has_grant(CREATE_GROUPS, user.id),
        'approved': bool(user.approved),
        'directory_disabled': user.directory_disabled,
        'recordings_count': recordings_count,
        'storage_used': storage_used,
        'storage_quota_mb': user.storage_quota_mb,
        'storage_level': _storage_level(storage_used, user.storage_quota_mb),
        **_budget_usage_fields(budget_owner.usage_summary(user)),
        'login_locked': bool(login_lock.locked_user_ids([user.id]))
    })



@admin_bp.route('/admin/users/<int:user_id>', methods=['DELETE'])
@login_required
@audit.emits('admin.user.deleted', 'recording.deleted')
def admin_delete_user(user_id):
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    # Prevent deleting self
    if user_id == current_user.id:
        return jsonify(api_error('cannot_delete_self')), 400
    
    user = db.session.get(User, user_id)
    if not user:
        return jsonify(api_error('user_not_found')), 404
    
    # Delete user's recordings and audio files
    total_chunks = 0
    if ENABLE_INQUIRE_MODE:
        total_chunks = TranscriptChunk.query.filter_by(user_id=user_id).count()
        if total_chunks > 0:
            current_app.logger.info(f"Deleting {total_chunks} transcript chunks with embeddings for user {user_id}")
    # The whole recording goes, as when its owner deletes it: the media, the
    # transcript, summary, notes and embeddings, its shares, tags and jobs.
    # Deleting only the media left the rows with user_id NULL (#572).
    from src.services.storage import get_storage_service
    from src.services.recording_deletion import delete_recording_completely, cleanup_orphaned_speakers_quietly
    storage = get_storage_service()
    recordings = list(user.recordings)  # the helper commits after each one
    for recording in recordings:
        delete_recording_completely(recording, storage=storage, audit_reason='account_deleted')
    if recordings:
        current_app.logger.info(f"Deleted {len(recordings)} recordings of user {user_id}")

    from src.services.upload_join import forget_parts_of
    forget_parts_of(user_id, storage)

    from src.services.meeting_bots.service import forget_user as forget_meeting_bots_of
    forget_meeting_bots_of(user_id)

    # Explicitly delete related records that might not cascade properly
    ProcessingJob.query.filter_by(user_id=user_id).delete()
    # The shares this user received and made on other users' recordings end as
    # by a normal revoke: with every share further down the chain
    from src.api.shares import revoke_share
    concerned = InternalShare.query.filter(
        (InternalShare.owner_id == user_id) | (InternalShare.shared_with_user_id == user_id)
    ).order_by(InternalShare.id)
    while (share := concerned.first()) is not None:
        revoke_share(share)
        db.session.flush()

    from src.services.ambrose_chats import delete_for_user as delete_ambrose_chats_for_user
    delete_ambrose_chats_for_user(user_id)

    # Rows of the former share_audit_log table that name the account as the
    # target of a share. Their foreign key has no ON DELETE, so on PostgreSQL
    # one such row refused the deletion. The rows were copied to the audit
    # log (ledger id 0009), where they remain.
    from src.models import ShareAuditLog, TextVersion
    ShareAuditLog.query.filter_by(target_user_id=user_id).delete(synchronize_session=False)

    # Summaries this user generated on other users' recordings: the stored
    # prompt was theirs alone, and their id may be given to a new account.
    for other_recording in Recording.query.filter_by(summary_prompt_user_id=user_id).all():
        other_recording.clear_summary_prompt_used()

    # Groups the user created keep existing without a creator (#576)
    TextVersion.query.filter_by(user_id=user_id).update({'user_id': None}, synchronize_session=False)
    Group.query.filter_by(created_by=user_id).update({'created_by': None}, synchronize_session=False)

    # The group tags and folders the user made go with the account. The
    # recordings of other members keep their protection, and the shares these
    # tags and folders gave end.
    from src.models import Folder, Tag
    from src.services.auto_shares import drop_stale_auto_shares
    from src.services.retention import keep_as_before, keeping_state, source_recordings
    states = {recording: keeping_state(recording) for recording in source_recordings(
        Tag.query.filter(Tag.user_id == user_id, Tag.group_id.isnot(None)),
        Folder.query.filter(Folder.user_id == user_id, Folder.group_id.isnot(None)))}

    audit.record_in_tx('admin.user.deleted', target_user_id=user_id,
                       details={'username': user.username, 'recordings_deleted': len(recordings)})
    # Deleting an LDAP-linked account must not be undone by auto-registration:
    # leave a durable block for the directory entry in the same transaction.
    ldap_id = user.ldap_id
    if ldap_id and ldap_id.strip():
        from src.models import LDAPAccountRevocation
        if LDAPAccountRevocation.query.filter_by(ldap_id=ldap_id).first() is None:
            db.session.add(LDAPAccountRevocation(ldap_id=ldap_id))
    # Delete user (cascade will handle remaining related data including chunks/embeddings)
    try:
        db.session.delete(user)
        keep_as_before(states)
        if states:
            drop_stale_auto_shares(recording_ids=[recording.id for recording in states])
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    if recordings:
        cleanup_orphaned_speakers_quietly()
    
    if ENABLE_INQUIRE_MODE and total_chunks > 0:
        current_app.logger.info(f"Successfully deleted {total_chunks} embeddings and chunks for user {user_id}")
    
    return jsonify({'success': True})



@admin_bp.route('/admin/users/<int:user_id>/toggle-admin', methods=['POST'])
@login_required
def admin_toggle_admin(user_id):
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    # Prevent changing own admin status
    if user_id == current_user.id:
        return jsonify(api_error('cannot_change_own_admin')), 400
    
    user = db.session.get(User, user_id)
    if not user:
        return jsonify(api_error('user_not_found')), 404

    # An API token gives nobody the administrator right, as on the edit route
    if not user.is_admin:
        refusal = browser_session_refusal()
        if refusal:
            return refusal

    # Guard against demoting the last remaining admin (defence in depth; the
    # self-status check above already prevents the acting admin demoting itself).
    if user.is_admin:
        if other_admins(user) == 0:
            return jsonify(api_error('last_admin_demotion')), 400

    # Toggle admin status
    user.is_admin = not user.is_admin
    audit.record_in_tx('admin.user.role_changed', target_user_id=user.id,
                       details={'old': not user.is_admin, 'new': bool(user.is_admin)})
    db.session.commit()

    return jsonify({'success': True, 'is_admin': user.is_admin})



def _limit_value(value):
    """A limit from the admin form or API: a whole number of 0 or more, or None
    for no limit (None, '', 0 and '0'). Raises ValueError for anything else,
    such as 'abc', '1.5', -1, True or a list (#651)."""
    if value is None or isinstance(value, bool):
        if value is None:
            return None
        raise ValueError('a limit is a whole number')
    if isinstance(value, str):
        value = value.strip()
        if value == '':
            return None
        if not value.isdigit():
            raise ValueError('a limit is a whole number')
        value = int(value)
    elif isinstance(value, float) and value.is_integer():
        value = int(value)
    elif not isinstance(value, int):
        raise ValueError('a limit is a whole number')
    if value < 0:
        raise ValueError('a limit is not negative')
    # The budget and quota columns are Integer (#664)
    if value > DB_INT_MAX:
        raise ValueError('a limit fits an Integer column')
    return value or None


def _quota_mb(value):
    """A storage quota from the admin form: a positive number of MB, or no limit."""
    return _limit_value(value)


def _password_policy_error(password):
    """The 400 for a password the shared policy validator refuses, else None.

    Registration runs password_check as a WTForms validator and the reset
    and change views call it with a stand-in field; the admin user form is
    JSON, so do the same here and answer with the validator's message."""
    try:
        password_check(None, type('obj', (object,),
                                  {'data': password if isinstance(password, str) else ''}))
    except ValidationError as error:
        return jsonify({'error': str(error)}), 400
    return None


def _account_fields_error(data):
    """The 400 for a username, email or password of the admin user form
    that is not a string, or an email longer than its column, else None
    (#687). A value of another type reached the database or bcrypt."""
    for field in ('username', 'email', 'password'):
        if field in data and not isinstance(data[field], str):
            if field == 'password' and data[field] is None:
                continue  # no new password
            return jsonify(api_error('field_must_be_string', field=field)), 400
    if len((data.get('email') or '').strip()) > 120:
        return jsonify(api_error('field_too_long', field='email', max=120)), 400
    return None


def _budget_fields(data):
    """The budget fields present in a request, checked: ({field: value}, None),
    or (None, the 400 response) for the first invalid one."""
    values = {}
    for field in ('monthly_token_budget', 'monthly_transcription_budget'):
        if field in data:
            try:
                values[field] = _limit_value(data[field])
            except ValueError:
                code = 'invalid_token_budget' if field == 'monthly_token_budget' else 'invalid_transcription_budget'
                return None, (jsonify(api_error(code)), 400)
    return values, None


def _budget_usage_fields(summary):
    """The budget and usage fields of a user in the admin user list and
    dialog, from budget.usage_summary. A percentage is null without a budget."""
    tokens, transcription = summary['tokens'], summary['transcription']
    return {
        'monthly_token_budget': tokens['limit'],
        'current_token_usage': tokens['used'],
        'token_usage_percentage': tokens['percentage'],
        'token_level': tokens['level'],
        'monthly_transcription_budget': transcription['limit'],
        'monthly_transcription_budget_minutes': transcription['limit_minutes'],
        'current_transcription_usage': transcription['used'],
        'current_transcription_usage_minutes': transcription['used_minutes'],
        'transcription_usage_percentage': transcription['percentage'],
        'transcription_level': transcription['level'],
    }


def _storage_level(used_bytes, quota_mb):
    """The colour level of a user's storage against the quota."""
    return budget_owner.meter_level(used_bytes, quota_mb * 1024 * 1024 if quota_mb else None)


# --- Audit log ---------------------------------------------------------------
#
# Read-only. Site admins only: a session or a full API token of an admin.
# A scoped token does not reach these routes (they carry no scope mark).
# Nothing here updates or deletes a row of audit_event.

AUDIT_LOG_NOTICE_SETTING = 'audit_log_notice_dismissed'
# The longest wait for the writer of this process before a read of the table.
AUDIT_PAGE_FLUSH_SECONDS = 0.25
AUDIT_EXPORT_FLUSH_SECONDS = 1.0


def _audit_datetime(value):
    """A date or an ISO 8601 date-time as naive UTC."""
    from src.utils.dates import to_utc_naive
    value = value.strip()
    if len(value) == 10:
        return datetime.strptime(value, '%Y-%m-%d')
    return to_utc_naive(datetime.fromisoformat(value.replace('Z', '+00:00')))


def _audit_filters():
    """(filters, names of the filters in use) from the query string.

    Raises ValueError with an API error code for a value that cannot be read.
    """
    args = request.args
    filters, used = {}, []
    for name, key in (('from', 'date_from'), ('to', 'date_to')):
        raw = (args.get(name) or '').strip()
        if raw:
            try:
                filters[key] = _audit_datetime(raw)
            except (ValueError, TypeError):
                raise ValueError('invalid_filter_date')
            used.append(name)
    user = (args.get('user') or '').strip()
    if user:
        if user.isdigit():
            filters['user_id'] = int(user)
        else:
            row = User.query.filter(text_equals(User.username, user)).first()
            # An unknown name matches nothing.
            filters['user_id'] = row.id if row is not None else -1
        used.append('user')
    recording = (args.get('recording_id') or '').strip()
    if recording:
        if not recording.isdigit():
            raise ValueError('invalid_audit_filter')
        filters['recording_id'] = int(recording)
        used.append('recording_id')
    for name, key, allowed in (('group', 'event_group', audit.EVENT_GROUPS),
                               ('event', 'event', audit.EVENTS),
                               ('outcome', 'outcome', audit.OUTCOMES),
                               ('actor_kind', 'actor_kind', audit.ACTOR_KINDS)):
        raw = (args.get(name) or '').strip()
        if raw:
            if raw not in allowed:
                raise ValueError('invalid_audit_filter')
            filters[key] = raw
            used.append(name)
    return filters, used


def _csv_cell(value):
    """A text cell that a spreadsheet would read as a formula (a user agent
    that starts with =, +, - or @) gets a leading apostrophe."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def _audit_usernames(rows):
    """id -> username for the accounts named in the rows that still exist."""
    ids = set()
    for row in rows:
        ids.update(v for v in (row['actor_user_id'], row['target_user_id'], row['recording_owner_id'])
                   if v is not None)
    if not ids:
        return {}
    return {str(user_id): name for user_id, name in
            db.session.query(User.id, User.username).filter(User.id.in_(ids))}


@admin_bp.route('/admin/audit-log', methods=['GET'])
@login_required
def admin_audit_log():
    """One page of the audit log, newest first.

    Query: from, to (a date or an ISO 8601 date-time, UTC), user (id or
    username; actor or target), group, event, recording_id, outcome,
    actor_kind, before_id or after_id, limit (1 to 500, default 50).

    Events queued in this process are written before the table is read.
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    arg_error = id_args_error(('user', 'recording_id', 'before_id', 'after_id'), code='invalid_audit_filter')
    if arg_error:
        return arg_error
    try:
        filters, used = _audit_filters()
        before_id = request.args.get('before_id', type=int)
        after_id = request.args.get('after_id', type=int)
        limit = int(request.args.get('limit', 50))
    except ValueError as error:
        code = str(error) if str(error) in ('invalid_filter_date', 'invalid_audit_filter') else 'invalid_limit'
        return jsonify(api_error(code)), 400
    if not 1 <= limit <= 500:
        return jsonify(api_error('invalid_limit')), 400

    # The wait ends with the timeout when the writer is busy; the page then
    # holds the rows written so far.
    audit.flush(timeout=AUDIT_PAGE_FLUSH_SECONDS)
    rows, has_older, has_newer = audit.page(filters, before_id=before_id, after_id=after_id, limit=limit)
    # Reading the log is an event of the log: once per half hour and admin.
    audit.record('audit.viewed', details={'filters': used}, dedup=audit.DEDUP_VIEW)
    return jsonify({
        'events': rows,
        'users': _audit_usernames(rows),
        'has_older': has_older,
        'has_newer': has_newer,
        'enabled': audit.is_enabled(),
        'retention_days': audit.retention_days(),
        'store_ip': audit.ip_mode(),
        'notice': not SystemSetting.get_setting(AUDIT_LOG_NOTICE_SETTING, False),
    })


@admin_bp.route('/admin/audit-log/export', methods=['GET'])
@login_required
def admin_audit_log_export():
    """The filtered result as a file, oldest first: format=csv or format=jsonl.

    The rows are the rows of the table, unchanged. The response is streamed.
    The file is a snapshot: events queued in this process are written first,
    and rows above the highest matching id of that moment are left out.
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    export_format = (request.args.get('format') or 'csv').strip().lower()
    if export_format not in ('csv', 'jsonl'):
        return jsonify(api_error('unknown_format', format=export_format[:20])), 400
    try:
        filters, used = _audit_filters()
    except ValueError as error:
        return jsonify(api_error(str(error))), 400

    # Before the response exists and in this order: an event written after
    # the bound was taken would lie above it.
    audit.flush(timeout=AUDIT_EXPORT_FLUSH_SECONDS)
    until_id = audit.highest_id(filters) or 0

    import csv
    import io
    from flask import stream_with_context

    def lines():
        count = 0
        if export_format == 'csv':
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(audit.COLUMNS)
            for row in audit.stream(filters, max_id=until_id):
                writer.writerow([
                    '' if row[name] is None else
                    json.dumps(row[name], sort_keys=True) if name == 'details' else _csv_cell(row[name])
                    for name in audit.COLUMNS])
                count += 1
                if buffer.tell() > 32768:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
            yield buffer.getvalue()
        else:
            for row in audit.stream(filters, max_id=until_id):
                count += 1
                yield json.dumps(row, sort_keys=True) + '\n'
        audit.record('audit.exported', details={'filters': used, 'count': count, 'format': export_format})

    stamp = datetime.utcnow().strftime('%Y%m%d-%H%M%S')
    response = Response(stream_with_context(lines()),
                        mimetype='text/csv' if export_format == 'csv' else 'application/x-ndjson')
    response.headers['Content-Disposition'] = f'attachment; filename="audit-log-{stamp}.{export_format}"'
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.route('/admin/stats', methods=['GET'])
@login_required
def admin_get_stats():
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    # Get total users
    total_users = User.query.count()
    
    # Get total recordings
    total_recordings = Recording.query.count()
    
    # Get recordings by status
    completed_recordings = Recording.query.filter_by(status='COMPLETED').count()
    processing_recordings = Recording.query.filter(Recording.status.in_(RUNNING_STATUSES)).count()
    transcribing_recordings = Recording.query.filter_by(status='PROCESSING').count()
    summarizing_recordings = Recording.query.filter_by(status='SUMMARIZING').count()
    pending_recordings = Recording.query.filter(Recording.status.in_(WAITING_STATUSES)).count()
    failed_recordings = Recording.query.filter_by(status='FAILED').count()
    audio_removed_recordings = Recording.query.filter(Recording.audio_deleted_at.isnot(None)).count()
    archived_recordings = Recording.query.filter(Recording.is_archived.is_(True)).count()

    # The job queue: what is waiting, running, and what failed this week.
    from datetime import datetime as _dt, timedelta as _td
    from src.models.processing_job import ProcessingJob
    jobs_queued = ProcessingJob.query.filter_by(status='queued').count()
    jobs_running = ProcessingJob.query.filter_by(status='processing').count()
    jobs_failed_7d = ProcessingJob.query.filter(
        ProcessingJob.status == 'failed',
        db.func.coalesce(ProcessingJob.completed_at, ProcessingJob.created_at) >= _dt.utcnow() - _td(days=7),
    ).count()
    
    total_storage = db.session.query(storage_total()).scalar()

    # Join only recordings with retained files and order by a NULL-safe
    # total so empty accounts cannot outrank them on PostgreSQL (#393).
    # recordings_count keeps its meaning: recordings whose audio is kept. A
    # recording joined only for its attachments adds to the storage alone.
    storage_used = storage_total()
    top_users_query = db.session.query(
        User.id,
        User.username,
        db.func.count(db.case((Recording.audio_deleted_at.is_(None), Recording.id))).label('recordings_count'),
        storage_used.label('storage_used')
    ).join(
        Recording,
        db.and_(User.id == Recording.user_id,
                db.or_(Recording.audio_deleted_at.is_(None), Recording.attachments.any())),
        isouter=True,
    ) \
     .group_by(User.id, User.username) \
     .order_by(storage_used.desc()) \
     .limit(5)
    
    top_users = []
    for user_id, username, recordings_count, storage_used in top_users_query:
        top_users.append({
            'id': user_id,
            'username': username,
            'recordings_count': recordings_count or 0,
            'storage_used': storage_used or 0
        })
    
    # AI requests this month: every model call except embeddings (chat,
    # summaries, titles, events, speakers, Inquire). It replaces a "total
    # queries" figure that was a hard-coded 0.
    from src.models import TokenUsage
    month_start, next_month = budget_owner.month_bounds()
    ai_requests_month = sum(
        int(n or 0) for op, n in db.session.query(TokenUsage.operation_type, db.func.sum(TokenUsage.request_count))
        .filter(TokenUsage.date >= month_start, TokenUsage.date < next_month).group_by(TokenUsage.operation_type)
        if not token_tracker.is_embedding_op(op))
    
    return jsonify({
        'total_users': total_users,
        'total_recordings': total_recordings,
        'completed_recordings': completed_recordings,
        'processing_recordings': processing_recordings,
        'pending_recordings': pending_recordings,
        'failed_recordings': failed_recordings,
        'total_storage': total_storage,
        'top_users': top_users,
        'ai_requests_month': ai_requests_month,
        'transcribing_recordings': transcribing_recordings,
        'summarizing_recordings': summarizing_recordings,
        'audio_removed_recordings': audio_removed_recordings,
        'archived_recordings': archived_recordings,
        'jobs': {'queued': jobs_queued, 'running': jobs_running, 'failed_7d': jobs_failed_7d},
    })


@admin_bp.route('/admin/stats/overview', methods=['GET'])
@login_required
def admin_get_stats_overview():
    """Everything the System Statistics tab shows, for the last 7, 30 or 90 days."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services.admin_stats import build_overview
    return jsonify(build_overview(request.args.get('days', 30, type=int)))


# --- Jobs tab ---
#
# The background jobs of every account, for full administrators. The list,
# the overview and their rules: src/services/admin_jobs.py. The actions and
# who may take them: src/services/job_actions.py, shared with the owner's
# routes in src/api/recordings.py.

def _job_action_answer(outcome):
    """The answer to an action on one job: the job as a row of the list
    (None when it is gone), or the api_error of a refusal."""
    from src.services import admin_jobs
    if not outcome.ok:
        return jsonify(api_error(outcome.error)), outcome.status
    return jsonify({
        'success': True,
        'result': outcome.result,
        'recording_deleted': outcome.recording_deleted,
        'message': outcome.message,
        'job': admin_jobs.job_row(outcome.job_id),
    }), outcome.status


def _bulk_answer(result):
    from src.utils.localization import skipped_entry
    return jsonify({
        'success': True,
        'action': result.action,
        'done': result.done,
        'skipped': [skipped_entry(job_id, code) for job_id, code in result.skipped],
    })


@admin_bp.route('/admin/jobs', methods=['GET'])
@login_required
def admin_jobs_list():
    """One page of the jobs of every account, filtered, counted and ordered
    in SQL. Query: status, queue, job_type, user_id, q, since, page,
    per_page (at most 100). Unknown values are ignored."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import admin_jobs
    filters = admin_jobs.parse_filters(request.args)
    return jsonify(admin_jobs.list_page(filters, request.args.get('page', 1),
                                        request.args.get('per_page', admin_jobs.DEFAULT_PER_PAGE)))


@admin_bp.route('/admin/jobs/overview', methods=['GET'])
@login_required
def admin_jobs_overview():
    """One card per queue: running, waiting, the oldest wait, the failures
    of the last 24 hours and the state of the queue."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import admin_jobs
    answer = admin_jobs.overview()
    # Bots in meetings now, on the "Meeting bots" line of the Conversion and
    # trim card: their audio is downloaded by that queue.
    from src.services.meeting_bots.service import active_bot_count
    for card in answer['queues']:
        if card['name'] == 'convert':
            card['meeting_bots'] = active_bot_count()
    return jsonify(answer)


@admin_bp.route('/admin/jobs/<int:job_id>', methods=['GET'])
@login_required
def admin_job_details(job_id):
    """One job with its timeline and the other jobs of its recording."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import admin_jobs
    found = admin_jobs.details(job_id)
    if found is None:
        return jsonify(api_error('job_not_found')), 404
    return jsonify({'job': found})


def _job_action(action, job_id):
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    try:
        return _job_action_answer(action(job_id, current_user, admin=True))
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Admin job action on job {job_id} failed: {describe_error(e)}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@admin_bp.route('/admin/jobs/<int:job_id>/retry', methods=['POST'])
@login_required
@audit.emits('admin.job.retried')
def admin_job_retry(job_id):
    """Queue a failed job again, as its owner's Retry does."""
    from src.services import job_actions
    return _job_action(job_actions.retry, job_id)


@admin_bp.route('/admin/jobs/<int:job_id>/retry-now', methods=['POST'])
@login_required
@audit.emits('admin.job.retried')
def admin_job_retry_now(job_id):
    """Let a job that waits for its next attempt start at the next free worker."""
    from src.services import job_actions
    return _job_action(job_actions.retry_now, job_id)


@admin_bp.route('/admin/jobs/<int:job_id>/cancel', methods=['POST'])
@login_required
@audit.emits('recording.job.canceled', 'admin.job.canceled')
def admin_job_cancel(job_id):
    """Cancel a waiting or running job."""
    from src.services import job_actions
    return _job_action(job_actions.cancel, job_id)


@admin_bp.route('/admin/jobs/<int:job_id>', methods=['DELETE'])
@login_required
@audit.emits('recording.job.canceled', 'admin.job.canceled', 'admin.job.deleted')
def admin_job_delete(job_id):
    """As DELETE on the owner's route: a waiting or running job is canceled,
    an ended one removed (a failed new upload with its recording)."""
    from src.services import job_actions
    return _job_action(job_actions.cancel_or_delete, job_id)


@admin_bp.route('/admin/jobs/bulk', methods=['POST'])
@login_required
@audit.emits('recording.job.canceled', 'admin.job.retried', 'admin.job.canceled', 'admin.job.deleted')
def admin_jobs_bulk():
    """One action on up to 100 jobs: {"action": retry | retry_now | cancel |
    delete, "ids": [...]}. Each job by the rules of one job; the answer lists
    the jobs done and the jobs skipped with the reason."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import job_actions
    from src.utils.request_body import is_int_list
    data, error = json_object_body()
    if error:
        return error
    action = data.get('action')
    if action not in job_actions.BULK_ACTIONS:
        return jsonify(api_error('job_bulk_action_invalid')), 400
    ids = data.get('ids')
    if not is_int_list(ids) or not ids or len(ids) > job_actions.BULK_LIMIT:
        return jsonify(api_error('job_bulk_ids_invalid', limit=job_actions.BULK_LIMIT)), 400
    try:
        return _bulk_answer(job_actions.bulk(action, ids, current_user, admin=True))
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Admin bulk job action failed: {describe_error(e)}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@admin_bp.route('/admin/jobs/clear', methods=['POST'])
@login_required
@audit.emits('admin.jobs.cleared', 'admin.job.retried')
def admin_jobs_clear():
    """The completed or failed jobs of the filtered list, all at once:
    {"status": completed | failed, "filters": {queue, job_type, user_id, q,
    since}}. With "action": "retry" (status failed) each one is retried
    instead, and "temporary_only": true limits that to the failures after a
    temporary error."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import admin_jobs, job_actions
    from dataclasses import replace
    data, error = json_object_body()
    if error:
        return error
    status = data.get('status')
    action = data.get('action', 'clear')
    if status not in job_actions.CLEARABLE or action not in ('clear', 'retry') \
            or (action == 'retry' and status != 'failed'):
        return jsonify(api_error('job_clear_status_invalid')), 400
    temporary_only, flag_error = bool_field(data, 'temporary_only', False, 'invalid_boolean_flag')
    if flag_error:
        return flag_error
    raw = data.get('filters')
    filters = admin_jobs.parse_filters(raw if isinstance(raw, dict) else {})
    filters = replace(filters, status=status)
    condition = admin_jobs.condition(filters)
    if temporary_only and action == 'retry':
        condition = db.and_(condition, ProcessingJob.retry_count >= admin_jobs.max_attempts())
    used = [name for name in filters.used() if name != 'status']
    try:
        if action == 'retry':
            return _bulk_answer(job_actions.retry_matching(current_user, condition, admin=True, filters=used,
                                                           temporary_only=temporary_only))
        count = job_actions.clear(current_user, status, condition, admin=True, filters=used)
        return jsonify({'success': True, 'count': count})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Admin clear of {status} jobs failed: {describe_error(e)}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# --- Token Usage Stats ---

def _month_rows(kind):
    """(user, usage of the kind this month) for every user, by id."""
    users = User.query.order_by(User.id).all()
    summaries = budget_owner.usage_summaries(users)
    return [(u, summaries[u.id][kind]) for u in users]


def _budget_counts(kind):
    """How many users used some of the kind this month, are at the warning
    level or past it, and have used their budget up."""
    rows = [t for _u, t in _month_rows(kind)]
    return {
        'user_count_with_usage': sum(1 for t in rows if t['used'] > 0),
        'users_over_80_percent': sum(1 for t in rows if t['level'] is not None),
        'users_at_100_percent': sum(1 for t in rows if t['level'] == budget_owner.LEVEL_EXCEEDED),
    }


@admin_bp.route('/admin/token-stats', methods=['GET'])
@login_required
def admin_get_token_stats():
    """Get overall token usage statistics."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        from src.models import TokenUsage
        from sqlalchemy import func

        # Get today's usage (already split into llm_/embedding_ buckets)
        today_usage = token_tracker.get_today_usage()

        # Get current month usage for all users (also bucketed by the tracker)
        monthly_stats = token_tracker.get_monthly_stats(months=1)
        current_month = monthly_stats[-1] if monthly_stats else {
            'tokens': 0, 'cost': 0,
            'llm_tokens': 0, 'llm_cost': 0,
            'embedding_tokens': 0, 'embedding_cost': 0,
        }

        # Per-operation breakdown for the current month so the UI can show
        # how the total splits across summarization, chat, embedding, etc.
        month_start, next_month = budget_owner.month_bounds()
        op_rows = db.session.query(
            TokenUsage.operation_type,
            func.sum(TokenUsage.total_tokens).label('tokens'),
            func.sum(TokenUsage.cost).label('cost'),
            func.sum(TokenUsage.request_count).label('requests'),
            func.sum(TokenUsage.cached_tokens).label('cached_tokens'),
            func.sum(TokenUsage.cache_write_tokens).label('cache_write_tokens'),
        ).filter(
            TokenUsage.date >= month_start, TokenUsage.date < next_month,
        ).group_by(TokenUsage.operation_type).all()
        by_operation = [
            {
                'operation_type': r.operation_type,
                'tokens': int(r.tokens or 0),
                'cost': float(r.cost or 0.0),
                'requests': int(r.requests or 0),
                'cached_tokens': int(r.cached_tokens or 0),
                'cache_write_tokens': int(r.cache_write_tokens or 0),
                'is_embedding': token_tracker.is_embedding_op(r.operation_type),
            }
            for r in op_rows
        ]

        from src.services.embeddings import embeddings_are_local
        return jsonify({
            'today': today_usage,
            'embeddings_local': embeddings_are_local(),
            'current_month': {
                'tokens': current_month.get('tokens', 0),
                'cost': current_month.get('cost', 0),
                'llm_tokens': current_month.get('llm_tokens', 0),
                'llm_cost': current_month.get('llm_cost', 0),
                'embedding_tokens': current_month.get('embedding_tokens', 0),
                'embedding_cost': current_month.get('embedding_cost', 0),
                'cached_tokens': current_month.get('cached_tokens', 0),
                'cache_write_tokens': current_month.get('cache_write_tokens', 0),
                'by_operation': by_operation,
            },
            **_budget_counts(budget_owner.TOKENS),
        })

    except Exception as e:
        current_app.logger.error(f"Error getting token stats: {e}")
        return internal_error(e)


def _daily_usage_stats_response(tracker, label):
    """The common admin answer for daily charts of a usage tracker."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        arg_error = id_args_error(('user_id',)) or int_args_error({'days': (1, 3650)})
        if arg_error:
            return arg_error
        days = request.args.get('days', 30, type=int)
        user_id = request.args.get('user_id', type=int)

        daily_stats = tracker.get_daily_stats(days=days, user_id=user_id)

        return jsonify({
            'stats': daily_stats,
            'days': days
        })

    except Exception as e:
        current_app.logger.error(f"Error getting daily {label} stats: {e}")
        return internal_error(e)


def _monthly_usage_stats_response(tracker, label):
    """The common admin answer for monthly charts of a usage tracker."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        arg_error = int_args_error({'months': (1, 1200)})
        if arg_error:
            return arg_error
        months = request.args.get('months', 12, type=int)

        monthly_stats = tracker.get_monthly_stats(months=months)

        return jsonify({
            'stats': monthly_stats,
            'months': months
        })

    except Exception as e:
        current_app.logger.error(f"Error getting monthly {label} stats: {e}")
        return internal_error(e)


@admin_bp.route('/admin/token-stats/daily', methods=['GET'])
@login_required
def admin_get_daily_token_stats():
    """Get daily token usage for charts (last 30 days)."""
    return _daily_usage_stats_response(token_tracker, 'token')


@admin_bp.route('/admin/token-stats/monthly', methods=['GET'])
@login_required
def admin_get_monthly_token_stats():
    """Get monthly token usage for charts (last 12 months)."""
    return _monthly_usage_stats_response(token_tracker, 'token')


@admin_bp.route('/admin/token-stats/users', methods=['GET'])
@login_required
def admin_get_user_token_stats():
    """Get per-user token usage for current month."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        return jsonify({'users': [
            {'user_id': u.id, 'username': u.username, 'monthly_budget': t['limit'],
             'current_usage': t['used'], 'cost': t['cost'], 'percentage': t['percentage']}
            for u, t in _month_rows(budget_owner.TOKENS)]})

    except Exception as e:
        current_app.logger.error(f"Error getting user token stats: {e}")
        return internal_error(e)


# --- Transcription Usage Stats ---


@admin_bp.route('/admin/transcription-stats', methods=['GET'])
@login_required
def admin_get_transcription_stats():
    """Get overall transcription usage statistics."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        # Get today's usage
        today_usage = transcription_tracker.get_today_usage()

        # Get current month usage for all users
        monthly_stats = transcription_tracker.get_monthly_stats(months=1)
        current_month = monthly_stats[-1] if monthly_stats else {'seconds': 0, 'minutes': 0, 'cost': 0}

        # Calculate totals
        total_monthly_seconds = current_month.get('seconds', 0)
        total_monthly_cost = current_month.get('cost', 0)

        return jsonify({
            'today': today_usage,
            'current_month': {
                'seconds': total_monthly_seconds,
                'minutes': total_monthly_seconds // 60,
                'cost': total_monthly_cost
            },
            **_budget_counts(budget_owner.TRANSCRIPTION),
        })

    except Exception as e:
        current_app.logger.error(f"Error getting transcription stats: {e}")
        return internal_error(e)


@admin_bp.route('/admin/transcription-stats/daily', methods=['GET'])
@login_required
def admin_get_daily_transcription_stats():
    """Get daily transcription usage for charts (last 30 days)."""
    return _daily_usage_stats_response(transcription_tracker, 'transcription')


@admin_bp.route('/admin/transcription-stats/monthly', methods=['GET'])
@login_required
def admin_get_monthly_transcription_stats():
    """Get monthly transcription usage for charts (last 12 months)."""
    return _monthly_usage_stats_response(transcription_tracker, 'transcription')


@admin_bp.route('/admin/transcription-stats/users', methods=['GET'])
@login_required
def admin_get_user_transcription_stats():
    """Get per-user transcription usage for current month."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        return jsonify({'users': [
            {'user_id': u.id, 'username': u.username,
             'monthly_budget_seconds': t['limit'], 'monthly_budget_minutes': t['limit_minutes'],
             'current_usage_seconds': t['used'], 'current_usage_minutes': t['used_minutes'],
             'cost': t['cost'], 'percentage': t['percentage']}
            for u, t in _month_rows(budget_owner.TRANSCRIPTION)]})

    except Exception as e:
        current_app.logger.error(f"Error getting user transcription stats: {e}")
        return internal_error(e)


# --- Transcript Template Routes ---


@admin_bp.route('/admin/llm-temperatures', methods=['GET'])
@login_required
def admin_get_llm_temperatures():
    """Effective sampling temperatures, with their source (#411)."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services.llm_settings import temperatures_status
    return jsonify({'temperatures': temperatures_status()})


@admin_bp.route('/admin/llm-temperatures', methods=['POST'])
@login_required
def admin_set_llm_temperatures():
    """Save or clear admin temperatures. Body: {"values": {"summary": 0.2, "chat": null, ...}}.

    A number between 0 and 2 is saved; null or an empty string clears the admin
    value, so the built-in default applies again.
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services.llm_settings import TEMPERATURES, parse_temperature, setting_key, temperatures_status
    data, body_error = json_object_body()
    if body_error:
        return body_error
    values = data.get('values')
    if not isinstance(values, dict) or not values:
        return jsonify(api_error('invalid_temperature_values')), 400
    unknown = [k for k in values if k not in TEMPERATURES]
    if unknown:
        return jsonify(api_error('unknown_temperature', names=', '.join(unknown))), 400
    parsed = {}
    for kind, raw in values.items():
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            parsed[kind] = None
            continue
        value = parse_temperature(raw)
        if value is None or isinstance(raw, bool):
            return jsonify({**api_error('invalid_temperature', kind=kind), 'field': kind}), 400
        parsed[kind] = value
    for kind, value in parsed.items():
        key = setting_key(kind)
        audit.setting_changed(key, None, None)
        if value is None:
            SystemSetting.query.filter_by(key=key).delete()
        else:
            SystemSetting.set_setting(key, str(value),
                                      description=f'Sampling temperature for {kind} requests (#411)',
                                      setting_type='string')
    db.session.commit()
    return jsonify({'success': True, 'temperatures': temperatures_status()})


@admin_bp.route('/admin/settings', methods=['GET'])
@login_required
def admin_get_settings():
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    from sqlalchemy import func
    from src.utils import system_settings
    settings = SystemSetting.query.order_by(func.lower(SystemSetting.key)).all()
    result = []
    for setting in settings:
        if not system_settings.admin_listed(setting.key):
            # Secret, or managed by its own API (LLM and ASR configuration).
            continue
        data = setting.to_dict()
        if system_settings.is_hot(setting.key):
            data['env_backed'] = True
            data['setting_type'] = system_settings.setting(setting.key).type
            if system_settings.saved_value(setting.key) is None:
                # No value saved: the value from .env applies.
                data['value'] = system_settings.display_value(setting.key)
                data['source'] = 'env'
                if setting.key == 'user_search_scope' and not data['value']:
                    # Unset in .env as well, it follows show_usernames_in_ui.
                    from src.services import user_lookup
                    data['value'] = user_lookup.default_search_scope()
        result.append(data)
    return jsonify(result)



@admin_bp.route('/admin/settings', methods=['POST'])
@login_required
def admin_update_setting():
    # Check if user is admin
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    
    key = data.get('key')
    value = data.get('value')
    description = data.get('description')
    setting_type = data.get('setting_type', 'string')
    
    if not key:
        return jsonify(api_error('setting_key_required')), 400
    # The key, type and description are strings (#687)
    for field, field_value in (('key', key), ('setting_type', setting_type), ('description', description)):
        if field_value is not None and not isinstance(field_value, str):
            return jsonify(api_error('field_must_be_string', field=field)), 400

    from src.utils import system_settings
    managed = system_settings.managed_error(key)
    if managed:
        return jsonify(api_error(managed)), 400
    hot = system_settings.is_hot(key)
    # The stored value before the change, for the audit row.
    existing_row = SystemSetting.query.filter_by(key=key).first()
    old_value = existing_row.value if existing_row is not None else None
    # A default for user settings (#584). With apply_to_existing, the accounts
    # that still have the previous default get the new one in this request;
    # without it (the default), only new accounts do.
    from src.services import user_defaults
    user_default = user_defaults.get(key)
    apply_to_existing = user_default is not None and data.get('apply_to_existing') is True
    old_default = user_default.current() if user_default else None

    def _save_user_default(new_default):
        """Update the accounts on the previous default when asked, and add the
        audit row. Returns the number of accounts updated."""
        updated = (user_defaults.apply_to_existing(user_default, old_default, new_default)
                   if apply_to_existing else 0)
        audit.setting_changed(key, old_default, new_default, users_updated=updated)
        return updated

    # An empty value for a hot setting clears the saved value, so the .env
    # value applies again (#567).
    if hot and (value is None or (isinstance(value, str) and not value.strip())):
        refusal = account_approval.before_setting_change(key, None)
        if refusal:
            return refusal
        try:
            if user_default:
                users_updated = _save_user_default(user_default.fallback())
            else:
                audit.setting_changed(key, old_value, None)
            setting = system_settings.save(key, None, description)
            if user_default:
                return jsonify({**setting.to_dict(), 'users_updated': users_updated})
            return jsonify(setting.to_dict())
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error clearing setting {key}: {e}")
            return internal_error(e)

    if user_default:
        try:
            value = user_default.clean(value)
        except ValueError:
            return jsonify(api_error(user_default.error_code, **user_default.error_params())), 400
        setting_type = user_default.setting_type
    elif hot:
        # The declared type wins over the one in the request, and the value
        # is stored as the readers parse it ('true' or 'false' for a switch).
        try:
            value = system_settings.clean(key, value)
        except system_settings.SettingValueError as error:
            return jsonify(api_error(error.code, **error.params)), 400
        refusal = account_approval.before_setting_change(key, value)
        if refusal:
            return refusal
    if hot:
        setting_type = system_settings.setting(key).type

    # Validate setting type
    valid_types = ['string', 'integer', 'boolean', 'float']
    if setting_type not in valid_types:
        return jsonify(api_error('invalid_setting_type', types=', '.join(valid_types))), 400
    
    # Validate value based on type
    if setting_type == 'integer':
        try:
            int(value) if value is not None and value != '' else None
        except (ValueError, TypeError):
            return jsonify(api_error('invalid_integer_value')), 400
    elif setting_type == 'float':
        try:
            float(value) if value is not None and value != '' else None
        except (ValueError, TypeError):
            return jsonify(api_error('invalid_number_value')), 400
    elif setting_type == 'boolean':
        if value not in ['true', 'false', '1', '0', 'yes', 'no', True, False, 1, 0]:
            return jsonify(api_error('invalid_boolean_value')), 400
    
    from src.auth.permissions import MODES as PERMISSION_MODES, permission_for_setting
    if permission_for_setting(key):
        value = str(value or '').strip().lower()
        if value not in PERMISSION_MODES:
            return jsonify(api_error('invalid_permission_mode', modes=', '.join(PERMISSION_MODES))), 400
        setting_type = 'string'

    try:
        if user_default:
            users_updated = _save_user_default(value)
        else:
            audit.setting_changed(key, old_value, value)
        setting = SystemSetting.set_setting(key, value, description, setting_type)

        # Recompute the Werkzeug ceiling whenever either upload limit
        # changes. The WSGI ceiling must be the higher of the two so that
        # audio-only video uploads can exceed max_file_size_mb.
        if key in ('max_file_size_mb', 'max_audio_only_video_size_mb') and value:
            try:
                regular_mb = int(SystemSetting.get_setting('max_file_size_mb', 250))
                audio_only_mb = int(
                    SystemSetting.get_setting('max_audio_only_video_size_mb', regular_mb * 4)
                )
                ceiling_mb = max(regular_mb, audio_only_mb)
                current_app.config['MAX_CONTENT_LENGTH'] = ceiling_mb * 1024 * 1024
                current_app.logger.info(
                    f"Updated MAX_CONTENT_LENGTH to {ceiling_mb}MB "
                    f"(regular={regular_mb}, audio_only={audio_only_mb})"
                )
            except (ValueError, TypeError):
                pass

        if user_default:
            return jsonify({**setting.to_dict(), 'users_updated': users_updated})
        return jsonify(setting.to_dict())
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating setting {key}: {e}")
        return internal_error(e)


# --- LLM models and role assignments ----------------------------------------


class _AdminBodyError(Exception):
    """A request body that is missing, malformed or not an object.

    ``response`` is the answer to send.
    """

    def __init__(self, response):
        super().__init__('unusable request body')
        self.response = response


def _admin_payload(optional=False):
    """The JSON object body of a request.

    Parsed strictly: a malformed body, a content type other than JSON or a
    value that is not an object is a 400 or 415 with an error code, never an
    empty object. With optional=True a request without a body reads as {}.
    """
    payload, error = json_object_body(optional=optional)
    if error:
        raise _AdminBodyError(error)
    return payload


def _body_error_response(error):
    """The ready response for a body error, or None otherwise."""
    return error.response if isinstance(error, _AdminBodyError) else None


def _llm_role_or_error(role):
    """The canonical role name, or a ready 400 response."""
    try:
        return llm_config.normalize_role(role), None
    except llm_config.LLMConfigError as error:
        return None, _llm_error_response(error)


def _llm_error_response(error):
    """The response for a rejected LLM model or assignment change."""
    response = _body_error_response(error)
    if response is not None:
        return response
    body = api_error(error.code, **error.params)
    if isinstance(error, llm_config.LLMModelNotFound):
        return jsonify(body), 404
    if isinstance(error, llm_config.LLMModelInUse):
        return jsonify({**body, 'roles': list(error.roles)}), 409
    return jsonify(body), 400


def _llm_roles_response():
    """The assignments and the effective configuration of every role.

    A stored id that no longer matches a configured model reads as
    unassigned, exactly as it resolves, so the UI never selects an option
    that is not in the list.
    """
    document = llm_config.load_document()
    model_ids = {model['id'] for model in document['models']}
    assignments = {
        role: (model_id if model_id in model_ids else None)
        for role, model_id in document['assignments'].items()
    }
    return {
        'assignments': assignments,
        'roles': {role: llm_config.public_config(role) for role in llm_config.ROLES},
    }


def _ask_provider_for_models(base_url, api_key):
    """The models the provider lists at {base_url}/models."""
    headers = {'Accept': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    response = httpx.get(f'{base_url}/models', headers=headers, timeout=20.0)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise TypeError('the answer is not a JSON object')
    return [
        {'id': model['id'], 'owned_by': model.get('owned_by')}
        for model in (body.get('data') or [])
        if isinstance(model, dict) and model.get('id')
    ]


def _llm_discovery_failure(base_url, error):
    """A 502 that says why the provider could not be reached."""
    if isinstance(error, httpx.HTTPStatusError):
        body = api_error('llm_provider_http_error',
                         status=error.response.status_code, url=f'{base_url}/models')
    elif isinstance(error, httpx.TimeoutException):
        body = api_error('llm_provider_timeout', url=base_url)
    elif isinstance(error, httpx.ConnectError):
        body = api_error('llm_provider_unreachable', url=base_url)
    else:
        body = api_error('llm_provider_unexpected_answer', detail=error)
    return jsonify({**body, 'success': False}), 502


_PROBE_FIELDS = frozenset({'base_url', 'api_key', 'model_id'})


def _probe_target(payload):
    """The provider URL and key a discovery or test request describes.

    A saved model may be given as the base; a masked or empty key then keeps
    its stored secret, so a test does not ask for the key again. The stored
    key goes only to the base URL it was saved with: for another URL, only a
    key entered now is sent.
    """
    unknown = sorted(payload.keys() - _PROBE_FIELDS)
    if unknown:
        raise llm_config.LLMConfigError(
            f"Unknown field(s): {', '.join(unknown)}",
            'llm_unknown_fields', fields=', '.join(unknown))
    model_id = payload.get('model_id')
    if model_id is not None and (not isinstance(model_id, str) or not model_id.strip()):
        raise llm_config.LLMConfigError('model_id must be the id of a configured model',
                                        'llm_invalid_model_id')
    saved_url, saved_key = llm_config.saved_connection(model_id.strip()) if model_id else ('', '')
    base_url = payload.get('base_url')
    if base_url is None or (isinstance(base_url, str) and not base_url.strip()):
        base_url = saved_url
    base_url = llm_config.normalize_base_url(base_url)
    if base_url != saved_url:
        api_key = llm_config.new_key(payload.get('api_key'), saved_key)
    else:
        api_key = llm_config.merge_api_key(payload.get('api_key'), saved_key)
    return base_url, api_key


def _probe_response(payload):
    """Ask the provider for its models and answer with the list or an error."""
    try:
        base_url, api_key = _probe_target(payload)
    except llm_config.LLMConfigError as error:
        return _llm_error_response(error)

    try:
        models = _ask_provider_for_models(base_url, api_key)
    except httpx.HTTPError as error:
        return _llm_discovery_failure(base_url, error)
    except (TypeError, ValueError) as error:
        return jsonify({**api_error('llm_provider_unexpected_answer', detail=error),
                        'success': False}), 502
    return jsonify({'success': True, 'models': models})


@admin_bp.route('/admin/llm-config', methods=['GET'])
@login_required
def admin_get_llm_config():
    """The configured models, their assignments and each role in effect.

    API keys are write-only: a stored key reads as the mask, in the models
    and in the roles alike (#661).
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    return jsonify({
        'models': llm_config.list_models(),
        'masked_api_key': llm_config.MASKED_API_KEY,
        'model_limit': llm_config.MAX_MODELS,
        **_llm_roles_response(),
    })


@admin_bp.route('/admin/llm-config/models', methods=['POST'])
@login_required
def admin_create_llm_model():
    """Add a configured model."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        result = llm_config.create_model(_admin_payload())
    except (llm_config.LLMConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _llm_error_response(error)

    audit.record_in_tx('admin.llm_model.created',
                       details={'model': result.model['id'], 'fields': list(result.changed_fields)})
    db.session.commit()
    return jsonify({'success': True, 'model': result.model}), 201


@admin_bp.route('/admin/llm-config/models/<model_id>', methods=['POST'])
@login_required
def admin_update_llm_model(model_id):
    """Change a configured model. Omitted fields keep their value."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        result = llm_config.update_model(model_id, _admin_payload())
    except (llm_config.LLMConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _llm_error_response(error)

    if result.changed_fields:
        audit.record_in_tx('admin.llm_model.changed',
                           details={'model': model_id, 'fields': list(result.changed_fields)})
    db.session.commit()
    return jsonify({'success': True, 'model': result.model})


@admin_bp.route('/admin/llm-config/models/<model_id>', methods=['DELETE'])
@login_required
def admin_delete_llm_model(model_id):
    """Delete a model that no role uses."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        removed = llm_config.delete_model(model_id)
    except llm_config.LLMConfigError as error:
        db.session.rollback()
        return _llm_error_response(error)

    audit.record_in_tx('admin.llm_model.deleted', details={'model': removed['id']})
    db.session.commit()
    return jsonify({'success': True})


@admin_bp.route('/admin/llm-config/assignments/<role>', methods=['POST'])
@login_required
def admin_assign_llm_model(role):
    """Assign a model to a role, or revert it to the environment with null."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    role, error = _llm_role_or_error(role)
    if error:
        return error

    try:
        payload = _admin_payload()
        # model_id is required: null returns the role to the environment, so
        # a body without it must not read as that choice.
        if 'model_id' not in payload:
            raise llm_config.LLMConfigError('model_id is required',
                                            'missing_required_field', field='model_id')
        change = llm_config.assign_model(role, payload['model_id'])
    except (llm_config.LLMConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _llm_error_response(error)

    if change.old != change.new:
        if change.new is None:
            audit.record_in_tx('admin.llm_role.reverted',
                               details={'role': change.role, 'old': change.old})
        else:
            audit.record_in_tx('admin.llm_role.assigned',
                               details={'role': change.role, 'model': change.new, 'old': change.old})
    db.session.commit()
    return jsonify({'success': True, **_llm_roles_response()})


@admin_bp.route('/admin/llm-config/assignments/<role>', methods=['DELETE'])
@login_required
def admin_revert_llm_assignment(role):
    """Return a role to its environment configuration."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    role, error = _llm_role_or_error(role)
    if error:
        return error

    change = llm_config.clear_assignment(role)
    if change.old is not None:
        audit.record_in_tx('admin.llm_role.reverted',
                           details={'role': role, 'old': change.old})
    db.session.commit()
    return jsonify({'success': True, **_llm_roles_response()})


@admin_bp.route('/admin/llm-config/test', methods=['POST'])
@login_required
def admin_probe_llm_configuration():
    """Discover or test a provider with the values of a form, nothing saved."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        payload = _admin_payload(optional=True)
    except _AdminBodyError as error:
        return _llm_error_response(error)
    return _probe_response(payload)


@admin_bp.route('/admin/llm-config/models/<model_id>/test', methods=['POST'])
@login_required
def admin_test_llm_model(model_id):
    """Test a saved model, with optional base_url and api_key overrides."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        payload = _admin_payload(optional=True)
        unsupported_fields = sorted(payload.keys() - {'base_url', 'api_key'})
        if unsupported_fields:
            fields = ', '.join(unsupported_fields)
            raise llm_config.LLMConfigError(
                f'Unsupported model test override field(s): {fields}',
                'llm_unknown_fields', fields=fields)
        llm_config.get_model(model_id)
    except (llm_config.LLMConfigError, _AdminBodyError) as error:
        return _llm_error_response(error)
    payload['model_id'] = model_id
    return _probe_response(payload)


@admin_bp.route('/admin/user-defaults', methods=['GET'])
@login_required
def admin_user_defaults():
    """The defaults for user settings (#584), with the value in effect."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import user_defaults
    return jsonify({'defaults': user_defaults.describe()})


@admin_bp.route('/admin/user-defaults/<key>/accounts', methods=['GET'])
@login_required
def admin_user_default_accounts(key):
    """The number of accounts that still have the default in effect. The
    admin page asks before a default is changed (#584)."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import user_defaults
    user_default = user_defaults.get(key)
    if user_default is None:
        return jsonify(api_error('unknown_user_default')), 404
    value = user_default.current()
    return jsonify({'key': key, 'value': value, 'count': user_defaults.accounts_on(user_default, value)})

# --- Configuration API ---


@admin_bp.route('/admin/auto-deletion/run', methods=['POST'])
@login_required
@audit.emits('admin.retention.run')
def run_auto_deletion():
    """Admin endpoint to manually trigger auto-deletion process."""
    if not current_user.is_admin:
        return jsonify(api_error('admin_required')), 403

    try:
        stats = process_auto_deletion()
        if isinstance(stats, dict) and 'checked' in stats:
            audit.record_in_tx('admin.retention.run', details={
                name: int(stats.get(name) or 0)
                for name in ('checked', 'deleted_audio_only', 'deleted_full', 'errors')})
            db.session.commit()
        return jsonify(stats)
    except Exception as e:
        current_app.logger.error(f"Error running auto-deletion: {e}")
        return internal_error(e)



@admin_bp.route('/admin/auto-deletion/stats', methods=['GET'])
@login_required
def get_auto_deletion_stats():
    """Get statistics about recordings eligible for auto-deletion."""
    if not current_user.is_admin:
        return jsonify(api_error('admin_required')), 403

    try:
        stats = {
            'enabled': _self.ENABLE_AUTO_DELETION,
            'global_retention_days': _self.GLOBAL_RETENTION_DAYS,
            'deletion_mode': _self.DELETION_MODE,
            'eligible_count': 0,
            'exempted_count': 0,
            'no_retention_count': 0,
            'archived_count': 0
        }

        if _self.ENABLE_AUTO_DELETION:
            # Check ALL completed recordings (per-recording retention)
            all_recordings = Recording.query.filter(
                Recording.status == 'COMPLETED'
            ).all()

            eligible = 0
            exempted = 0
            no_retention = 0
            current_time = datetime.utcnow()

            for recording in all_recordings:
                # Check if exempt from deletion entirely
                if is_recording_exempt_from_deletion(recording):
                    exempted += 1
                    continue

                # Get the effective retention period for this recording
                retention_days = get_retention_days_for_recording(recording)

                if not retention_days:
                    no_retention += 1
                    continue

                # Calculate cutoff for this specific recording
                cutoff_date = current_time - timedelta(days=retention_days)

                # Check if past retention period
                if recording.created_at < cutoff_date:
                    eligible += 1

            stats['eligible_count'] = eligible
            stats['exempted_count'] = exempted
            stats['no_retention_count'] = no_retention

        # Count already archived recordings
        stats['archived_count'] = Recording.query.filter(
            Recording.audio_deleted_at.is_not(None)
        ).count()

        return jsonify(stats)
    except Exception as e:
        current_app.logger.error(f"Error fetching auto-deletion stats: {e}")
        return internal_error(e)



@admin_bp.route('/api/admin/migrate_recordings', methods=['POST'])
@login_required
@audit.emits('admin.inquire.processed')
def migrate_existing_recordings_api():
    """API endpoint to migrate existing recordings for inquire mode (admin only)."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized_admin_required')), 403
    
    try:
        # Count recordings that need processing
        completed_recordings = Recording.query.filter_by(status='COMPLETED').all()
        recordings_needing_processing = []
        
        for recording in completed_recordings:
            if recording.transcription:  # Has transcription
                chunk_count = TranscriptChunk.query.filter_by(recording_id=recording.id).count()
                if chunk_count == 0:  # No chunks yet
                    recordings_needing_processing.append(recording)
        
        if len(recordings_needing_processing) == 0:
            return jsonify({
                'success': True,
                'message': translate('server.apiMessage.inquireAllProcessed'),
                'processed': 0,
                'total': len(completed_recordings)
            })
        
        # Process in small batches to avoid timeout
        batch_size = min(5, len(recordings_needing_processing))  # Process max 5 at a time
        processed = 0
        errors = 0
        
        for i in range(min(batch_size, len(recordings_needing_processing))):
            recording = recordings_needing_processing[i]
            try:
                success = process_recording_chunks(recording.id)
                if success:
                    processed += 1
                else:
                    errors += 1
            except Exception as e:
                current_app.logger.error(f"Error processing recording {recording.id} for migration: {e}")
                errors += 1
        
        remaining = max(0, len(recordings_needing_processing) - batch_size)

        audit.record_in_tx('admin.inquire.processed', details={
            'processed': processed, 'failed': errors,
            'total': len(recordings_needing_processing), 'force': False})
        db.session.commit()

        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.inquireProcessedRemaining',
                                 processed=processed, remaining=remaining),
            'processed': processed,
            'errors': errors,
            'remaining': remaining,
            'total': len(recordings_needing_processing)
        })
        
    except Exception as e:
        current_app.logger.error(f"Error in migration API: {e}")
        return internal_error(e)


# --- Auto-Processing File Monitor Integration ---


@admin_bp.route('/admin/auto-process/status', methods=['GET'])
@login_required
def admin_get_auto_process_status():
    """Get the status of the automated file processing system."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    try:
        _, _, get_file_monitor_status = get_file_monitor_functions(current_app._get_current_object())
        status = get_file_monitor_status()
        
        # Add configuration info
        config = {
            'enabled': os.environ.get('ENABLE_AUTO_PROCESSING', 'false').lower() == 'true',
            'watch_directory': os.environ.get('AUTO_PROCESS_WATCH_DIR', '/data/auto-process'),
            'check_interval': int(os.environ.get('AUTO_PROCESS_CHECK_INTERVAL', '30')),
            'mode': os.environ.get('AUTO_PROCESS_MODE', 'admin_only'),
            'default_username': os.environ.get('AUTO_PROCESS_DEFAULT_USERNAME')
        }
        
        return jsonify({
            'status': status,
            'config': config
        })
        
    except Exception as e:
        current_app.logger.error(f"Error getting auto-process status: {e}")
        return internal_error(e)



@admin_bp.route('/admin/auto-process/start', methods=['POST'])
@login_required
def admin_start_auto_process():
    """Start the automated file processing system."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    try:
        start_file_monitor, _, _ = get_file_monitor_functions(current_app._get_current_object())
        start_file_monitor()
        return jsonify({'success': True, 'message': translate('server.apiMessage.autoProcessingStarted')})
    except Exception as e:
        current_app.logger.error(f"Error starting auto-process: {e}")
        return internal_error(e)



@admin_bp.route('/admin/auto-process/stop', methods=['POST'])
@login_required
def admin_stop_auto_process():
    """Stop the automated file processing system."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    try:
        _, stop_file_monitor, _ = get_file_monitor_functions(current_app._get_current_object())
        stop_file_monitor()
        return jsonify({'success': True, 'message': translate('server.apiMessage.autoProcessingStopped')})
    except Exception as e:
        current_app.logger.error(f"Error stopping auto-process: {e}")
        return internal_error(e)



@admin_bp.route('/admin/auto-process/config', methods=['POST'])
@login_required
def admin_update_auto_process_config():
    """Update auto-processing configuration (requires restart)."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_configuration_data')), 400
        
        # This endpoint would typically update environment variables or config files
        # For now, we'll just return the current config and note that restart is required
        return jsonify({
            'success': True, 
            'message': translate('server.apiMessage.configUpdatedRestartRequired'),
            'note': 'Environment variables need to be updated manually and application restarted.'
        })
        
    except Exception as e:
        current_app.logger.error(f"Error updating auto-process config: {e}")
        return internal_error(e)



@admin_bp.route('/admin/auto-process/trigger', methods=['POST'])
@login_required
def admin_trigger_auto_process():
    """Trigger an immediate auto-process scan cycle."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        from src.file_monitor import file_monitor
        if not file_monitor or not file_monitor.running:
            return jsonify(api_error('auto_processing_not_running')), 400

        import threading
        def run_scan():
            try:
                file_monitor._update_user_cache()
                if file_monitor.mode == 'admin_only':
                    file_monitor._scan_admin_directory()
                elif file_monitor.mode == 'user_directories':
                    file_monitor._scan_user_directories()
                elif file_monitor.mode == 'single_user':
                    file_monitor._scan_single_user_directory()
            except Exception as e:
                file_monitor.logger.error(f"Error during triggered scan: {e}", exc_info=True)

        thread = threading.Thread(target=run_scan, daemon=True)
        thread.start()

        return jsonify({'success': True, 'message': translate('server.apiMessage.scanTriggered')})

    except Exception as e:
        current_app.logger.error(f"Error triggering auto-process scan: {e}")
        return internal_error(e)



@admin_bp.route('/admin/inquire/process-recordings', methods=['POST'])
@login_required
@audit.emits('admin.inquire.processed')
def admin_process_recordings_for_inquire():
    """Process recordings for inquire mode (chunk and embed them).

    Default behaviour processes only recordings that do not yet have chunks.
    Pass ``force=true`` in the JSON body to re-embed every completed
    recording regardless of existing chunks. This is the migration path after
    swapping ``EMBEDDING_MODEL`` or ``EMBEDDING_BASE_URL``: the old vectors
    are deleted and replaced with vectors from the new configuration.

    Body fields:
        force (bool, optional, default false): re-embed all recordings
        batch_size (int, optional, default 10): commit cadence
        max_recordings (int, optional): cap the number processed in one call
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        # A body is required, as before ({} for the defaults)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        # Whole numbers and a flag, checked before any work (#687)
        batch_size = data.get('batch_size', 10)
        if batch_size is None:
            batch_size = 10
        if not is_int(batch_size) or not 1 <= batch_size <= 1000:
            return jsonify(api_error('field_out_of_range', field='batch_size', min=1, max=1000)), 400
        max_recordings = data.get('max_recordings', None)
        if max_recordings is not None and (not is_int(max_recordings) or not 1 <= max_recordings <= DB_INT_MAX):
            return jsonify(api_error('field_out_of_range', field='max_recordings', min=1, max=DB_INT_MAX)), 400
        flags, flag_error = flag_fields(data, ('force',))
        if flag_error:
            return flag_error
        force = flags.get('force', False)

        if force:
            # Re-embed every recording that has a usable transcription, plus
            # any recording that already has chunks stored. The chunks-already-
            # stored case matters because a recording can be in a non-COMPLETED
            # state (PROCESSING, SUMMARIZING, FAILED) while still holding stale
            # vectors from the previous embedding configuration. Filtering on
            # status alone leaves those ghost chunks behind and produces the
            # "X.shape[1] == new while Y.shape[1] == old" warnings on every
            # subsequent search until they are cleaned up.
            recordings_with_chunks_subq = db.session.query(
                TranscriptChunk.recording_id
            ).distinct()
            recordings_needing_processing = Recording.query.filter(
                db.or_(
                    db.and_(
                        Recording.status == 'COMPLETED',
                        Recording.transcription.isnot(None),
                        Recording.transcription != '',
                    ),
                    Recording.id.in_(recordings_with_chunks_subq),
                )
            ).all()
        else:
            # Only process recordings that have no chunks yet.
            recordings_with_chunks = db.session.query(TranscriptChunk.recording_id).distinct()
            recordings_needing_processing = Recording.query.filter(
                Recording.status == 'COMPLETED',
                Recording.transcription.isnot(None),
                Recording.transcription != '',
                ~Recording.id.in_(recordings_with_chunks)
            ).all()

        if max_recordings:
            recordings_needing_processing = recordings_needing_processing[:int(max_recordings)]

        total_to_process = len(recordings_needing_processing)

        if total_to_process == 0:
            return jsonify({
                'success': True,
                'message': translate('server.apiMessage.noRecordingsToReembed' if force
                                     else 'server.apiMessage.inquireAllProcessed'),
                'processed': 0,
                'total': 0,
                'force': force,
            })

        processed = 0
        failed = []

        # Number of times to retry each recording after the first pass. The
        # underlying _api_embed already retries transient errors; this layer
        # catches whole-pipeline failures (DB lock contention, partial
        # provider responses, anything that produced a False return).
        retry_passes = max(0, int(data.get('retry_passes', 2)))

        def _attempt_recording(recording, attempt_label):
            """Run process_recording_chunks for one recording.

            Returns ``(success: bool, error: Optional[str])``. Any exception
            is caught and converted to an error string so a single bad row
            cannot abort the whole sweep.
            """
            try:
                ok = process_recording_chunks(recording.id)
            except Exception as exc:
                current_app.logger.error(
                    f"Admin API: Failed to process recording {recording.id} "
                    f"({attempt_label}): {exc}"
                )
                # The kind of the error only: its text can quote the transcript.
                return False, describe_error(exc)
            if ok:
                current_app.logger.info(
                    f"Admin API: {'Re-embedded' if force else 'Processed chunks for'} "
                    f"recording ({attempt_label}): {recording.id}"
                )
                return True, None
            return False, 'Processing returned false'

        # First pass: try every recording once.
        retry_queue = []
        for recording in recordings_needing_processing:
            ok, err = _attempt_recording(recording, 'pass 1')
            if ok:
                processed += 1
            else:
                retry_queue.append((recording, err))

            if processed % batch_size == 0:
                db.session.commit()

        # Subsequent passes: retry any recording that did not succeed.
        # Backoff between passes lets a temporarily overloaded provider
        # recover before we hammer it again.
        for pass_num in range(2, retry_passes + 2):
            if not retry_queue:
                break
            import time as _t
            _t.sleep(min(15, 2 ** (pass_num - 1)))
            current_app.logger.info(
                f"Admin API: retry pass {pass_num} on {len(retry_queue)} recordings"
            )
            still_failing = []
            for recording, prev_err in retry_queue:
                ok, err = _attempt_recording(recording, f'pass {pass_num}')
                if ok:
                    processed += 1
                else:
                    still_failing.append((recording, err or prev_err))
            retry_queue = still_failing

        # Anything still in retry_queue after the last pass is recorded as failed.
        for recording, err in retry_queue:
            # Ids and the kind of the error. The recordings belong to other
            # users, so no title is returned to the administrator.
            failed.append({
                'id': recording.id,
                'reason': err or 'Processing returned false',
                'attempts': retry_passes + 1,
            })

        audit.record_in_tx('admin.inquire.processed', details={
            'processed': processed, 'failed': len(failed),
            'total': total_to_process, 'force': force})
        db.session.commit()

        # On a successful force re-embed, refresh the stored identifier so the
        # mismatch warning clears.
        if force and processed > 0 and not failed:
            try:
                from src.models import SystemSetting
                from src.services.embeddings import EMBEDDING_IDENTIFIER
                SystemSetting.set_setting(
                    key='embedding_identifier',
                    value=EMBEDDING_IDENTIFIER,
                    description='Identifier of the embedding provider and model that produced the stored chunk vectors. Used to detect dimensionality and semantic-space mismatches at startup.',
                    setting_type='string',
                )
            except Exception as e:
                current_app.logger.warning(f"Failed to refresh embedding_identifier after re-embed: {e}")

        if force:
            message = translate('server.apiMessage.embeddingsReembeddedCount',
                                processed=processed, total=total_to_process)
        else:
            message = translate('server.apiMessage.embeddingsProcessedCount',
                                processed=processed, total=total_to_process)
        return jsonify({
            'success': True,
            'message': message,
            'processed': processed,
            'total': total_to_process,
            'failed': failed,
            'force': force,
        })

    except Exception as e:
        current_app.logger.error(f"Error in admin process recordings endpoint: {e}")
        db.session.rollback()
        return internal_error(e)



@admin_bp.route('/admin/inquire/status', methods=['GET'])
@login_required
def admin_inquire_status():
    """Get the status of recordings for inquire mode."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    try:
        from src.services.embeddings import (
            EMBEDDING_MODEL, EMBEDDING_BASE_URL, EMBEDDING_IDENTIFIER,
            USE_API_EMBEDDINGS, EMBEDDING_DIMENSIONS,
        )
        from src.models import SystemSetting, TokenUsage
        from sqlalchemy import func

        # Count total completed recordings
        total_completed = Recording.query.filter_by(status='COMPLETED').count()

        # Count recordings with transcriptions
        recordings_with_transcriptions = Recording.query.filter(
            Recording.status == 'COMPLETED',
            Recording.transcription.isnot(None),
            Recording.transcription != ''
        ).count()

        # Count recordings that have been processed for inquire mode
        processed_recordings = db.session.query(Recording.id).join(
            TranscriptChunk, Recording.id == TranscriptChunk.recording_id
        ).distinct().count()

        # Count recordings that still need processing (have transcription but no chunks)
        need_processing = db.session.query(func.count(Recording.id)).filter(
            Recording.status == 'COMPLETED',
            Recording.transcription.isnot(None),
            Recording.transcription != '',
            ~Recording.id.in_(db.session.query(TranscriptChunk.recording_id).distinct())
        ).scalar() or 0

        # Total chunks across the system
        total_chunks = TranscriptChunk.query.count()

        # Detect embedded chunks that pre-date the current configuration. The
        # stored identifier is what produced the existing vectors; if it does
        # not match the current EMBEDDING_IDENTIFIER, those chunks are stale
        # and Inquire mode will return wrong results until they are re-embedded.
        stored_identifier = SystemSetting.get_setting('embedding_identifier', None)
        if stored_identifier is None:
            legacy = SystemSetting.get_setting('embedding_model_name', None)
            stored_identifier = f"local::{legacy}" if legacy else None

        identifier_mismatch = bool(
            stored_identifier and stored_identifier != EMBEDDING_IDENTIFIER and total_chunks > 0
        )

        # Embedding-API usage aggregates (lifetime totals across all users).
        usage_rows = TokenUsage.query.filter_by(operation_type='embedding').all()
        embedding_usage = {
            'total_tokens': sum(u.total_tokens for u in usage_rows),
            'total_cost': sum((u.cost or 0.0) for u in usage_rows),
            'request_count': sum(u.request_count for u in usage_rows),
        }

        return jsonify({
            'total_completed_recordings': total_completed,
            'recordings_with_transcriptions': recordings_with_transcriptions,
            'processed_for_inquire': processed_recordings,
            'need_processing': need_processing,
            'total_chunks': total_chunks,
            'embeddings_available': EMBEDDINGS_AVAILABLE,
            # Embedding configuration surfaced to the UI
            'embedding_model': EMBEDDING_MODEL,
            'embedding_provider': 'api' if USE_API_EMBEDDINGS else 'local',
            # Chunking configuration (segment-aware since the speaker/timestamp
            # chunk metadata rework; 'legacy' = plain 500-char windows)
            'chunking_strategy': os.environ.get('CHUNKING_STRATEGY', 'segment').strip().lower(),
            'chunk_target_chars': int(os.environ.get('CHUNK_TARGET_CHARS', '1400')),
            'embedding_base_url': EMBEDDING_BASE_URL or None,
            'embedding_dimensions_override': EMBEDDING_DIMENSIONS,
            'embedding_identifier': EMBEDDING_IDENTIFIER,
            'embedding_identifier_stored': stored_identifier,
            'embedding_identifier_mismatch': identifier_mismatch,
            # Embedding-API usage (only meaningful in API mode; local mode = 0)
            'embedding_usage': embedding_usage,
        })

    except Exception as e:
        current_app.logger.error(f"Error getting inquire status: {e}")
        return internal_error(e)

# --- Group Management API (Admin Only) ---



# --- Voice embedding compatibility (#380) ---------------------------------

@admin_bp.route('/admin/voice-embeddings/status', methods=['GET'])
@login_required
def admin_voice_embedding_status():
    """Report whether the backend still produces compatible voice embeddings.

    Reads the stored verdict only. Probing costs a real transcription, so it
    is never done on a page load.
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    from src.services.voice_embedding_check import get_status
    return jsonify(get_status(current_app))


@admin_bp.route('/admin/voice-embeddings/check', methods=['POST'])
@login_required
def admin_voice_embedding_check():
    """Re-run the check now, regardless of whether the backend looks changed."""
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    from src.services.voice_embedding_check import check_voice_embeddings
    result = check_voice_embeddings(current_app, force=True)
    current_app.config['VOICE_EMBEDDING_STATUS'] = result
    return jsonify(result)


@admin_bp.route('/admin/voice-embeddings/rebaseline', methods=['POST'])
@login_required
def admin_voice_embedding_rebaseline():
    """Accept the current backend as the reference.

    For when the change was intentional and the voice profiles have been
    rebuilt against the new model, or are being abandoned. This discards the
    embedding the existing profiles were built against, so it cannot be undone
    by restoring the old backend.
    """
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403

    from src.services.voice_embedding_check import rebaseline
    result = rebaseline(current_app)
    current_app.config['VOICE_EMBEDDING_STATUS'] = result
    current_app.logger.info(
        "Voice embedding reference re-baselined by admin user %s", current_user.id)
    return jsonify(result)


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_INTERNAL_SHARING',
    'ENABLE_AUTO_DELETION',
    'GLOBAL_RETENTION_DAYS',
    'DELETION_MODE',
)


# --- ASR (transcription) models ---------------------------------------------


def _asr_error_response(error):
    from src.services import asr_config as _ac

    response = _body_error_response(error)
    if response is not None:
        return response
    if isinstance(error, _ac.ASRProfileNotFound):
        return jsonify(api_error('asr_profile_not_found', profile=error.profile_id)), 404
    if isinstance(error, _ac.ASRProfileLabelTaken):
        return jsonify(api_error('asr_profile_label_taken', label=error.label)), 400
    if isinstance(error, _ac.ASRProfileLimitReached):
        return jsonify(api_error('asr_profile_limit_reached', limit=error.limit)), 400
    if isinstance(error, _ac.ASRProfileNotVisible):
        return jsonify(api_error('asr_profile_not_visible', profile=error.profile_id)), 400
    body = api_error('invalid_asr_config')
    body['detail'] = str(error)
    return jsonify(body), 400


def _asr_connectors():
    from src.services.transcription.registry import get_registry

    return get_registry().list_connectors()


def _asr_probe_request():
    """The ``(profile_id, values)`` pair a test or discovery request names.

    ``values`` is None for a saved profile tested as stored, otherwise the
    connector and config the modal holds, with the stored config merged by the
    service so an unchanged secret is not lost.
    """
    from src.services import asr_config as _ac

    payload = _admin_payload(optional=True)
    profile_id = payload.get('profile_id')
    if profile_id is not None:
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise _ac.ASRConfigError('profile_id must be a non-empty string')
        profile_id = profile_id.strip()
    values = None
    if 'connector' in payload or 'config' in payload:
        config = payload.get('config')
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise _ac.ASRConfigError('config must be a JSON object')
        values = {'connector': payload.get('connector'), 'config': config}
    if profile_id is None and values is None:
        raise _ac.ASRConfigError('profile_id or connector is required')
    from_environment = payload.get('from_environment', False)
    if not isinstance(from_environment, bool):
        raise _ac.ASRConfigError('from_environment must be true or false')
    return profile_id, values, from_environment


def _asr_probe_response(probe):
    """Render a ProbeResult with the documented status codes."""
    from src.services.transcription.base import ProbeResult

    assert isinstance(probe, ProbeResult)
    if not probe.ok:
        if probe.status is not None:
            return jsonify({
                'success': False,
                'ok': False,
                'error': 'asr_provider_http_error',
                'status': probe.status,
                'detail': probe.message,
                **({'code': probe.code} if probe.code else {}),
            }), 502
        return jsonify({
            'success': False,
            'ok': False,
            'error': 'asr_provider_unreachable',
            'detail': probe.message or 'The provider did not answer.',
        }), 502
    return jsonify({
        'success': True,
        'ok': True,
        'models': probe.models,
        'message': probe.message or 'Connected.',
    })


def _asr_unsupported_response(error):
    # No message: the exception text names the connector class, which means
    # nothing to an admin. The two admin surfaces fall back to their localized
    # "no connection test" string.
    return jsonify({
        'success': True,
        'ok': False,
        'unsupported': True,
    })


@admin_bp.route('/admin/asr-config', methods=['GET'])
@login_required
def admin_get_asr_config():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    _ac.ensure_migrated()
    # The environment profile is not stored: it is the synthetic profile the
    # connector resolves from the process environment. Its secrets are masked
    # like a stored profile's; a form started from it sends from_environment
    # and the server fills them in (#661 convention).
    return jsonify({
        'models': _ac.list_models(),
        'masked_api_key': _ac.MASKED_API_KEY,
        'model_limit': _ac.MAX_MODELS,
        'default': _ac.default_profile_id(),
        'connectors': _asr_connectors(),
        # None when the environment configures no usable transcription
        # service: the panel then shows no environment row.
        'environment': _ac.environment_profile(),
        # False when a recording without a chosen model has no connector: no
        # default is marked and the environment configures no service. The
        # page shows a notice in that state.
        'configured': _ac.transcription_configured(),
    })


@admin_bp.route('/admin/asr-config/models', methods=['POST'])
@login_required
def admin_create_asr_model():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    try:
        result = _ac.create_profile(_admin_payload())
    except (_ac.ASRConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _asr_error_response(error)
    audit.record_in_tx('admin.asr_model.created',
                       details={'model': result.model['id'], 'fields': list(result.changed_fields)})
    db.session.commit()
    return jsonify({'success': True, 'model': result.model}), 201


@admin_bp.route('/admin/asr-config/models/<profile_id>', methods=['POST'])
@login_required
def admin_update_asr_model(profile_id):
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    try:
        result = _ac.update_profile(profile_id, _admin_payload())
    except (_ac.ASRConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _asr_error_response(error)
    if result.changed_fields:
        audit.record_in_tx('admin.asr_model.changed',
                           details={'model': profile_id, 'fields': list(result.changed_fields)})
        db.session.commit()
    return jsonify({'success': True, 'model': result.model})


@admin_bp.route('/admin/asr-config/models/<profile_id>', methods=['DELETE'])
@login_required
def admin_delete_asr_model(profile_id):
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    try:
        removed = _ac.delete_profile(profile_id)
    except _ac.ASRConfigError as error:
        db.session.rollback()
        return _asr_error_response(error)
    audit.record_in_tx('admin.asr_model.deleted', details={'model': removed['id']})
    db.session.commit()
    return jsonify({'success': True})


@admin_bp.route('/admin/asr-config/default', methods=['POST'])
@login_required
def admin_set_asr_default():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    try:
        payload = _admin_payload()
        # profile_id is required: null returns to the environment, so a body
        # without it must not read as that choice.
        if 'profile_id' not in payload:
            return jsonify(api_error('missing_required_field', field='profile_id')), 400
        profile_id = payload['profile_id']
        if profile_id is not None and not isinstance(profile_id, str):
            raise _ac.ASRConfigError('profile_id must be a string or null')
        change = _ac.set_default(profile_id)
    except (_ac.ASRConfigError, _AdminBodyError) as error:
        db.session.rollback()
        return _asr_error_response(error)
    if change.old != change.new:
        audit.record_in_tx('admin.asr_default.changed',
                           details={'old': change.old, 'new': change.new})
        db.session.commit()
    return jsonify({'success': True, 'default': _ac.default_profile_id()})


@admin_bp.route('/admin/asr-config/import', methods=['POST'])
@login_required
def admin_import_asr_from_environment():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac

    try:
        result = _ac.import_from_environment()
    except _ac.ASRConfigError as error:
        db.session.rollback()
        return _asr_error_response(error)
    if not result.created:
        # The same profile is already stored: nothing changed, nothing audited.
        return jsonify({'success': True, 'model': result.model}), 200
    audit.record_in_tx('admin.asr_model.imported',
                       details={'model': result.model['id'], 'fields': list(result.changed_fields or [])})
    db.session.commit()
    return jsonify({'success': True, 'model': result.model}), 201


@admin_bp.route('/admin/asr-config/test', methods=['POST'])
@login_required
def admin_test_asr_config():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac
    from src.services.transcription.base import ProbeUnsupportedError

    try:
        profile_id, values, from_environment = _asr_probe_request()
        probe = _ac.probe_profile(profile_id, values, from_environment)
    except (_ac.ASRConfigError, _AdminBodyError) as error:
        return _asr_error_response(error)
    except ProbeUnsupportedError as error:
        return _asr_unsupported_response(error)
    return _asr_probe_response(probe)


@admin_bp.route('/admin/asr-config/discover', methods=['POST'])
@login_required
def admin_discover_asr_models():
    if not current_user.is_admin:
        return jsonify(api_error('unauthorized')), 403
    from src.services import asr_config as _ac
    from src.services.transcription.base import ProbeUnsupportedError

    try:
        profile_id, values, from_environment = _asr_probe_request()
        probe = _ac.discover_models(profile_id, values, from_environment)
    except (_ac.ASRConfigError, _AdminBodyError) as error:
        return _asr_error_response(error)
    except ProbeUnsupportedError as error:
        return _asr_unsupported_response(error)
    return _asr_probe_response(probe)
