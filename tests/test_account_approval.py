"""An account that is pending administrator approval cannot be used (#912).

The refusal at sign-in is tested with each way of signing in. Here: the access
from before the approval was turned on, who may turn the approval off, what a
refused SSO sign-in changes, and what the pending accounts are counted as.
"""
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, bcrypt, db
from src.auth import sso_groups
from src.models import APIToken, Group, GroupMembership, SSOBrowserSession, SystemSetting, User
from src.utils import system_settings
from src.utils.token_auth import hash_token
from tests.audit_log_support import max_id, rows_after

KEY = 'registration_requires_approval'
PASSWORD = 'Passw0rd!approval'


@pytest.fixture(autouse=True)
def setting(monkeypatch):
    """Approval off at the start; the saved row and the CSRF switch are put back."""
    monkeypatch.delenv('REGISTRATION_REQUIRES_APPROVAL', raising=False)
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    with app.app_context():
        row = SystemSetting.query.filter_by(key=KEY).first()
        saved = row.value if row else None
        system_settings.save(KEY, None)
    yield
    with app.app_context():
        db.session.rollback()
        system_settings.save(KEY, saved)


@pytest.fixture
def made():
    ids = []
    yield ids
    with app.app_context():
        db.session.rollback()
        for uid in ids:
            SSOBrowserSession.query.filter_by(user_id=uid).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def _require(on):
    with app.app_context():
        system_settings.save(KEY, 'true' if on else 'false')


def _user(made, approved, **values):
    name = f'appr_{uuid.uuid4().hex[:10]}'
    with app.app_context():
        user = User(username=name, email=f'{name}@example.com', email_verified=True, approved=approved,
                    password=bcrypt.generate_password_hash(PASSWORD).decode(), **values)
        db.session.add(user)
        db.session.commit()
        made.append(user.id)
        return user.id, user.email


def _session(email):
    client = app.test_client()
    response = client.post('/login', data={'email': email, 'password': PASSWORD})
    assert response.status_code == 302 and '/login' not in response.headers['Location']
    return client


def _token(uid):
    plain = f'approval-{uuid.uuid4().hex}'
    with app.app_context():
        db.session.add(APIToken(user_id=uid, name='test', token_hash=hash_token(plain)))
        db.session.commit()
    return {'Authorization': f'Bearer {plain}'}


def _get(uid):
    with app.app_context():
        return db.session.get(User, uid)


def _save(client, value, **kwargs):
    return client.post('/admin/settings', json={'key': KEY, 'value': value}, **kwargs)


def _required():
    with app.app_context():
        return system_settings.get(KEY)


# --- access from before ------------------------------------------------------

@pytest.mark.parametrize('approved', [False, True], ids=['pending', 'approved'])
def test_sessions_and_tokens_from_before_follow_the_setting(made, approved):
    uid, email = _user(made, approved)
    client, token = _session(email), _token(uid)

    def answers():
        return [client.get('/api/recordings').status_code,
                app.test_client().get('/api/v1/recordings', headers=token).status_code]

    assert answers() == [200, 200]
    _require(True)
    assert answers() == ([200, 200] if approved else [401, 401])
    _require(False)
    assert answers() == [200, 200]


def test_a_pending_session_and_token_work_once_the_account_is_approved(made):
    uid, email = _user(made, False)
    client, token = _session(email), _token(uid)
    _require(True)
    assert client.get('/api/recordings').status_code == 401
    _, admin_email = _user(made, True, is_admin=True)
    assert _session(admin_email).put(f'/admin/users/{uid}', json={'approved': True}).status_code == 200
    assert client.get('/api/recordings').status_code == 200
    assert app.test_client().get('/api/v1/recordings', headers=token).status_code == 200


def test_the_token_of_a_pending_account_is_not_marked_as_used(made):
    uid, _ = _user(made, False)
    token = _token(uid)
    _require(True)
    assert app.test_client().get('/api/v1/recordings', headers=token).status_code == 401
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).one().last_used_at is None


