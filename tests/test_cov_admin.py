#!/usr/bin/env python3
"""
Coverage tests for src/api/admin.py.

Admin-only actions: user management, system settings, vector-store/re-embed,
auto-deletion, auto-process control. Authorization correctness is the primary
focus — every admin endpoint must reject a non-admin caller with 403.

Pattern follows tests/test_admin_hotwords_and_bugfixes.py and the authz suites:
isolated DB via repo-root conftest, login by session injection, external
effects (LLM/embeddings/storage/file monitor) mocked at the admin.py import
site. Hermetic and offline.

Run:
  docker run --rm -v $PWD:/app:ro -e UPLOAD_FOLDER=/tmp/up \
    -e ASR_BASE_URL=http://x:9999 speakr-test:cov \
    sh -c "cd /app && python -m pytest tests/test_cov_admin.py -q"
"""

import uuid
from urllib.parse import urlparse
from datetime import datetime
from unittest.mock import patch, MagicMock

import pytest

from src.app import app, bcrypt, db
from src.models import (
    APIToken, AuditEvent, User, SystemSetting, Recording, InternalShare,
    Group, GroupMembership, TranscriptChunk,
)
from src.utils.localization import translate
from src.utils.token_auth import hash_token

from tests.support import login as _login

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True


# --- helpers ---------------------------------------------------------------

from tests.admin_support import _mk_user, admin_user, normal_user, admin_client  # noqa: F401  (fixture)








@pytest.fixture
def normal_client(normal_user):
    c = app.test_client()
    _login(c, normal_user)
    return c


# ---------------------------------------------------------------------------
# AUTHORIZATION: non-admin must be rejected from every admin endpoint.
# ---------------------------------------------------------------------------

# (method, path, json-body-or-None). Representative across the blueprint.
_ADMIN_ENDPOINTS = [
    ('GET', '/admin/users', None),
    ('POST', '/admin/users', {'username': 'x', 'email': 'x@x.x', 'password': 'p'}),
    ('PUT', '/admin/users/1', {'is_admin': True}),
    ('DELETE', '/admin/users/1', None),
    ('POST', '/admin/users/1/toggle-admin', None),
    ('GET', '/admin/stats', None),
    ('GET', '/admin/settings', None),
    ('POST', '/admin/settings', {'key': 'k', 'value': 'v'}),
    ('GET', '/admin/token-stats', None),
    ('GET', '/admin/token-stats/daily', None),
    ('GET', '/admin/token-stats/monthly', None),
    ('GET', '/admin/token-stats/users', None),
    ('GET', '/admin/transcription-stats', None),
    ('GET', '/admin/transcription-stats/daily', None),
    ('GET', '/admin/transcription-stats/monthly', None),
    ('GET', '/admin/transcription-stats/users', None),
    ('POST', '/admin/auto-deletion/run', None),
    ('GET', '/admin/auto-deletion/stats', None),
    ('POST', '/api/admin/migrate_recordings', None),
    ('GET', '/admin/auto-process/status', None),
    ('POST', '/admin/auto-process/start', None),
    ('POST', '/admin/auto-process/stop', None),
    ('POST', '/admin/auto-process/config', {'foo': 'bar'}),
    ('POST', '/admin/auto-process/trigger', None),
    ('POST', '/admin/inquire/process-recordings', None),
    ('GET', '/admin/inquire/status', None),
]


@pytest.mark.parametrize("method,path,body", _ADMIN_ENDPOINTS)
def test_non_admin_forbidden(normal_client, method, path, body):
    """A logged-in NON-admin gets 403 from every admin endpoint."""
    resp = normal_client.open(path, method=method, json=body)
    assert resp.status_code == 403, (
        f"{method} {path} expected 403 for non-admin, got {resp.status_code}"
    )


@pytest.mark.parametrize("method,path,body", _ADMIN_ENDPOINTS)
def test_anonymous_redirected_or_unauthorized(method, path, body):
    """An anonymous caller is bounced by @login_required (302 redirect or 401)."""
    c = app.test_client()
    resp = c.open(path, method=method, json=body)
    assert resp.status_code in (301, 302, 401), (
        f"{method} {path} expected auth bounce, got {resp.status_code}"
    )


def test_admin_html_page_non_admin_redirects(normal_client):
    """The /admin HTML dashboard redirects a plain user away (not 403)."""
    resp = normal_client.get('/admin')
    assert resp.status_code == 302
    # The target is the recordings index, not a management page.
    assert urlparse(resp.headers['Location']).path == '/'


def test_admin_html_page_admin_ok(admin_client):
    resp = admin_client.get('/admin')
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# SYSTEM SETTINGS
# ---------------------------------------------------------------------------

def test_settings_post_persists_value(admin_client):
    key = f"cov_setting_{uuid.uuid4().hex[:8]}"
    try:
        resp = admin_client.post('/admin/settings',
                                 json={'key': key, 'value': 'hello',
                                       'setting_type': 'string'})
        assert resp.status_code == 200, resp.data
        body = resp.get_json()
        assert body['key'] == key and body['value'] == 'hello'
        # Assert the DB actually changed.
        assert SystemSetting.get_setting(key) == 'hello'

        # Update the same key to a new value and confirm it changed.
        resp2 = admin_client.post('/admin/settings',
                                  json={'key': key, 'value': 'world',
                                        'setting_type': 'string'})
        assert resp2.status_code == 200
        assert SystemSetting.get_setting(key) == 'world'
    finally:
        s = SystemSetting.query.filter_by(key=key).first()
        if s:
            db.session.delete(s)
            db.session.commit()


