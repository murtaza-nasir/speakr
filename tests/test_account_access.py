"""What opens an account ends when it should, and a token cannot outlive itself.

Rules, each checked for every kind of credential:

- the sign-in of a deleted account opens no later account with the same id;
- a password reset ends browser sessions and API tokens, a password change
  ends the sessions, and the tokens when asked;
- a first link by email address to SSO or LDAP ends all earlier access,
  except for a proven address (SSO) and for administrators (SSO);
- with an API token, nobody changes how an account is signed in to;
- /resend-verification answers alike for every typed address.
"""

import re
import secrets
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest

from src.app import app, bcrypt, db
from src.auth.sso import create_or_update_sso_user
from src.models import APIToken, AuditEvent, PushSubscription, User, Webhook
from src.models import user as user_module
from src.services.email import generate_password_reset_token
from src.utils.token_auth import hash_token

PASSWORD = 'Correct-Horse-9!'
OTHER = 'Another-Horse-9!'
pytestmark = pytest.mark.usefixtures('disable_csrf')


@pytest.fixture(autouse=True)
def _random_versions(monkeypatch):
    monkeypatch.setattr(user_module, '_first_session_version', user_module._first_session_version.original)


@pytest.fixture(autouse=True)
def _no_administrators_left():
    """Later tests count the notices of all administrators."""
    with app.app_context():
        before = {i for (i,) in db.session.query(User.id).filter(User.is_admin.is_(True))}
    yield
    with app.app_context():
        for user in User.query.filter(User.is_admin.is_(True)):
            if user.id not in before:
                user.is_admin = False
        db.session.commit()


def _account(**fields):
    s = uuid.uuid4().hex[:8]
    fields.setdefault('password', bcrypt.generate_password_hash(PASSWORD).decode())
    fields.setdefault('email_verified', True)
    with app.app_context():
        u = User(username=f'acc_{s}', email=f'acc_{s}@local.test', **fields)
        db.session.add(u)
        db.session.commit()
        return u.id, u.email


def _token(uid):
    plain = 'tok-' + secrets.token_urlsafe(16)
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name='t'))
        db.session.commit()
    return {'Authorization': f'Bearer {plain}'}


def _sign_in(email, password=PASSWORD):
    client = app.test_client()
    client.post('/login', data={'email': email, 'password': password})
    return client


def _me(client, headers=None):
    r = client.get('/api/v1/users/me', headers=headers)
    return r.get_json()['id'] if r.status_code == 200 else None


def _get(uid):
    return db.session.get(User, uid)


# --- a deleted account ----------------------------------------------------------

def test_the_cookie_of_a_deleted_account_opens_no_later_account():
    uid, email = _account()
    old = _sign_in(email)
    assert _me(old) == uid
    with app.app_context():
        db.session.delete(_get(uid))
        db.session.commit()
        # The id is given again, as SQLite does for the newest account
        db.session.add(User(id=uid, username=f'n_{uuid.uuid4().hex[:8]}', email=f'{uuid.uuid4().hex}@local.test'))
        db.session.commit()
    assert _me(old) is None


def test_a_bare_id_of_before_the_upgrade_opens_no_new_account():
    uid, _ = _account()
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(uid)
        sess['_fresh'] = True
    assert _me(client) is None


def test_existing_sign_ins_without_a_version_stay_valid():
    uid, email = _account(session_version=0)
    assert _me(_sign_in(email)) == uid
    with app.app_context():
        assert _get(uid).get_id() == str(uid)


# --- password change and reset ----------------------------------------------------

@pytest.mark.parametrize('revoke', [False, True])
def test_password_change_ends_tokens_only_when_asked(revoke):
    uid, email = _account()
    here, elsewhere, token = _sign_in(email), _sign_in(email), _token(uid)
    data = {'current_password': PASSWORD, 'new_password': OTHER, 'confirm_password': OTHER}
    if revoke:
        data['revoke_tokens'] = '1'
    here.post('/change_password', data=data)
    assert _me(here) == uid and _me(elsewhere) is None
    assert _me(app.test_client(), token) == (None if revoke else uid)
    assert _me(_sign_in(email, OTHER)) == uid