# --- who may change the setting ----------------------------------------------

@pytest.mark.parametrize('value', ['false', False, '', None])
def test_an_api_token_does_not_turn_the_approval_off(made, value):
    uid, email = _user(made, True, is_admin=True)
    _require(True)
    response = _save(app.test_client(), value, headers=_token(uid))
    assert response.status_code == 403
    assert response.get_json()['code'] == 'browser_session_required'
    assert _required() is True
    assert _save(_session(email), value).status_code == 200
    assert _required() is False


def test_an_api_token_can_clear_the_value_while_env_keeps_the_approval_on(made, monkeypatch):
    uid, _ = _user(made, True, is_admin=True)
    monkeypatch.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    _require(True)
    assert _save(app.test_client(), '', headers=_token(uid)).status_code == 200
    assert _required() is True


def test_an_api_token_can_turn_the_approval_on(made):
    uid, _ = _user(made, True, is_admin=True)
    assert _save(app.test_client(), True, headers=_token(uid)).status_code == 200
    assert _required() is True


def test_the_administrator_who_turns_the_approval_on_is_approved(made):
    uid, email = _user(made, False, is_admin=True)
    refused = _save(app.test_client(), True, headers=_token(uid))
    assert refused.status_code == 403 and _required() is False
    assert not _get(uid).approved
    client = _session(email)
    with app.app_context():
        start = max_id()
    assert _save(client, True).status_code == 200
    assert _get(uid).approved is True
    assert client.get('/admin/settings').status_code == 200
    with app.app_context():
        rows = rows_after(start, event='admin.user.approval_changed')
        assert [(r.target_user_id, r.details) for r in rows] == [(uid, {'old': False, 'new': True})]


# --- a refused SSO sign-in ---------------------------------------------------

@contextmanager
def _provider(claims):
    oauth = MagicMock()
    oauth.sso.authorize_access_token.return_value = {'access_token': 't'}
    with patch('src.api.auth.is_sso_enabled', return_value=True), \
            patch('src.api.auth.get_sso_client', return_value=oauth), \
            patch('src.api.auth.resolve_userinfo', return_value=claims):
        yield


def _state(uid):
    user = _get(uid)
    return (user.password, user.name, user.sso_provider, user.sso_subject, user.sso_object_id,
            user.session_version, user.approved)