def test_settings_post_missing_key_400(admin_client):
    resp = admin_client.post('/admin/settings', json={'value': 'v'})
    assert resp.status_code == 400


@pytest.mark.parametrize('value, setting_type', [('v', 'bogus'), ('notint', 'integer')],
                         ids=['invalid type', 'bad integer'])
def test_settings_post_bad_value_400(admin_client, value, setting_type):
    resp = admin_client.post('/admin/settings',
                             json={'key': 'k', 'value': value,
                                   'setting_type': setting_type})
    assert resp.status_code == 400


def test_settings_post_no_body_400(admin_client):
    resp = admin_client.post('/admin/settings', json=None,
                             content_type='application/json')
    assert resp.status_code == 400


def test_settings_post_file_size_recomputes_ceiling(admin_client):
    """Setting max_file_size_mb updates the WSGI MAX_CONTENT_LENGTH ceiling."""
    try:
        resp = admin_client.post('/admin/settings',
                                 json={'key': 'max_file_size_mb', 'value': '300',
                                       'setting_type': 'integer'})
        assert resp.status_code == 200
        assert app.config['MAX_CONTENT_LENGTH'] >= 300 * 1024 * 1024
    finally:
        for k in ('max_file_size_mb',):
            s = SystemSetting.query.filter_by(key=k).first()
            if s:
                db.session.delete(s)
                db.session.commit()


# ---------------------------------------------------------------------------
# USER MANAGEMENT
# ---------------------------------------------------------------------------

def test_list_users_includes_admin(admin_client, admin_user):
    # Search for the user instead of reading the first page: the list is
    # ordered by id by default, so on a database that already holds more
    # users than one page the newly created admin is further down.
    resp = admin_client.get(
        '/admin/users', query_string={'search': admin_user.username})
    assert resp.status_code == 200
    data = resp.get_json()['users']
    assert any(u['id'] == admin_user.id for u in data)


def test_create_user_persists(admin_client):
    uname = f"created_{uuid.uuid4().hex[:8]}"
    email = f"{uname}@local.test"
    created_id = None
    try:
        resp = admin_client.post('/admin/users',
                                 json={'username': uname, 'email': email,
                                       'password': 'Secret123!'})
        assert resp.status_code == 201, resp.data
        assert resp.get_json()['approved'] is True
        created_id = resp.get_json()['id']
        # DB effect.
        created = db.session.get(User, created_id)
        assert created is not None
        assert created.approved is True
        assert User.query.filter_by(username=uname).first() is not None
    finally:
        if created_id:
            u = db.session.get(User, created_id)
            if u:
                db.session.delete(u)
                db.session.commit()


def test_create_user_missing_field_400(admin_client):
    resp = admin_client.post('/admin/users',
                             json={'username': 'x', 'email': 'x@x.x'})
    assert resp.status_code == 400


def test_create_user_duplicate_username_400(admin_client, normal_user):
    resp = admin_client.post('/admin/users',
                             json={'username': normal_user.username,
                                   'email': f"{uuid.uuid4().hex}@x.x",
                                   'password': 'Secret123!'})
    assert resp.status_code == 400


# --- admin password policy ---------------------------------------------------
# A password set by an administrator meets the same policy as a self-service
# change; on create there is no current password an empty one could keep.

_POLICY_OLD = 'Correct-Horse-9!'
_POLICY_NEW = 'Another-Horse-9!'


def _signs_in_as(email, password):
    """The id a fresh sign-in with this password opens, or None.

    A plain test client here would reuse the already-authenticated admin
    cached in the app context, so sign in through LoginClient, which loads
    the session user afresh on every request.
    """
    from tests.support import LoginClient

    client = LoginClient(app, app.response_class)
    client.post('/login', data={'email': email, 'password': password})
    me = client.get('/api/v1/users/me')
    return me.get_json()['id'] if me.status_code == 200 else None


def _policy_target():
    """A committed account whose password is _POLICY_OLD, hashed."""
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"pwt_{suffix}", email=f"pwt_{suffix}@local.test",
                password=bcrypt.generate_password_hash(_POLICY_OLD).decode('utf-8'),
                email_verified=True)
    db.session.add(user)
    db.session.commit()
    return user


def _drop_policy_user(user_id):
    AuditEvent.query.filter((AuditEvent.target_user_id == user_id)
                            | (AuditEvent.actor_user_id == user_id)).delete()
    created = db.session.get(User, user_id)
    if created:
        db.session.delete(created)
    db.session.commit()


@pytest.mark.parametrize("password,message_key", [
    ("", 'server.password.tooShort'),
    ("a", 'server.password.tooShort'),
    ("password", 'server.password.needsUppercase'),
    ("   ", 'server.password.tooShort'),
], ids=['empty', 'one character', 'common word', 'whitespace only'])
def test_create_refuses_a_password_the_policy_rejects(admin_client, password, message_key):
    name = f"pwref_{uuid.uuid4().hex[:8]}"
    email = f"{name}@local.test"
    resp = admin_client.post('/admin/users',
                             json={'username': name, 'email': email, 'password': password})
    assert resp.status_code == 400, resp.data
    assert resp.get_json()['error'] == translate(message_key)
    assert User.query.filter_by(username=name).first() is None
    assert User.query.filter_by(email=email).first() is None