def test_password_reset_ends_sessions_and_tokens():
    uid, email = _account()
    session, token = _sign_in(email), _token(uid)
    with app.app_context():
        link = generate_password_reset_token(uid)
        _get(uid).password_reset_token = hash_token(link)
        db.session.commit()
    app.test_client().post(f'/reset-password/{link}', data={'password': OTHER, 'confirm_password': OTHER})
    assert _me(session) is None and _me(app.test_client(), token) is None
    assert _me(_sign_in(email, OTHER)) == uid


def test_a_password_set_by_an_administrator_ends_the_tokens_of_another_account_only():
    admin, admin_email = _account(is_admin=True)
    uid, _ = _account()
    client, own, theirs = _sign_in(admin_email), _token(admin), _token(uid)
    assert client.put(f'/admin/users/{uid}', json={'password': OTHER}).status_code == 200
    assert client.put(f'/admin/users/{admin}', json={'password': OTHER}).status_code == 200
    assert _me(app.test_client(), theirs) is None
    assert _me(app.test_client(), own) == admin


def test_a_reset_link_ends_with_a_password_or_address_set_by_an_administrator():
    _, admin_email = _account(is_admin=True)
    client = _sign_in(admin_email)
    for body in ({'password': OTHER}, {'email': f'{uuid.uuid4().hex[:8]}@local.test'}):
        uid, _ = _account()
        with app.app_context():
            user = db.session.get(User, uid)
            user.password_reset_token, user.password_reset_sent_at = uuid.uuid4().hex, datetime.utcnow()
            db.session.commit()
        assert client.put(f'/admin/users/{uid}', json=body).status_code == 200
        with app.app_context():
            user = db.session.get(User, uid)
            assert user.password_reset_token is None and user.password_reset_sent_at is None


# --- the first link to an external identity ----------------------------------------

def _with_everything(uid):
    with app.app_context():
        db.session.add(Webhook(user_id=uid, name='w', url='https://hooks.example/x', events='[]'))
        db.session.add(PushSubscription(user_id=uid, endpoint=f'https://push.example/{uuid.uuid4().hex}',
                                        p256dh_key='k', auth_key='a'))
        db.session.commit()
    return _token(uid)


def _sso(email, subject=None, **claims):
    subject = subject or f'sub-{uuid.uuid4().hex}'
    with app.test_request_context('/'):
        return create_or_update_sso_user({'sub': subject, 'email': email, 'email_verified': True, **claims}).id


def _ldap(email):
    from src.auth.ldap_signin import DirectoryEntry, _link
    with app.app_context():
        user = User.find_by_email(email)
        fields = {f: None for f in DirectoryEntry.__dataclass_fields__}
        fields.update(ldap_id=uuid.uuid4().hex, email=email, dn='uid=x')
        _link(user, DirectoryEntry(**fields))
        db.session.commit()
        return user.id


@pytest.mark.parametrize('link', [_sso, _ldap])
def test_a_first_link_by_email_ends_all_earlier_access(link):
    """Someone registered the address of another person before that person's first sign-in."""
    uid, email = _account()
    session, token = _sign_in(email), _with_everything(uid)
    assert _me(session) == uid and _me(app.test_client(), token) == uid
    assert link(email) == uid
    assert _me(session) is None
    assert _me(app.test_client(), token) is None
    assert _me(_sign_in(email)) is None
    with app.app_context():
        user = _get(uid)
        assert user.password is None and user.password_reset_token is None
        assert [w.enabled for w in Webhook.query.filter_by(user_id=uid)] == [False]
        assert PushSubscription.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize('fields', [
    pytest.param({'email_verification_sent_at': datetime(2026, 1, 1)}, id='address proven by a verification email'),
    pytest.param({'is_admin': True}, id='administrator'),
])
def test_a_first_sso_link_keeps_the_access_of_a_known_holder(fields):
    uid, email = _account(**fields)
    session, token = _sign_in(email), _token(uid)
    assert _sso(email) == uid
    assert _me(session) == uid and _me(app.test_client(), token) == uid
    assert _me(_sign_in(email)) == uid


def test_an_unverified_address_is_not_proven_by_the_sent_email():
    uid, email = _account(email_verified=False, email_verification_sent_at=datetime(2026, 1, 1))
    token = _token(uid)
    _sso(email)
    assert _me(app.test_client(), token) is None