@pytest.mark.parametrize('linked', [True, False], ids=['by subject', 'by email address'])
def test_a_refused_sso_sign_in_changes_nothing(made, monkeypatch, linked):
    for name in ('SSO_ALLOWED_GROUPS', 'SSO_ADMIN_GROUPS', 'SSO_ALLOWED_DOMAINS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('SSO_AUTO_REGISTER', 'true')
    monkeypatch.setenv('SSO_DEFAULT_NAME_CLAIM', 'name')
    subject, tenant, oid = f'sub-{uuid.uuid4().hex}', str(uuid.uuid4()), str(uuid.uuid4())
    uid, email = _user(made, False, name='Before', **(
        {'sso_provider': 'Test', 'sso_subject': subject} if linked else {}))
    # The object ID is held by another account and stays there
    holder, _ = _user(made, True, sso_object_id=f'{tenant}:{oid}')
    _token(uid)
    before, held = _state(uid), _state(holder)
    claims = {'sub': subject, 'email': email, 'email_verified': True, 'name': 'After', 'tid': tenant, 'oid': oid}
    _require(True)
    with app.app_context():
        start = max_id()
    client = app.test_client()
    # Refusals are recorded once per minute for an address and account
    address = {'REMOTE_ADDR': f'2001:db8::{uuid.uuid4().hex[:4]}'}
    with _provider(claims):
        response = client.get('/auth/sso/callback', environ_base=address)
    assert response.status_code == 302 and '/login' in response.headers['Location']
    with client.session_transaction() as session:
        assert '_user_id' not in session
        assert [text for _, text in session['_flashes']] == ['Your account is awaiting administrator approval.']
    assert (_state(uid), _state(holder)) == (before, held)
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 1
        assert rows_after(start, event='auth.sso.linked') == []
        rows = rows_after(start, event='auth.login.failed')
        assert [(r.target_user_id, r.details) for r in rows] == [
            (uid, {'reason': 'pending_approval', 'method': 'sso'})]
    # With the approval off the same sign-in is accepted and links the account
    _require(False)
    with _provider(claims):
        assert '/login' not in client.get('/auth/sso/callback').headers['Location']
    user = _get(uid)
    assert (user.name, user.sso_subject, user.sso_object_id) == ('After', subject, f'{tenant}:{oid}')


def test_a_first_sso_sign_in_still_creates_the_pending_account(made, monkeypatch):
    for name in ('SSO_ALLOWED_GROUPS', 'SSO_ADMIN_GROUPS', 'SSO_ALLOWED_DOMAINS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('SSO_AUTO_REGISTER', 'true')
    subject = f'sub-{uuid.uuid4().hex}'
    _require(True)
    with _provider({'sub': subject, 'email': f'{subject}@example.com', 'email_verified': True}):
        for _ in range(2):
            assert '/login' in app.test_client().get('/auth/sso/callback').headers['Location']
    with app.app_context():
        user = User.query.filter_by(sso_subject=subject).one()
        made.append(user.id)
        assert user.approved is False


# --- the user list and the last administrator --------------------------------

def test_a_group_admin_cannot_filter_by_approval(made):
    group_admin, email = _user(made, True)
    pending, _ = _user(made, False)
    with app.app_context():
        group = Group(name=f'appr_{uuid.uuid4().hex[:8]}')
        db.session.add(group)
        db.session.flush()
        group_id = group.id
        db.session.add(GroupMembership(group_id=group_id, user_id=group_admin, role='admin'))
        db.session.add(GroupMembership(group_id=group_id, user_id=pending, role='member'))
        db.session.commit()
    try:
        client = _session(email)
        for value in ('true', 'false', ''):
            answer = client.get('/admin/users', query_string={'approved': value}).get_json()
            assert {row['id'] for row in answer['users']} == {group_admin, pending}
            assert answer['pagination']['total'] == 2
            assert all('approved' not in row for row in answer['users'])
    finally:
        with app.app_context():
            GroupMembership.query.filter_by(group_id=group_id).delete()
            Group.query.filter_by(id=group_id).delete()
            db.session.commit()


@contextmanager
def _only_admins(*ids):
    with app.app_context():
        others = [u.id for u in User.query.filter(User.is_admin.is_(True), User.id.notin_(ids)).all()]
        User.query.filter(User.id.in_(others)).update({'is_admin': False}, synchronize_session=False)
        db.session.commit()
    try:
        yield
    finally:
        with app.app_context():
            db.session.rollback()
            User.query.filter(User.id.in_(others)).update({'is_admin': True}, synchronize_session=False)
            db.session.commit()


def test_a_pending_administrator_is_not_the_one_who_remains(made, monkeypatch):
    monkeypatch.setenv('SSO_ADMIN_GROUPS', 'speakr-admins')
    uid, email = _user(made, True, is_admin=True)
    pending, _ = _user(made, False, is_admin=True)
    client = _session(email)

    def by_group():
        with app.app_context():
            return sso_groups.sync_admin(db.session.get(User, uid), {'sub': 's', 'groups': ['staff']})

    with _only_admins(uid, pending):
        _require(True)
        response = client.put(f'/admin/users/{uid}', json={'is_admin': False})
        assert response.status_code == 400 and response.get_json()['code'] == 'last_admin_demotion'
        assert by_group() is False
        assert _get(uid).is_admin is True
        # The pending administrator can lose the right: an approved one stays
        assert client.post(f'/admin/users/{pending}/toggle-admin').status_code == 200
        with app.app_context():
            db.session.get(User, pending).is_admin = True
            db.session.commit()
        # Without the approval a pending administrator can sign in, and counts
        _require(False)
        assert by_group() is True
        assert _get(uid).is_admin is False