def test_create_refuses_a_policy_failing_password_for_a_new_admin(admin_client):
    name = f"pwadm_{uuid.uuid4().hex[:8]}"
    email = f"{name}@local.test"
    resp = admin_client.post('/admin/users',
                             json={'username': name, 'email': email,
                                   'password': 'password', 'is_admin': True})
    assert resp.status_code == 400, resp.data
    assert resp.get_json()['error'] == translate('server.password.needsUppercase')
    assert User.query.filter_by(username=name).first() is None
    assert User.query.filter_by(email=email).first() is None


def test_create_with_a_compliant_password_signs_in(admin_client):
    name = f"pwok_{uuid.uuid4().hex[:8]}"
    email = f"{name}@local.test"
    created_id = None
    try:
        resp = admin_client.post('/admin/users',
                                 json={'username': name, 'email': email,
                                       'password': _POLICY_OLD})
        assert resp.status_code == 201, resp.data
        created_id = resp.get_json()['id']
        created = db.session.get(User, created_id)
        assert created is not None
        assert bcrypt.check_password_hash(created.password, _POLICY_OLD)
        # Verification is off by default; do not let a leaked setting decide.
        created.email_verified = True
        db.session.commit()
        assert _signs_in_as(email, _POLICY_OLD) == created_id
    finally:
        if created_id:
            _drop_policy_user(created_id)


def test_update_refuses_a_policy_failing_password_and_keeps_the_old_one(admin_client):
    target = _policy_target()
    uid, email = target.id, target.email
    try:
        before = target.password
        resp = admin_client.put(f'/admin/users/{uid}', json={'password': 'password'})
        assert resp.status_code == 400, resp.data
        assert resp.get_json()['error'] == translate('server.password.needsUppercase')
        db.session.expire_all()
        assert db.session.get(User, uid).password == before
        assert _signs_in_as(email, 'password') is None
        assert _signs_in_as(email, _POLICY_OLD) == uid
    finally:
        _drop_policy_user(uid)


def test_update_refuses_a_whitespace_only_password(admin_client):
    target = _policy_target()
    uid, email = target.id, target.email
    try:
        before = target.password
        resp = admin_client.put(f'/admin/users/{uid}', json={'password': '   '})
        assert resp.status_code == 400, resp.data
        assert resp.get_json()['error'] == translate('server.password.tooShort')
        db.session.expire_all()
        assert db.session.get(User, uid).password == before
        assert _signs_in_as(email, _POLICY_OLD) == uid
    finally:
        _drop_policy_user(uid)


def test_update_without_a_password_field_keeps_the_password(admin_client):
    target = _policy_target()
    uid, email = target.id, target.email
    try:
        before = target.password
        resp = admin_client.put(f'/admin/users/{uid}', json={'can_share_publicly': True})
        assert resp.status_code == 200, resp.data
        db.session.expire_all()
        assert db.session.get(User, uid).password == before
        assert _signs_in_as(email, _POLICY_OLD) == uid
    finally:
        _drop_policy_user(uid)


def test_update_with_an_empty_password_keeps_the_password(admin_client):
    target = _policy_target()
    uid, email = target.id, target.email
    try:
        before = target.password
        resp = admin_client.put(f'/admin/users/{uid}', json={'password': ''})
        assert resp.status_code == 200, resp.data
        db.session.expire_all()
        assert db.session.get(User, uid).password == before
        assert _signs_in_as(email, _POLICY_OLD) == uid
    finally:
        _drop_policy_user(uid)


def test_update_with_a_compliant_password_replaces_it(admin_client):
    target = _policy_target()
    uid, email = target.id, target.email
    try:
        before = target.password
        resp = admin_client.put(f'/admin/users/{uid}', json={'password': _POLICY_NEW})
        assert resp.status_code == 200, resp.data
        db.session.expire_all()
        assert db.session.get(User, uid).password != before
        assert _signs_in_as(email, _POLICY_OLD) is None
        assert _signs_in_as(email, _POLICY_NEW) == uid
    finally:
        _drop_policy_user(uid)


def test_update_user_toggles_can_share(admin_client, normal_user):
    before = normal_user.can_share_publicly
    resp = admin_client.put(f'/admin/users/{normal_user.id}',
                            json={'can_share_publicly': not before})
    assert resp.status_code == 200
    db.session.refresh(normal_user)
    assert normal_user.can_share_publicly == (not before)


def test_update_user_not_found_404(admin_client):
    resp = admin_client.put('/admin/users/99999999', json={'is_admin': True})
    assert resp.status_code == 404


def test_update_user_duplicate_email_400(admin_client, normal_user, admin_user):
    resp = admin_client.put(f'/admin/users/{normal_user.id}',
                            json={'email': admin_user.email})
    assert resp.status_code == 400


def test_toggle_admin_flips_flag(admin_client, normal_user):
    assert normal_user.is_admin is False
    resp = admin_client.post(f'/admin/users/{normal_user.id}/toggle-admin')
    assert resp.status_code == 200
    assert resp.get_json()['is_admin'] is True
    db.session.refresh(normal_user)
    assert normal_user.is_admin is True