def test_another_sso_identity_does_not_take_over_a_linked_account(monkeypatch):
    uid, email = _account(sso_provider='SSO', sso_subject=f'first-{uuid.uuid4().hex}')
    with pytest.raises(PermissionError):
        _sso(email, 'second')
    monkeypatch.setenv('SSO_RELINK_BY_EMAIL', 'true')
    assert _sso(email, f'moved-{uuid.uuid4().hex}') == uid


def test_the_same_entra_person_with_a_new_subject_is_linked_again():
    tid, oid = str(uuid.uuid4()), str(uuid.uuid4())
    _, email = _account()
    uid = _sso(email, tid=tid, oid=oid)
    assert _sso(email, tid=tid, oid=oid) == uid
    with pytest.raises(PermissionError):
        _sso(email, tid=tid, oid=str(uuid.uuid4()))


def test_an_account_of_the_directory_is_not_linked_to_sso(monkeypatch):
    _, email = _account(password=None, ldap_id=uuid.uuid4().hex)
    monkeypatch.setenv('LDAP_ENABLED', 'true')
    with pytest.raises(PermissionError):
        _sso(email)


# --- a token does not change how an account is signed in to ---------------------------

def _state(uid):
    with app.app_context():
        u = _get(uid)
        return u.password, u.email, bool(u.is_admin), u.sso_subject, bool(u.approved)


@pytest.mark.parametrize('stale_cookie', [False, True])
def test_a_token_changes_no_sign_in(stale_cookie):
    uid, email = _account(is_admin=True, sso_subject=f's-{uuid.uuid4().hex}', approved=False)
    other, _ = _account(approved=False)
    token = _token(uid)
    client = app.test_client()
    if stale_cookie:
        _, gone = _account()
        client = _sign_in(gone)
        with app.app_context():
            User.find_by_email(gone).end_all_sessions()
            db.session.commit()
        assert _me(client) is None
    before = _state(uid), _state(other)
    name = f'x_{uuid.uuid4().hex[:8]}'
    calls = [
        client.post('/auth/sso/link', headers=token),
        client.post('/auth/sso/unlink', headers=token),
        client.post('/change_password', headers=token, data={
            'current_password': PASSWORD, 'new_password': OTHER, 'confirm_password': OTHER}),
        client.put(f'/admin/users/{uid}', headers=token, json={'password': OTHER}),
        client.put(f'/admin/users/{other}', headers=token, json={'password': OTHER}),
        client.put(f'/admin/users/{uid}', headers=token, json={'email': 'x@evil.test'}),
        client.put(f'/admin/users/{other}', headers=token, json={'is_admin': True}),
        client.put(f'/admin/users/{uid}', headers=token, json={'approved': True}),
        client.put(f'/admin/users/{other}', headers=token, json={'approved': True}),
        client.post(f'/admin/users/{other}/toggle-admin', headers=token),
        client.post('/admin/users', headers=token, json={
            'username': name, 'email': f'{name}@local.test', 'password': OTHER, 'is_admin': True}),
    ]
    assert [r.status_code for r in calls] == [403] * len(calls)
    assert {r.get_json()['code'] for r in calls} == {'browser_session_required'}
    assert (_state(uid), _state(other)) == before


def test_a_token_still_manages_ordinary_accounts():
    uid, _ = _account(is_admin=True)
    token, client = _token(uid), app.test_client()
    name = f'x_{uuid.uuid4().hex[:8]}'
    made = client.post('/admin/users', headers=token, json={
        'username': name, 'email': f'{name}@local.test', 'password': OTHER})
    assert made.status_code == 201
    changed = client.put(f"/admin/users/{made.get_json()['id']}", headers=token, json={
        'email': f'{name}@LOCAL.test', 'is_admin': False, 'storage_quota_mb': 5})
    assert changed.status_code == 200 and changed.get_json()['storage_quota_mb'] == 5


def test_a_token_cannot_demote_an_administrator():
    admin, _ = _account(is_admin=True)
    target, _ = _account(is_admin=True)
    token, client = _token(admin), app.test_client()
    with app.app_context():
        before = AuditEvent.query.filter_by(
            event='admin.user.role_changed', target_user_id=target).count()
    response = client.put(f'/admin/users/{target}', headers=token, json={'is_admin': False})
    assert response.status_code == 403
    assert response.get_json()['code'] == 'browser_session_required'
    with app.app_context():
        assert _get(target).is_admin is True
        assert AuditEvent.query.filter_by(
            event='admin.user.role_changed', target_user_id=target).count() == before