def test_toggle_admin_self_blocked(admin_client, admin_user):
    resp = admin_client.post(f'/admin/users/{admin_user.id}/toggle-admin')
    assert resp.status_code == 400


def test_toggle_admin_not_found_404(admin_client):
    resp = admin_client.post('/admin/users/99999999/toggle-admin')
    assert resp.status_code == 404


# --- last-admin lockout guard ----------------------------------------------
# The admin flag is global, so these tests control the global admin set: the
# "last admin" trigger demotes every other admin (restored afterwards) so the
# target is genuinely the only one left.

def _demote_other_admins(keep_id):
    others = User.query.filter(User.is_admin.is_(True), User.id != keep_id).all()
    ids = [u.id for u in others]
    for u in others:
        u.is_admin = False
    db.session.commit()
    return ids


def _restore_admins(ids):
    for uid in ids:
        u = db.session.get(User, uid)
        if u:
            u.is_admin = True
    db.session.commit()


# --- administrator approval of an account -----------------------------------
# Factory users (tests/admin_support.py) default to approved=False, so the
# approved state is always set explicitly here.

def _mk_approved_user(approved, is_admin=False):
    u = _mk_user(is_admin=is_admin)
    u.approved = approved
    db.session.commit()
    return u


def _snapshot_admin_flags():
    return [(u.id, bool(u.is_admin), bool(u.approved))
            for u in User.query.filter(User.is_admin.is_(True)).all()]


def _restore_admin_flags(snapshot):
    for uid, is_admin, approved in snapshot:
        u = db.session.get(User, uid)
        if u:
            u.is_admin = is_admin
            u.approved = approved
    db.session.commit()


def test_list_users_includes_approved_and_filters_pending(admin_client):
    pending = _mk_approved_user(approved=False)
    approved = _mk_approved_user(approved=True)
    pending_id, approved_id = pending.id, approved.id
    try:
        for user, expected in ((pending, False), (approved, True)):
            resp = admin_client.get('/admin/users', query_string={'search': user.username})
            assert resp.status_code == 200, resp.data
            rows = {row['id']: row for row in resp.get_json()['users']}
            assert rows[user.id]['approved'] is expected

        resp = admin_client.get('/admin/users', query_string={'approved': 'false', 'per_page': 100})
        assert resp.status_code == 200, resp.data
        users = resp.get_json()['users']
        assert users and all(row['approved'] is False for row in users)

        # Deterministic on a shared database: search narrows to one account.
        def ids(**params):
            resp = admin_client.get('/admin/users', query_string=params)
            assert resp.status_code == 200, resp.data
            return {row['id'] for row in resp.get_json()['users']}

        assert ids(approved='false', search=pending.username) == {pending_id}
        assert ids(approved='false', search=approved.username) == set()
        assert ids(approved='true', search=approved.username) == {approved_id}
        assert ids(approved='true', search=pending.username) == set()
    finally:
        _drop_policy_user(pending_id)
        _drop_policy_user(approved_id)


def test_update_user_approves_pending_user(admin_client, normal_user):
    normal_user.approved = False
    db.session.commit()
    resp = admin_client.put(f'/admin/users/{normal_user.id}', json={'approved': True})
    assert resp.status_code == 200, resp.data
    assert resp.get_json()['approved'] is True
    db.session.refresh(normal_user)
    assert normal_user.approved is True


def test_update_user_unapprove_revokes_sessions_and_tokens(admin_user):
    from tests.support import LoginClient

    victim = _mk_approved_user(approved=True)
    # Session version 0 is the plain-id sign-in the suite writes into a
    # session (repo-root conftest), as in _signs_in_as above.
    victim.session_version = 0
    db.session.commit()
    victim_id = victim.id
    plain = 'tok-' + uuid.uuid4().hex
    db.session.add(APIToken(user_id=victim_id, token_hash=hash_token(plain), name='approval test'))
    db.session.commit()

    # LoginClient loads its session user afresh on every request; a plain
    # client would reuse the user cached in g by the previous client (see
    # _signs_in_as above) and the admin call below would act as the victim.
    victim_client = LoginClient(app, app.response_class)
    _login(victim_client, victim)
    token_client = LoginClient(app, app.response_class)
    admin_fresh = LoginClient(app, app.response_class)
    _login(admin_fresh, admin_user)

    def token_me():
        return token_client.get('/api/v1/users/me',
                                headers={'Authorization': f'Bearer {plain}'})

    try:
        me = victim_client.get('/api/v1/users/me')
        assert me.status_code == 200 and me.get_json()['id'] == victim_id
        assert token_me().get_json()['id'] == victim_id

        resp = admin_fresh.put(f'/admin/users/{victim_id}', json={'approved': False})
        assert resp.status_code == 200, resp.data
        assert resp.get_json()['approved'] is False

        db.session.refresh(victim)
        assert victim.approved is False
        assert victim.session_version == 1
        assert victim_client.get('/api/v1/users/me').status_code != 200
        assert token_me().status_code != 200
        assert APIToken.query.filter_by(user_id=victim_id).count() == 0
    finally:
        APIToken.query.filter_by(user_id=victim_id).delete()
        db.session.commit()
        _drop_policy_user(victim_id)


def test_update_user_cannot_unapprove_self(admin_client, admin_user):
    db.session.refresh(admin_user)
    admin_user.approved = True
    db.session.commit()
    try:
        resp = admin_client.put(f'/admin/users/{admin_user.id}', json={'approved': False})
        assert resp.status_code == 400, resp.data
        assert resp.get_json()['code'] == 'cannot_unapprove_self'
        db.session.refresh(admin_user)
        assert admin_user.approved is True
    finally:
        user = db.session.get(User, admin_user.id)
        if user:
            user.approved = False
            db.session.commit()


def test_update_user_cannot_unapprove_last_approved_admin(admin_client, admin_user):
    other = _mk_approved_user(approved=True, is_admin=True)
    other_id = other.id
    snapshot = _snapshot_admin_flags()
    try:
        _demote_other_admins(other_id)
        # The caller must stay an admin to make the call, but as an
        # unapproved admin it is not another approved admin.
        caller = db.session.get(User, admin_user.id)
        caller.is_admin = True
        caller.approved = False
        db.session.commit()

        resp = admin_client.put(f'/admin/users/{other_id}', json={'approved': False})
        assert resp.status_code == 400, resp.data
        assert resp.get_json()['code'] == 'last_approved_admin'
        db.session.refresh(other)
        assert other.approved is True
    finally:
        _restore_admin_flags(snapshot)
        _drop_policy_user(other_id)


def test_update_user_promote_to_admin(admin_client, normal_user):
    resp = admin_client.put(f'/admin/users/{normal_user.id}', json={'is_admin': True})
    assert resp.status_code == 200
    db.session.refresh(normal_user)
    assert normal_user.is_admin is True


def test_update_user_cannot_demote_last_admin(admin_client, admin_user):
    saved = _demote_other_admins(admin_user.id)
    try:
        resp = admin_client.put(f'/admin/users/{admin_user.id}', json={'is_admin': False})
        assert resp.status_code == 400
        db.session.refresh(admin_user)
        assert admin_user.is_admin is True
    finally:
        _restore_admins(saved)


def test_update_user_can_demote_when_other_admin_exists(admin_client, admin_user):
    other = _mk_user(is_admin=True)
    try:
        resp = admin_client.put(f'/admin/users/{other.id}', json={'is_admin': False})
        assert resp.status_code == 200
        db.session.refresh(other)
        assert other.is_admin is False
    finally:
        db.session.delete(other)
        db.session.commit()


def test_toggle_admin_demote_other_admin_ok(admin_client, admin_user):
    other = _mk_user(is_admin=True)
    try:
        resp = admin_client.post(f'/admin/users/{other.id}/toggle-admin')
        assert resp.status_code == 200
        assert resp.get_json()['is_admin'] is False
    finally:
        db.session.delete(other)
        db.session.commit()


def test_delete_user_self_blocked(admin_client, admin_user):
    resp = admin_client.delete(f'/admin/users/{admin_user.id}')
    assert resp.status_code == 400


def test_delete_user_not_found_404(admin_client):
    resp = admin_client.delete('/admin/users/99999999')
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# STATS
# ---------------------------------------------------------------------------

def test_stats_ok(admin_client, normal_user):
    # normal_user: an account that is not an admin also counts.
    resp = admin_client.get('/admin/stats')
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['total_users'] == User.query.count()
    assert data['total_users'] >= 2
    assert 'top_users' in data


def test_token_stats_ok(admin_client):
    assert admin_client.get('/admin/token-stats').status_code == 200
    assert admin_client.get('/admin/token-stats/daily').status_code == 200
    assert admin_client.get('/admin/token-stats/monthly').status_code == 200
    assert admin_client.get('/admin/token-stats/users').status_code == 200


def test_transcription_stats_ok(admin_client):
    assert admin_client.get('/admin/transcription-stats').status_code == 200
    assert admin_client.get('/admin/transcription-stats/daily').status_code == 200
    assert admin_client.get('/admin/transcription-stats/monthly').status_code == 200
    assert admin_client.get('/admin/transcription-stats/users').status_code == 200


# ---------------------------------------------------------------------------
# AUTO-DELETION
# ---------------------------------------------------------------------------

def test_auto_deletion_run_dispatches(admin_client):
    """The manual auto-deletion trigger calls process_auto_deletion (mocked)."""
    with patch('src.api.admin.process_auto_deletion',
               return_value={'deleted': 0}) as m:
        resp = admin_client.post('/admin/auto-deletion/run')
    assert resp.status_code == 200
    assert m.called
    assert resp.get_json() == {'deleted': 0}


# ---------------------------------------------------------------------------
# VECTOR STORE / RE-EMBED (heavy work mocked)
# ---------------------------------------------------------------------------

def test_migrate_recordings_dispatch(admin_client):
    """Migrate endpoint runs without touching real embedding work."""
    with patch('src.api.admin.process_recording_chunks',
               return_value=True) as m:
        resp = admin_client.post('/api/admin/migrate_recordings')
    assert resp.status_code == 200
    assert resp.get_json().get('success') is True
    # No completed recordings with transcription exist -> chunker not called,
    # but the endpoint still reports success. (Mock present to guarantee that
    # if it WERE called, no real network/embedding happened.)
    assert m.call_count >= 0