def test_a_token_cannot_demote_an_administrator_by_toggle():
    admin, _ = _account(is_admin=True)
    target, _ = _account(is_admin=True)
    token, client = _token(admin), app.test_client()
    response = client.post(f'/admin/users/{target}/toggle-admin', headers=token)
    assert response.status_code == 403
    assert response.get_json()['code'] == 'browser_session_required'
    with app.app_context():
        assert _get(target).is_admin is True


def test_a_token_can_change_other_fields_of_an_administrator():
    admin, _ = _account(is_admin=True)
    target, _ = _account(is_admin=True)
    token, client = _token(admin), app.test_client()
    changed = client.put(f'/admin/users/{target}', headers=token, json={'storage_quota_mb': 7})
    assert changed.status_code == 200 and changed.get_json()['storage_quota_mb'] == 7
    unchanged = client.put(f'/admin/users/{target}', headers=token, json={'is_admin': True})
    assert unchanged.status_code == 200 and unchanged.get_json()['is_admin'] is True


def test_a_browser_session_can_change_the_administrator_right_in_either_direction():
    _, admin_email = _account(is_admin=True)
    target, _ = _account(is_admin=True)
    client = _sign_in(admin_email)
    demoted = client.put(f'/admin/users/{target}', json={'is_admin': False})
    assert demoted.status_code == 200, demoted.data
    with app.app_context():
        assert _get(target).is_admin is False
    promoted = client.put(f'/admin/users/{target}', json={'is_admin': True})
    assert promoted.status_code == 200, promoted.data
    with app.app_context():
        assert _get(target).is_admin is True
    toggled = client.post(f'/admin/users/{target}/toggle-admin')
    assert toggled.status_code == 200 and toggled.get_json()['is_admin'] is False
    with app.app_context():
        assert _get(target).is_admin is False
    toggled = client.post(f'/admin/users/{target}/toggle-admin')
    assert toggled.status_code == 200 and toggled.get_json()['is_admin'] is True


def test_the_last_administrator_is_not_demoted():
    admin, admin_email = _account(is_admin=True)
    with app.app_context():
        others = [user.id for user in User.query.filter(
            User.is_admin.is_(True), User.id != admin).all()]
        for uid in others:
            _get(uid).is_admin = False
        db.session.commit()
    try:
        client = _sign_in(admin_email)
        response = client.put(f'/admin/users/{admin}', json={'is_admin': False})
        assert response.status_code == 400
        assert response.get_json()['code'] == 'last_admin_demotion'
        with app.app_context():
            assert _get(admin).is_admin is True
        response = client.post(f'/admin/users/{admin}/toggle-admin')
        assert response.status_code == 400
        assert response.get_json()['code'] == 'cannot_change_own_admin'
    finally:
        with app.app_context():
            for uid in others:
                user = _get(uid)
                if user is not None:
                    user.is_admin = True
            db.session.commit()


# --- the verification form ------------------------------------------------------------

def test_the_verification_form_answers_alike_for_every_typed_address():
    _, verified = _account()
    _, fresh = _account(email_verified=False)
    _, waiting = _account(email_verified=False, email_verification_sent_at=datetime.utcnow())
    _, failing = _account(email_verified=False)
    pages, sent = set(), []

    def send(user):
        sent.append(user.email)
        return user.email != failing

    with patch('src.api.auth.is_email_verification_enabled', return_value=True), \
            patch('src.api.auth.is_smtp_configured', return_value=True), \
            patch('src.api.auth.send_verification_email', side_effect=send):
        for email in ('nobody@local.test', verified, fresh, waiting, failing):
            r = app.test_client().post('/resend-verification', data={'email': email})
            text = r.get_data(as_text=True).replace(email, 'ADDRESS')
            # The CSRF token and the script nonce differ on every page
            pages.add((r.status_code, re.sub(r'(name="csrf[-_]token" (?:value|content)|nonce)="[^"]*"', r'\1', text)))
    assert len(pages) == 1
    assert sent == [fresh, failing]