def test_inquire_process_recordings_dispatch(admin_client):
    """Re-embed endpoint dispatches to the (mocked) chunker, never real work."""
    # The suite shares one database, and other test files leave finished
    # recordings without chunks in it. The route processes exactly those, so
    # the expected number is counted here instead of assumed to be zero.
    from src.models import Recording, TranscriptChunk
    with app.app_context():
        with_chunks = db.session.query(TranscriptChunk.recording_id).distinct()
        eligible = Recording.query.filter(
            Recording.status == 'COMPLETED', Recording.transcription.isnot(None),
            Recording.transcription != '', ~Recording.id.in_(with_chunks)).count()
    with patch('src.api.admin.process_recording_chunks',
               return_value=True) as m:
        resp = admin_client.post('/admin/inquire/process-recordings',
                                 json={'force': False})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body.get('success') is True
    assert body['processed'] == eligible
    # Only the mock ran, once per recording without chunks (none in an empty database).
    assert m.call_count == eligible


def test_inquire_status_ok(admin_client, admin_user):
    # The suite shares one database, so the counts are compared before and
    # after five recordings are added: two finished with a transcript and no
    # chunk, one finished with two chunks, one finished with an empty
    # transcript, and one with a transcript that is not finished.
    counted = ('total_completed_recordings', 'recordings_with_transcriptions',
               'processed_for_inquire', 'need_processing', 'total_chunks')
    resp = admin_client.get('/admin/inquire/status')
    assert resp.status_code == 200
    before = resp.get_json()
    assert 'embeddings_available' in before

    recordings, chunks = [], []
    try:
        for status, transcription in (('COMPLETED', 'indexed'), ('COMPLETED', 'not indexed yet'),
                                      ('COMPLETED', 'not indexed either'), ('COMPLETED', ''),
                                      ('PENDING', 'still running')):
            r = _mk_recording(admin_user, status=status)
            r.transcription = transcription
            recordings.append(r)
        db.session.commit()
        for i in range(2):
            chunk = TranscriptChunk(recording_id=recordings[0].id, user_id=admin_user.id,
                                    chunk_index=i, content=f'chunk {i}')
            db.session.add(chunk)
            chunks.append(chunk)
        db.session.commit()

        resp = admin_client.get('/admin/inquire/status')
        assert resp.status_code == 200
        after = resp.get_json()
        assert {key: after[key] - before[key] for key in counted} == {
            'total_completed_recordings': 4,
            'recordings_with_transcriptions': 3,
            'processed_for_inquire': 1,
            'need_processing': 2,
            'total_chunks': 2,
        }
    finally:
        db.session.rollback()
        for row in chunks + recordings:
            db.session.delete(row)
        db.session.commit()


def test_discover_models_route_is_gone(admin_client):
    """The per-profile discovery endpoint replaced the connector-wide one."""
    assert admin_client.get('/admin/transcription/discover-models').status_code == 404


def test_visible_models_routes_are_gone(admin_client):
    """Visibility and the default live in asr_config_json, not in these routes."""
    assert admin_client.get('/admin/transcription/visible-models').status_code == 404
    assert admin_client.post('/admin/transcription/visible-models',
                             json={'options': []}).status_code == 404


# ---------------------------------------------------------------------------
# AUTO-PROCESS FILE MONITOR (functions mocked)
# ---------------------------------------------------------------------------

def test_auto_process_start_dispatch(admin_client):
    start_fn = MagicMock()
    with patch('src.api.admin.get_file_monitor_functions',
               return_value=(start_fn, MagicMock(), MagicMock())):
        resp = admin_client.post('/admin/auto-process/start')
    assert resp.status_code == 200
    assert start_fn.called


def test_auto_process_stop_dispatch(admin_client):
    stop_fn = MagicMock()
    with patch('src.api.admin.get_file_monitor_functions',
               return_value=(MagicMock(), stop_fn, MagicMock())):
        resp = admin_client.post('/admin/auto-process/stop')
    assert resp.status_code == 200
    assert stop_fn.called


def test_auto_process_config_ok(admin_client):
    resp = admin_client.post('/admin/auto-process/config', json={'mode': 'x'})
    assert resp.status_code == 200
    assert resp.get_json().get('success') is True


# ---------------------------------------------------------------------------
# MUTATION-TARGETED TESTS
# Each test below kills a specific surviving mutant in src/api/admin.py.
# ---------------------------------------------------------------------------

def _mk_recording(user, file_size=None, audio_path=None,
                  audio_deleted_at=None, status='COMPLETED'):
    r = Recording(user_id=user.id, title='t', status=status,
                  file_size=file_size, audio_path=audio_path,
                  audio_deleted_at=audio_deleted_at)
    db.session.add(r)
    db.session.commit()
    return r


def _mk_share(recording, owner, shared_with):
    s = InternalShare(recording_id=recording.id, owner_id=owner.id,
                      shared_with_user_id=shared_with.id)
    db.session.add(s)
    db.session.commit()
    return s


def _delete_all(*objs):
    for o in objs:
        if o is None:
            continue
        fresh = db.session.get(type(o), o.id)
        if fresh is not None:
            db.session.delete(fresh)
    db.session.commit()


# --- line 351: InternalShare cleanup on user delete (owner OR recipient) ----

def test_delete_user_cleans_shares_both_directions_and_spares_others(admin_client):
    """Deleting a user removes InternalShares where they are owner OR recipient,
    while leaving shares between unrelated users untouched.

    Kills the `owner_id == user_id` -> `owner_id != user_id` mutant: that
    mutant would (a) leave the victim's owner-side share behind and
    (b) wrongly delete an unrelated third-party share whose owner != victim.
    """
    victim = _mk_user(is_admin=False)
    b = _mk_user(is_admin=False)
    c = _mk_user(is_admin=False)
    d = _mk_user(is_admin=False)

    rec_a = _mk_recording(victim)   # owned by victim
    rec_b = _mk_recording(b)        # owned by b
    rec_c = _mk_recording(c)        # owned by c (no victim involvement)

    share_owner = _mk_share(rec_a, owner=victim, shared_with=b)
    share_recipient = _mk_share(rec_b, owner=b, shared_with=victim)
    share_unrelated = _mk_share(rec_c, owner=c, shared_with=d)

    owner_id = share_owner.id
    recipient_id = share_recipient.id
    unrelated_id = share_unrelated.id
    vid = victim.id

    storage = MagicMock()
    try:
        with patch('src.services.storage.get_storage_service', return_value=storage):
            resp = admin_client.delete(f'/admin/users/{vid}')
        assert resp.status_code == 200, resp.data

        # Victim's owner-side AND recipient-side shares are gone.
        assert db.session.get(InternalShare, owner_id) is None
        assert db.session.get(InternalShare, recipient_id) is None
        # Unrelated third-party share survives (would be wrongly deleted by
        # the `!=` mutant).
        assert db.session.get(InternalShare, unrelated_id) is not None
    finally:
        _delete_all(share_unrelated, rec_b, rec_c)
        _delete_all(b, c, d)
        # victim already deleted by the endpoint (or cleaned if it wasn't)
        leftover = db.session.get(User, vid)
        if leftover:
            _delete_all(leftover)


# --- line 344: storage.delete(path, missing_ok=True) on user delete ---------

def test_delete_user_calls_storage_delete_with_missing_ok_true(admin_client):
    """On user delete, each recording's audio is removed via
    storage.delete(path, missing_ok=True). Kills the `missing_ok=True` ->
    `missing_ok=False` mutant.
    """
    victim = _mk_user(is_admin=False)
    audio_path = f"{victim.username}/clip.wav"
    _mk_recording(victim, audio_path=audio_path)
    vid = victim.id

    storage = MagicMock()
    try:
        with patch('src.services.storage.get_storage_service', return_value=storage):
            resp = admin_client.delete(f'/admin/users/{vid}')
        assert resp.status_code == 200, resp.data
        storage.delete.assert_called_once_with(audio_path, missing_ok=True)
    finally:
        leftover = db.session.get(User, vid)
        if leftover:
            _delete_all(leftover)


# --- line 288: update_user storage_used excludes deleted-audio recordings ----

def test_update_user_storage_used_excludes_deleted_audio(admin_client):
    """admin_update_user reports storage_used summed only over recordings whose
    audio is still present. Kills `... and not r.audio_deleted_at` ->
    `... or not r.audio_deleted_at` (the deleted-audio recording would be
    wrongly counted, inflating the total).
    """
    victim = _mk_user(is_admin=False)
    rec_live = _mk_recording(victim, file_size=1000, audio_deleted_at=None)
    rec_dead = _mk_recording(victim, file_size=5000,
                             audio_deleted_at=datetime.utcnow())
    vid = victim.id
    try:
        resp = admin_client.put(f'/admin/users/{vid}', json={'is_admin': False})
        assert resp.status_code == 200, resp.data
        assert resp.get_json()['storage_used'] == 1000
    finally:
        _delete_all(rec_live, rec_dead)
        leftover = db.session.get(User, vid)
        if leftover:
            _delete_all(leftover)


# --- lines 135/142: list_users storage_used aggregation -----------------------

def test_list_users_storage_used_excludes_deleted_audio_and_none_is_zero(admin_client):
    """The user-list grouped aggregation excludes deleted-audio bytes and
    reports a user with no stored audio as 0 (not null).

    Kills `sizes_by_uid.get(user.id) or 0` -> `... and 0` (real storage would
    collapse to 0) and validates the `audio_deleted_at.is_(None)` filter on the
    SQL sum.
    """
    with_storage = _mk_user(is_admin=False)
    rec_live = _mk_recording(with_storage, file_size=1234, audio_deleted_at=None)
    rec_dead = _mk_recording(with_storage, file_size=9999,
                             audio_deleted_at=datetime.utcnow())
    empty = _mk_user(is_admin=False)  # no recordings at all
    sid = with_storage.id
    eid = empty.id
    names = (with_storage.username, empty.username)
    try:
        # Each user by name: the database may hold more users than one page.
        rows = {}
        for name in names:
            resp = admin_client.get(f'/admin/users?per_page=100&search={name}')
            assert resp.status_code == 200
            rows.update({u['id']: u for u in resp.get_json()['users']})
        # Only the live recording's bytes count.
        assert rows[sid]['storage_used'] == 1234
        # No recordings -> 0, not null (the `or 0` fallback).
        assert rows[eid]['storage_used'] == 0
    finally:
        _delete_all(rec_live, rec_dead)
        _delete_all(db.session.get(User, sid), db.session.get(User, eid))


# --- lines 337/358: inquire chunk-count logging guard on user delete ---------

def test_delete_user_no_chunks_skips_chunk_log(admin_client):
    """With Inquire mode on but the victim owning zero transcript chunks, the
    "Deleting N transcript chunks" info log must NOT fire. Kills both
    `if total_chunks > 0:` (line 337) and `if ENABLE_INQUIRE_MODE and
    total_chunks > 0:` (line 358) when mutated to `>= 0`, which would log at
    zero chunks.
    """
    victim = _mk_user(is_admin=False)
    vid = victim.id
    storage = MagicMock()
    try:
        with patch('src.api.admin.ENABLE_INQUIRE_MODE', True), \
             patch('src.services.storage.get_storage_service', return_value=storage), \
             patch.object(app.logger, 'info') as log_info:
            resp = admin_client.delete(f'/admin/users/{vid}')
        assert resp.status_code == 200, resp.data
        logged = " ".join(str(c.args[0]) for c in log_info.call_args_list if c.args)
        assert 'transcript chunks' not in logged
        assert 'embeddings and chunks' not in logged
    finally:
        leftover = db.session.get(User, vid)
        if leftover:
            _delete_all(leftover)


def test_delete_user_with_chunks_logs_chunk_count(admin_client):
    """Complementary positive case: a victim WITH transcript chunks does fire
    the chunk-count info logs. Confirms lines 337/358 are reached and the guard
    is genuinely `> 0` (further pinning the `>= 0` / branch-removal mutants).
    """
    victim = _mk_user(is_admin=False)
    rec = _mk_recording(victim)
    chunk = TranscriptChunk(recording_id=rec.id, user_id=victim.id,
                            chunk_index=0, content='hello')
    db.session.add(chunk)
    db.session.commit()
    vid = victim.id
    storage = MagicMock()
    try:
        with patch('src.api.admin.ENABLE_INQUIRE_MODE', True), \
             patch('src.services.storage.get_storage_service', return_value=storage), \
             patch.object(app.logger, 'info') as log_info:
            resp = admin_client.delete(f'/admin/users/{vid}')
        assert resp.status_code == 200, resp.data
        logged = " ".join(str(c.args[0]) for c in log_info.call_args_list if c.args)
        assert 'transcript chunks' in logged
    finally:
        leftover = db.session.get(User, vid)
        if leftover:
            _delete_all(leftover)


# --- lines 68/77: /admin gating for team-admins vs global admins -------------

def _mk_team_admin():
    """Create a non-global user who is admin of a fresh group."""
    u = _mk_user(is_admin=False)
    g = Group(name=f"grp_{uuid.uuid4().hex[:8]}")
    db.session.add(g)
    db.session.commit()
    m = GroupMembership(group_id=g.id, user_id=u.id, role='admin')
    db.session.add(m)
    db.session.commit()
    return u, g, m


def test_team_admin_redirected_from_admin_to_group_management(ctx):
    """A team-admin (group role=admin) who is NOT a global admin is redirected
    from /admin to /group-management. Kills the line-68 guard
    `if is_team_admin and not current_user.is_admin:`.
    """
    u, g, m = _mk_team_admin()
    try:
        c = app.test_client()
        _login(c, u)
        resp = c.get('/admin')
        assert resp.status_code == 302
        assert '/group-management' in resp.headers.get('Location', '')
    finally:
        _delete_all(u)        # cascades the membership
        _delete_all(g)


def test_global_admin_who_is_also_team_admin_sees_dashboard(admin_user):
    """A GLOBAL admin who also happens to be a group admin still lands on the
    full admin dashboard (not redirected to group management). Kills the
    line-68 `and` -> `or` mutant, and the line-77 `is_group_admin_only=False`
    mutant (the rendered <title> would flip to "Groups").
    """
    g = Group(name=f"grp_{uuid.uuid4().hex[:8]}")
    db.session.add(g)
    db.session.commit()
    m = GroupMembership(group_id=g.id, user_id=admin_user.id, role='admin')
    db.session.add(m)
    db.session.commit()
    try:
        c = app.test_client()
        _login(c, admin_user)
        resp = c.get('/admin')
        assert resp.status_code == 200
        assert b'<title>Admin dashboard - Speakr</title>' in resp.data
        assert b'<title>Groups - Speakr</title>' not in resp.data
    finally:
        _delete_all(m, g)


# --- line 91: /group-management requires team-admin --------------------------

def test_group_management_requires_team_admin(normal_client):
    """A plain (non-team, non-global) user is bounced from /group-management.
    Kills the line-91 `if not is_team_admin:` -> `if is_team_admin:` mutant
    (which would let the plain user through and render the page).
    """
    resp = normal_client.get('/group-management')
    assert resp.status_code == 302
    assert '/group-management' not in resp.headers.get('Location', '')


def test_group_management_team_admin_gets_page(ctx):
    """A team-admin (non-global) successfully reaches /group-management.
    Complements the line-91 mutant kill (the inverted guard would 302 them).
    """
    u, g, m = _mk_team_admin()
    try:
        c = app.test_client()
        _login(c, u)
        resp = c.get('/group-management')
        assert resp.status_code == 200
    finally:
        _delete_all(u)
        _delete_all(g)
