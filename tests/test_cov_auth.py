#!/usr/bin/env python3
"""Coverage tests for src/api/auth.py — the auth/login/account security boundary.

These exercise the HTTP-facing auth blueprint: login (success/failure/logout),
the /account handler's two distinct persistence branches (personal-info vs
preferences — the branch where a past bug routed ``ui_language`` to the wrong
column), password change (success + wrong-current-password rejection),
registration gating (ALLOW_REGISTRATION + REGISTRATION_ALLOWED_DOMAINS), the
SSO callback paths (OIDC client mocked), and auth-required routes redirecting
when unauthenticated.

Hermetic & offline: conftest.py points the app at a throwaway SQLite DB and
sets safe env defaults; SSO/OIDC and SMTP effects are patched. CSRF is disabled
per test_client.

Run (pytest, isolated temp DB from conftest.py):
    python -m pytest tests/test_cov_auth.py -q
"""

import os
import sys
import uuid
import contextlib
from unittest import mock
from flask import redirect

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import SSOBrowserSession, User, SystemSetting  # noqa: E402
from src.api import auth as auth_mod  # noqa: E402

pytestmark = pytest.mark.usefixtures("disable_csrf")


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture
def app_ctx():
    with app.app_context():
        yield


@pytest.fixture
def cleanup_users(app_ctx):
    created = {"usernames": set(), "emails": set(), "subjects": set()}
    yield created
    q = User.query.filter(
        db.or_(
            User.username.in_(created["usernames"] or [""]),
            User.email.in_(created["emails"] or [""]),
            User.sso_subject.in_(created["subjects"] or [""]),
        )
    )
    for u in q.all():
        SSOBrowserSession.query.filter_by(user_id=u.id).delete()
        db.session.delete(u)
    db.session.commit()


# Plaintext password used for login tests; hashed via the same bcrypt the app
# verifies with so check_password_hash succeeds.
GOOD_PW = "Sup3rSecret!"


def _track(cleanup, user):
    cleanup["usernames"].add(user.username)
    cleanup["emails"].add(user.email)
    if user.sso_subject:
        cleanup["subjects"].add(user.sso_subject)


def _mk_user(cleanup, password=GOOD_PW, sso_subject=None, is_admin=False,
             email_verified=True, **extra):
    username = "u_" + uuid.uuid4().hex[:14]
    email = uuid.uuid4().hex[:10] + "@example.com"
    hashed = auth_mod.bcrypt.generate_password_hash(password).decode('utf-8') if password else None
    u = User(username=username, email=email, password=hashed, sso_subject=sso_subject,
             is_admin=is_admin, email_verified=email_verified, **extra)
    db.session.add(u)
    db.session.commit()
    _track(cleanup, u)
    return u


@contextlib.contextmanager
def _client_logged_in_as(user):
    client = app.test_client()
    with client.session_transaction() as s:
        s['_user_id'] = str(user.id)
        s['_fresh'] = True
    yield client


def _session_cookie_value(client):
    cookie = client.get_cookie(app.config.get('SESSION_COOKIE_NAME', 'session'))
    return cookie.value if cookie is not None else None


def _cookie_value(client, name):
    cookie = client.get_cookie(name)
    return cookie.value if cookie is not None else None


def _replay_client(name, value):
    """A fresh client carrying only the one captured cookie.

    Flask-Login caches the resolved user on g for the shared app context of
    the test, so pop it to make the replay re-run the user loader against
    the replayed cookie (pattern in test_old_session_id_rejected_after_login).
    """
    from flask import g
    client = app.test_client()
    client.set_cookie(name, value)
    try:
        g.pop('_login_user', None)
    except RuntimeError:
        pass
    return client


def _log_in_with_remember(client, user):
    resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW,
                                       'remember': 'y'})
    assert resp.status_code == 302, resp.data
    return resp


def _bearer_for(user_id):
    """A full-access API token header for user_id, and the token's id."""
    from src.models import APIToken
    from src.utils.token_auth import hash_token
    plain = 'tok-' + uuid.uuid4().hex
    token = APIToken(user_id=user_id, token_hash=hash_token(plain), name='logout-test')
    db.session.add(token)
    db.session.commit()
    return {'Authorization': f'Bearer {plain}'}, token.id


@contextlib.contextmanager
def _auto_translation_admin(allow):
    """Set the global auto-translation switch the account page reads, then
    restore it so other tests keep the shipped default (disabled)."""
    from src.models import SystemSetting
    row = SystemSetting.query.filter_by(key='disable_auto_translation').first()
    old_value = row.value if row else None
    SystemSetting.set_setting('disable_auto_translation', 'false' if allow else 'true',
                              setting_type='boolean')
    try:
        yield
    finally:
        if old_value is None:
            SystemSetting.query.filter_by(key='disable_auto_translation').delete()
        else:
            SystemSetting.set_setting('disable_auto_translation', old_value, setting_type='boolean')
        db.session.commit()


@contextlib.contextmanager
def _attachments_setting(on):
    """Save the administrator's attachments switch, then put the row back."""
    from src.utils import system_settings
    row = SystemSetting.query.filter_by(key='enable_attachments').first()
    old_value = row.value if row else None
    system_settings.save('enable_attachments', 'true' if on else 'false')
    try:
        yield
    finally:
        system_settings.save('enable_attachments', old_value)


@contextlib.contextmanager
def _envset(**overrides):
    saved = {k: os.environ.get(k) for k in overrides}
    setting_saved = {}
    _ENV_TO_SETTING = {
        'ALLOW_REGISTRATION': 'allow_registration',
        'REGISTRATION_ALLOWED_DOMAINS': 'registration_allowed_domains',
        'REGISTRATION_REQUIRES_APPROVAL': 'registration_requires_approval',
    }
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        with app.app_context():
            for k, v in overrides.items():
                if k in _ENV_TO_SETTING:
                    key = _ENV_TO_SETTING[k]
                    row = SystemSetting.query.filter_by(key=key).first()
                    setting_saved[k] = row.value if row else None
                    if v is None:
                        SystemSetting.query.filter_by(key=key).delete()
                    else:
                        # No saved value, so the .env value under test applies.
                        SystemSetting.set_setting(
                            key, None,
                            setting_type='string' if key == 'registration_allowed_domains' else 'boolean')
            db.session.commit()
        yield
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old
        with app.app_context():
            for k, old in setting_saved.items():
                key = _ENV_TO_SETTING[k]
                if old is None:
                    SystemSetting.query.filter_by(key=key).delete()
                else:
                    SystemSetting.set_setting(key, old,
                                             setting_type='string' if key == 'registration_allowed_domains' else 'boolean')
            db.session.commit()



# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------

def test_login_success_sets_session_and_redirects(cleanup_users):
    user = _mk_user(cleanup_users)
    client = app.test_client()
    resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
    assert resp.status_code == 302
    assert '/login' not in resp.headers['Location']
    with client.session_transaction() as s:
        assert s.get('_user_id') == str(user.id)


def test_password_login_rotates_session_id(cleanup_users):
    # A fixated pre-login session (marker planted before authentication)
    # must not survive login: the cookie value changes and the planted
    # key is gone from the authenticated session.
    user = _mk_user(cleanup_users)
    client = app.test_client()
    with client.session_transaction() as s:
        s['fixated_marker'] = 'attacker-known'
    pre_login_cookie = _session_cookie_value(client)
    assert pre_login_cookie
    resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
    assert resp.status_code == 302
    post_login_cookie = _session_cookie_value(client)
    assert post_login_cookie and post_login_cookie != pre_login_cookie
    with client.session_transaction() as s:
        assert s.get('_user_id') == str(user.id)
        assert 'fixated_marker' not in s


def test_old_session_id_rejected_after_login(cleanup_users):
    # The pre-login cookie carries no sign-in, so replaying it after the
    # victim signed in must not authenticate either. Flask-Login caches
    # the resolved user on ``g`` for the shared app context of this test,
    # so pop it to make the replay request re-run the user loader against
    # the replayed session (pattern in tests/test_recording_sessions.py).
    from flask import g
    user = _mk_user(cleanup_users)
    client = app.test_client()
    with client.session_transaction() as s:
        s['fixated_marker'] = 'attacker-known'
    pre_login_cookie = _session_cookie_value(client)
    resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
    assert resp.status_code == 302
    replay = app.test_client()
    replay.set_cookie(app.config.get('SESSION_COOKIE_NAME', 'session'), pre_login_cookie)
    try:
        g.pop('_login_user', None)
    except RuntimeError:
        pass
    resp = replay.get('/account')
    assert resp.status_code == 302
    assert '/login' in resp.headers['Location']
    with replay.session_transaction() as s:
        assert '_user_id' not in s


def test_login_respects_safe_next(cleanup_users):
    user = _mk_user(cleanup_users)
    client = app.test_client()
    resp = client.post('/login?next=/recordings', data={'email': user.email, 'password': GOOD_PW})
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/recordings')


def test_login_rejects_unsafe_next(cleanup_users):
    user = _mk_user(cleanup_users)
    client = app.test_client()
    resp = client.post('/login?next=//evil.com', data={'email': user.email, 'password': GOOD_PW})
    assert resp.status_code == 302
    assert 'evil.com' not in resp.headers['Location']


def test_login_when_already_authenticated_redirects(cleanup_users):
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        resp = client.get('/login')
        assert resp.status_code == 302


def test_logout_clears_session(cleanup_users):
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        # Logout is POST-only (CSRF-protected) so a cross-site GET can't force it.
        resp = client.post('/logout')
        assert resp.status_code == 302
        with client.session_transaction() as s:
            assert '_user_id' not in s


def test_logout_rejects_get(cleanup_users):
    # A cross-site <img src="/logout"> style GET must not log the user out.
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        resp = client.get('/logout')
        assert resp.status_code == 405
        with client.session_transaction() as s:
            assert s.get('_user_id') == str(user.id)  # still logged in


def test_logout_revokes_copied_session_and_remember_cookies(cleanup_users):
    # With "Sign out of all browsers when I sign out" on, signing out ends
    # every session of the account: a cookie copied before the sign-out must stop authenticating in a fresh browser, whether it
    # is the session cookie or the remember-me cookie on its own. Both
    # replays are shown to work first, so the refusals are the sign-out.
    user = _mk_user(cleanup_users, sign_out_everywhere=True)
    client = app.test_client()
    _log_in_with_remember(client, user)
    session_name = app.config.get('SESSION_COOKIE_NAME', 'session')
    remember_name = app.config.get('REMEMBER_COOKIE_NAME', 'remember_token')
    session_cookie = _cookie_value(client, session_name)
    remember_cookie = _cookie_value(client, remember_name)
    assert session_cookie and remember_cookie
    assert _replay_client(session_name, session_cookie).get('/api/recordings').status_code == 200
    assert _replay_client(remember_name, remember_cookie).get('/account').status_code == 200

    resp = client.post('/logout')
    assert resp.status_code == 302

    # This browser is signed out, as before.
    assert client.get('/api/recordings').status_code == 401
    with client.session_transaction() as s:
        assert '_user_id' not in s

    # The copied session cookie is refused everywhere now.
    replayed = _replay_client(session_name, session_cookie)
    assert replayed.get('/api/recordings').status_code == 401
    resp = replayed.get('/account')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']

    # The copied remember-me cookie alone is refused and mints no session:
    # a second protected call with whatever it left behind is refused too.
    replayed = _replay_client(remember_name, remember_cookie)
    assert replayed.get('/api/recordings').status_code == 401
    resp = replayed.get('/account')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_login_after_logout_works_and_old_cookies_stay_revoked(cleanup_users):
    user = _mk_user(cleanup_users, sign_out_everywhere=True)
    client = app.test_client()
    _log_in_with_remember(client, user)
    session_name = app.config.get('SESSION_COOKIE_NAME', 'session')
    remember_name = app.config.get('REMEMBER_COOKIE_NAME', 'remember_token')
    old_session = _cookie_value(client, session_name)
    old_remember = _cookie_value(client, remember_name)
    assert old_session and old_remember
    assert client.post('/logout').status_code == 302

    _log_in_with_remember(client, user)
    assert client.get('/api/recordings').status_code == 200
    assert client.get('/account').status_code == 200
    new_session = _cookie_value(client, session_name)
    new_remember = _cookie_value(client, remember_name)
    assert new_session and new_session != old_session
    assert new_remember and new_remember != old_remember

    # The fresh remember-me cookie signs a fresh browser in on its own.
    assert _replay_client(remember_name, new_remember).get('/api/recordings').status_code == 200

    # The cookies from before the sign-out never become valid again.
    assert _replay_client(session_name, old_session).get('/api/recordings').status_code == 401
    replayed = _replay_client(remember_name, old_remember)
    assert replayed.get('/api/recordings').status_code == 401
    resp = replayed.get('/account')
    assert resp.status_code == 302 and '/login' in resp.headers['Location']


def test_logout_increments_the_persisted_session_version(cleanup_users):
    user = _mk_user(cleanup_users, sign_out_everywhere=True)
    before = db.session.get(User, user.id).session_version or 0
    with _client_logged_in_as(user) as client:
        assert client.post('/logout').status_code == 302
        after = db.session.get(User, user.id).session_version or 0
        assert after == before + 1
        assert db.session.get(User, user.id).get_id() == f'{user.id}:{after}'
        # A second sign-out, now anonymous, changes nothing.
        assert client.post('/logout').status_code == 302
        assert (db.session.get(User, user.id).session_version or 0) == after


def test_anonymous_logout_redirects_and_changes_no_account(cleanup_users):
    user = _mk_user(cleanup_users)  # an account exists, but nobody is signed in
    before = db.session.get(User, user.id).session_version or 0
    resp = app.test_client().post('/logout')
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/login')
    assert (db.session.get(User, user.id).session_version or 0) == before


def test_logout_leaves_api_tokens_working(cleanup_users):
    # Only browser sessions end at sign-out; API tokens are not cookies and
    # keep working until they are revoked as before.
    from flask import g
    from src.models import APIToken
    user = _mk_user(cleanup_users, sign_out_everywhere=True)
    headers, token_id = _bearer_for(user.id)
    with _client_logged_in_as(user) as client:
        assert client.post('/logout').status_code == 302
    try:
        g.pop('_login_user', None)
    except RuntimeError:
        pass
    assert app.test_client().get('/api/recordings', headers=headers).status_code == 200
    db.session.delete(db.session.get(APIToken, token_id))
    db.session.commit()


def test_login_blocked_when_email_unverified(cleanup_users):
    # auth.py:205 — verification required AND user not verified ⇒ login
    # is gated: the check-email page renders and no session is established.
    user = _mk_user(cleanup_users, email_verified=False)
    with mock.patch.object(auth_mod, 'is_email_verification_required', return_value=True):
        client = app.test_client()
        resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
        assert resp.status_code == 200  # check_email page, not a login redirect
        with client.session_transaction() as s:
            assert '_user_id' not in s


def test_login_succeeds_when_email_verified(cleanup_users):
    # The companion: even with verification required, a VERIFIED user logs
    # in. This kills the and->or mutation on auth.py:205 (under `or`, a
    # verified user would be wrongly blocked).
    user = _mk_user(cleanup_users, email_verified=True)
    with mock.patch.object(auth_mod, 'is_email_verification_required', return_value=True):
        client = app.test_client()
        resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
        assert resp.status_code == 302
        with client.session_transaction() as s:
            assert s.get('_user_id') == str(user.id)


def test_login_blocked_when_approval_is_pending(cleanup_users):
    # With approval required, an unapproved account gets the login form again
    # and no session, even with the right password.
    user = _mk_user(cleanup_users, approved=False)
    with _envset(REGISTRATION_REQUIRES_APPROVAL='true'):
        client = app.test_client()
        resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
        assert resp.status_code == 200
        assert 'Your account is awaiting administrator approval.' in resp.get_data(as_text=True)
        with client.session_transaction() as s:
            assert '_user_id' not in s


def test_login_succeeds_for_an_approved_user_when_approval_is_required(cleanup_users):
    user = _mk_user(cleanup_users, approved=True)
    with _envset(REGISTRATION_REQUIRES_APPROVAL='true'):
        client = app.test_client()
        resp = client.post('/login', data={'email': user.email, 'password': GOOD_PW})
        assert resp.status_code == 302
        with client.session_transaction() as s:
            assert s.get('_user_id') == str(user.id)


LOGIN_FAILED = "Wrong email or password."
PASSWORD_LOGIN_DISABLED = "Sign in with SSO. Password sign-in is turned off."


def _post_login(email, password):
    """POST /login, counting bcrypt checks (#534)."""
    real = auth_mod.bcrypt.check_password_hash
    with mock.patch.object(auth_mod.bcrypt, 'check_password_hash', side_effect=real) as check:
        client = app.test_client()
        resp = client.post('/login', data={'email': email, 'password': password})
        with client.session_transaction() as s:
            signed_in = '_user_id' in s
    return resp, check, signed_in


def test_login_sso_only_user_gets_the_generic_failure(cleanup_users):
    # User with no local password: password login refused with the same
    # message and the same bcrypt cost as an unknown address (#534).
    user = _mk_user(cleanup_users, password=None, sso_subject="sub-" + uuid.uuid4().hex)
    resp, check, signed_in = _post_login(user.email, GOOD_PW)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1


def test_login_unknown_email_runs_one_password_check(cleanup_users):
    resp, check, signed_in = _post_login(uuid.uuid4().hex[:8] + '@nobody.com', GOOD_PW)
    assert resp.status_code == 200  # the login form again
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1


def test_login_wrong_password_checks_the_stored_hash(cleanup_users):
    user = _mk_user(cleanup_users)
    resp, check, signed_in = _post_login(user.email, 'wrong-password')
    assert resp.status_code == 200  # the login form again
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert check.call_args.args[0] == user.password


LONG_ASCII_CANDIDATE = "x" * 80
CANDIDATE_73_BYTES = "x" * 73
EMOJI_CANDIDATE = "🙂" * 20
STRADDLING_CANDIDATE = "x" * 71 + "🙂"


def test_login_unknown_account_with_80_byte_password_is_refused_without_a_500(cleanup_users):
    email = uuid.uuid4().hex[:8] + '@nobody.com'
    assert len(LONG_ASCII_CANDIDATE.encode('utf-8')) == 80
    resp, check, signed_in = _post_login(email, LONG_ASCII_CANDIDATE)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert check.call_args.args[1] == LONG_ASCII_CANDIDATE.encode('utf-8')[:72]
    assert User.query.filter_by(email=email).first() is None


def test_login_unknown_account_with_20_emoji_password_is_refused_without_a_500(cleanup_users):
    email = uuid.uuid4().hex[:8] + '@nobody.com'
    assert len(EMOJI_CANDIDATE.encode('utf-8')) == 80
    resp, check, signed_in = _post_login(email, EMOJI_CANDIDATE)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert len(check.call_args.args[1]) == 72
    assert User.query.filter_by(email=email).first() is None


def test_login_unknown_account_with_73_byte_password_is_refused_without_a_500(cleanup_users):
    email = uuid.uuid4().hex[:8] + '@nobody.com'
    assert len(CANDIDATE_73_BYTES.encode('utf-8')) == 73
    resp, check, signed_in = _post_login(email, CANDIDATE_73_BYTES)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert len(check.call_args.args[1]) == 72
    assert User.query.filter_by(email=email).first() is None


def test_login_unknown_account_with_multibyte_password_straddling_byte_72_is_refused_without_a_500(cleanup_users):
    email = uuid.uuid4().hex[:8] + '@nobody.com'
    assert len(STRADDLING_CANDIDATE.encode('utf-8')) == 75
    resp, check, signed_in = _post_login(email, STRADDLING_CANDIDATE)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert check.call_args.args[1] == STRADDLING_CANDIDATE.encode('utf-8')[:72]
    assert User.query.filter_by(email=email).first() is None


def test_login_local_account_with_80_byte_password_is_refused_after_one_check(cleanup_users):
    user = _mk_user(cleanup_users)
    resp, check, signed_in = _post_login(user.email, LONG_ASCII_CANDIDATE)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert len(check.call_args.args[1]) == 72


def test_login_local_account_with_73_byte_password_is_refused_after_one_check(cleanup_users):
    user = _mk_user(cleanup_users)
    resp, check, signed_in = _post_login(user.email, CANDIDATE_73_BYTES)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert len(check.call_args.args[1]) == 72


@pytest.mark.parametrize("password,ok", [("Aa1!" + "x" * 68, True), ("Aa1!" + "x" * 69, False), ("Aa1!" + "é" * 35, False)])
def test_a_new_password_has_at_most_72_bytes(password, ok):
    from types import SimpleNamespace
    from wtforms.validators import ValidationError
    from src.utils import password_check
    with app.test_request_context():
        if ok:
            password_check(None, SimpleNamespace(data=password))
        else:
            with pytest.raises(ValidationError, match="72"):
                password_check(None, SimpleNamespace(data=password))


def test_a_long_password_stored_before_bcrypt_5_still_signs_in(cleanup_users):
    """Older bcrypt versions left out what follows byte 72 when the hash was made."""
    long_password = "Aa1!" + "é" * 40
    user = _mk_user(cleanup_users)
    user.password = auth_mod.bcrypt.generate_password_hash(long_password.encode('utf-8')[:72]).decode('utf-8')
    db.session.commit()
    resp, _, signed_in = _post_login(user.email, "Bb1!" + "é" * 40)
    assert resp.status_code == 200 and not signed_in
    resp, check, signed_in = _post_login(user.email, long_password)
    assert resp.status_code == 302 and signed_in
    assert check.call_count == 1


def test_login_local_account_with_exactly_72_byte_wrong_password_is_refused(cleanup_users):
    user = _mk_user(cleanup_users)
    candidate = "x" * 72
    assert len(candidate.encode('utf-8')) == 72
    resp, check, signed_in = _post_login(user.email, candidate)
    assert resp.status_code == 200
    assert not signed_in
    assert LOGIN_FAILED in resp.get_data(as_text=True)
    assert check.call_count == 1
    assert check.call_args.args[0] == user.password


def test_login_local_account_with_exactly_72_byte_correct_password_succeeds(cleanup_users):
    candidate = "Aa1!" + "x" * 68
    assert len(candidate.encode('utf-8')) == 72
    user = _mk_user(cleanup_users, password=candidate)
    resp, check, signed_in = _post_login(user.email, candidate)
    assert resp.status_code == 302
    assert signed_in
    assert check.call_count == 1


@contextlib.contextmanager
def _password_login_disabled():
    with mock.patch.object(auth_mod, 'is_sso_enabled', return_value=True), \
         mock.patch.object(auth_mod, 'get_sso_config',
                           return_value={'disable_password_login': True, 'provider_name': 'SSO'}), \
         mock.patch.object(auth_mod, 'init_sso_client', return_value=None):
        yield


@pytest.mark.parametrize("who", ["unknown", "sso_only", "user_right_pw", "user_wrong_pw", "admin_wrong_pw"])
def test_password_login_disabled_answers_everyone_alike(cleanup_users, who):
    # With password login disabled, only an admin with the correct password
    # signs in; every other attempt gets the same message (#534).
    if who == "unknown":
        email, pw = uuid.uuid4().hex[:8] + '@nobody.com', GOOD_PW
    elif who == "sso_only":
        email, pw = _mk_user(cleanup_users, password=None, sso_subject="sub-" + uuid.uuid4().hex).email, GOOD_PW
    elif who == "admin_wrong_pw":
        email, pw = _mk_user(cleanup_users, is_admin=True).email, 'wrong-password'
    else:
        email = _mk_user(cleanup_users).email
        pw = GOOD_PW if who == "user_right_pw" else 'wrong-password'
    with _password_login_disabled():
        resp, check, signed_in = _post_login(email, pw)
    assert not signed_in
    assert PASSWORD_LOGIN_DISABLED in resp.get_data(as_text=True)
    assert check.call_count == 1


def test_password_login_disabled_still_admits_an_admin(cleanup_users):
    admin = _mk_user(cleanup_users, is_admin=True)
    with _password_login_disabled():
        resp, check, signed_in = _post_login(admin.email, GOOD_PW)
    assert resp.status_code == 302
    assert signed_in


# ---------------------------------------------------------------------------
# /account — personal-info branch vs preferences branch
# ---------------------------------------------------------------------------

def test_account_requires_login():
    client = app.test_client()
    resp = client.get('/account')
    assert resp.status_code in (302, 401)
    if resp.status_code == 302:
        assert '/login' in resp.headers['Location']


def test_account_personal_info_branch_persists_name_fields(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/account', data={
            'user_name': 'Jane Doe',
            'user_job_title': 'Engineer',
            'user_company': 'Acme',
        })
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    assert refreshed.name == 'Jane Doe'
    assert refreshed.job_title == 'Engineer'
    assert refreshed.company == 'Acme'


def test_account_personal_info_branch_does_not_touch_language(cleanup_users):
    # The personal-info branch must NOT write ui_language (past-bug guard).
    user = _mk_user(cleanup_users, ui_language='fr')
    uid = user.id
    with _client_logged_in_as(user) as client:
        client.post('/account', data={'user_name': 'Bob'})
    refreshed = db.session.get(User, uid)
    assert refreshed.ui_language == 'fr'  # unchanged
    assert refreshed.name == 'Bob'


def test_account_preferences_branch_persists_languages(cleanup_users):
    user = _mk_user(cleanup_users, ui_language='en')
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/account', data={
            'preferences_form': '1',
            'ui_language': 'es',
            'transcription_language': 'fr',
            'output_language': 'Spanish',
            'show_timestamps_simple_view': 'on',
            'editor_autosave': 'on',
            'audio_player_position': 'top',
        })
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    # ui_language goes to ui_language (NOT transcription_language) — the bug.
    assert refreshed.ui_language == 'es'
    assert refreshed.transcription_language == 'fr'
    assert refreshed.output_language == 'Spanish'
    assert refreshed.show_timestamps_simple_view is True
    assert refreshed.editor_autosave is True
    assert refreshed.audio_player_position == 'top'


def test_account_preferences_keyboard_shortcuts_setting(cleanup_users):
    # On for a new account; saved only by a form that rendered the checkbox.
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.keyboard_shortcuts is True
    with _client_logged_in_as(user) as client:
        # A form without the checkbox's marker leaves the setting alone
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
        assert db.session.get(User, uid).keyboard_shortcuts is True
        # The marker without the checkbox: turned off
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'keyboard_shortcuts_shown': '1'})
        assert db.session.get(User, uid).keyboard_shortcuts is False
        page = client.get('/account').get_data(as_text=True)
        assert '"enabled": false' in page
        assert 'id="prefKeyboardShortcuts" name="keyboard_shortcuts"  class' in page
        assert 'data-shortcuts-help' not in page
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'keyboard_shortcuts_shown': '1',
                                      'keyboard_shortcuts': 'on'})
        assert db.session.get(User, uid).keyboard_shortcuts is True
        page = client.get('/account').get_data(as_text=True)
        assert '"enabled": true' in page
        assert 'name="keyboard_shortcuts" checked' in page
        assert 'data-shortcuts-help' in page


def test_account_preferences_show_speaker_stats_setting(cleanup_users):
    # On for a new account; saved only by a form that rendered the checkbox.
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.show_speaker_stats is True
    with _client_logged_in_as(user) as client:
        assert '"showSpeakerStats": true' in client.get('/').get_data(as_text=True)
        # A form without the checkbox's marker (the language change) leaves the setting alone
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
        assert db.session.get(User, uid).show_speaker_stats is True
        # The marker without the checkbox: turned off
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'show_speaker_stats_shown': '1'})
        assert db.session.get(User, uid).show_speaker_stats is False
        page = client.get('/account').get_data(as_text=True)
        assert 'id="prefShowSpeakerStats" name="show_speaker_stats"  class' in page
        assert '"showSpeakerStats": false' in client.get('/').get_data(as_text=True)
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'show_speaker_stats_shown': '1',
                                      'show_speaker_stats': 'on'})
        assert db.session.get(User, uid).show_speaker_stats is True
        assert 'name="show_speaker_stats" checked' in client.get('/account').get_data(as_text=True)
        assert '"showSpeakerStats": true' in client.get('/').get_data(as_text=True)


def test_account_preferences_show_speaker_stats_null_means_on(cleanup_users):
    # An account from before the column has NULL: the stats are shown.
    user = _mk_user(cleanup_users)
    User.query.filter_by(id=user.id).update({'show_speaker_stats': None})
    db.session.commit()
    with _client_logged_in_as(user) as client:
        assert 'name="show_speaker_stats" checked' in client.get('/account').get_data(as_text=True)
        assert '"showSpeakerStats": true' in client.get('/').get_data(as_text=True)


def test_account_preferences_files_position(cleanup_users):
    # At the bottom of the Notes tab unless the user chooses the top; NULL means the bottom.
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.files_position is None
    with _attachments_setting(True), _client_logged_in_as(user) as client:
        assert '"filesPosition": "below"' in client.get('/').get_data(as_text=True)
        page = client.get('/account').get_data(as_text=True)
        assert 'name="files_position" value="below" checked' in page
        assert 'name="files_position" value="above" checked' not in page
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'files_position': 'above'})
        assert db.session.get(User, uid).files_position == 'above'
        assert '"filesPosition": "above"' in client.get('/').get_data(as_text=True)
        assert 'name="files_position" value="above" checked' in client.get('/account').get_data(as_text=True)
        # A form without the radios leaves the choice alone
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
        assert db.session.get(User, uid).files_position == 'above'
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'files_position': 'below'})
        assert db.session.get(User, uid).files_position == 'below'
        # Anything else is stored as NULL, which means below
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'files_position': 'sideways'})
        assert db.session.get(User, uid).files_position is None
        assert '"filesPosition": "below"' in client.get('/').get_data(as_text=True)


def test_account_preferences_stats_position(cleanup_users):
    # At the bottom of the Summary tab unless the user chooses the top; NULL means the bottom.
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.stats_position is None
    # The speaker stats do not depend on attachments
    with _attachments_setting(False), _client_logged_in_as(user) as client:
        assert '"statsPosition": "below"' in client.get('/').get_data(as_text=True)
        page = client.get('/account').get_data(as_text=True)
        assert 'name="stats_position" value="below" checked' in page
        assert 'name="stats_position" value="above" checked' not in page
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'stats_position': 'above'})
        assert db.session.get(User, uid).stats_position == 'above'
        # The place of the files is another choice
        assert db.session.get(User, uid).files_position is None
        assert '"statsPosition": "above"' in client.get('/').get_data(as_text=True)
        assert '"filesPosition": "below"' in client.get('/').get_data(as_text=True)
        assert 'name="stats_position" value="above" checked' in client.get('/account').get_data(as_text=True)
        # A form without the radios leaves the choice alone
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
        assert db.session.get(User, uid).stats_position == 'above'
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'files_position': 'above'})
        assert db.session.get(User, uid).stats_position == 'above'
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'stats_position': 'below'})
        assert db.session.get(User, uid).stats_position == 'below'
        # Anything else is stored as NULL, which means the bottom
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'stats_position': 'sideways'})
        assert db.session.get(User, uid).stats_position is None
        assert '"statsPosition": "below"' in client.get('/').get_data(as_text=True)


def test_account_page_names_the_two_places_alike(cleanup_users):
    user = _mk_user(cleanup_users)
    with _attachments_setting(True), _client_logged_in_as(user) as client:
        page = client.get('/account').get_data(as_text=True)
    for words in ('Bottom of the Summary tab', 'Top of the Summary tab', 'Bottom of the Notes tab', 'Top of the Notes tab'):
        assert f'>{words}<' in page, words
    assert 'Below the notes<' not in page and 'Above the notes<' not in page


def test_account_page_offers_the_files_position_only_while_attachments_are_on(cleanup_users):
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        with _attachments_setting(False):
            page = client.get('/account').get_data(as_text=True)
            assert 'name="files_position"' not in page
            # The speaker stats do not depend on attachments
            assert 'name="show_speaker_stats"' in page
            assert 'name="stats_position"' in page
        with _attachments_setting(True):
            assert 'name="files_position"' in client.get('/account').get_data(as_text=True)


def test_account_preferences_keyboard_shortcuts_null_means_on(cleanup_users):
    # An account from before the column has NULL: shortcuts are on.
    user = _mk_user(cleanup_users)
    uid = user.id
    User.query.filter_by(id=uid).update({'keyboard_shortcuts': None})
    db.session.commit()
    with _client_logged_in_as(user) as client:
        resp = client.get('/account')
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert '"enabled": true' in page
    assert 'name="keyboard_shortcuts" checked' in page


def test_account_preferences_branch_normalizes_legacy_language_name(cleanup_users):
    # Legacy display-name transcription language must be normalized to a code.
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        client.post('/account', data={
            'preferences_form': '1',
            'ui_language': 'en',
            'transcription_language': 'Français',
        })
    refreshed = db.session.get(User, uid)
    assert refreshed.transcription_language == 'fr'


def test_account_preferences_invalid_audio_position_falls_back(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        client.post('/account', data={
            'preferences_form': '1',
            'ui_language': 'en',
            'audio_player_position': 'sideways',
        })
    refreshed = db.session.get(User, uid)
    assert refreshed.audio_player_position == 'bottom'


def test_account_preferences_persist_default_recording_sort(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.default_recording_sort is None  # existing accounts keep the date-added default
    with _client_logged_in_as(user) as client:
        client.post('/account', data={
            'preferences_form': '1',
            'ui_language': 'en',
            'default_recording_sort': 'meeting_date',
        })
    assert db.session.get(User, uid).default_recording_sort == 'meeting_date'


def test_account_preferences_unknown_default_recording_sort_resets_it(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    user.default_recording_sort = 'meeting_date'
    db.session.commit()
    with _client_logged_in_as(user) as client:
        client.post('/account', data={
            'preferences_form': '1',
            'ui_language': 'en',
            'default_recording_sort': 'title',
        })
    assert db.session.get(User, uid).default_recording_sort is None


def test_account_preferences_without_the_field_keep_default_recording_sort(cleanup_users):
    # Other tabs submit the same form without this field and must not clear it.
    user = _mk_user(cleanup_users)
    uid = user.id
    user.default_recording_sort = 'meeting_date'
    db.session.commit()
    with _client_logged_in_as(user) as client:
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
    assert db.session.get(User, uid).default_recording_sort == 'meeting_date'


def test_account_preferences_persist_auto_translation_when_admin_allows(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    assert user.auto_translation is False
    with _auto_translation_admin(allow=True):
        with _client_logged_in_as(user) as client:
            client.post('/account', data={
                'preferences_form': '1',
                'ui_language': 'en',
                'auto_translation_shown': '1',
                'auto_translation': 'on',
            })
    assert db.session.get(User, uid).auto_translation is True


def test_account_preferences_refuse_auto_translation_when_admin_disables(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _auto_translation_admin(allow=False):
        with _client_logged_in_as(user) as client:
            client.post('/account', data={
                'preferences_form': '1',
                'ui_language': 'en',
                'auto_translation_shown': '1',
                'auto_translation': 'on',
            })
    assert db.session.get(User, uid).auto_translation is False


def test_account_preferences_without_auto_translation_section_keeps_value(cleanup_users):
    # The section disappears when the admin disables the feature; other form
    # submissions must not clear a preference saved while it was available.
    user = _mk_user(cleanup_users, auto_translation=True)
    uid = user.id
    with _client_logged_in_as(user) as client:
        client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
    assert db.session.get(User, uid).auto_translation is True


def test_account_page_shows_auto_translation_only_when_admin_allows(cleanup_users):
    user = _mk_user(cleanup_users)
    with _auto_translation_admin(allow=False):
        with _client_logged_in_as(user) as client:
            hidden = client.get('/account').get_data(as_text=True)
    assert 'name="auto_translation"' not in hidden
    assert 'Turned off by your administrator.' in hidden

    with _auto_translation_admin(allow=True):
        with _client_logged_in_as(user) as client:
            shown = client.get('/account').get_data(as_text=True)
    assert 'name="auto_translation"' in shown
    assert 'Auto-translate new recordings' in shown


def test_default_recording_sort_reaches_the_page_and_the_account_form(cleanup_users):
    import re
    user = _mk_user(cleanup_users)
    user.default_recording_sort = 'meeting_date'
    db.session.commit()
    with _client_logged_in_as(user) as client:
        index = client.get('/').get_data(as_text=True)
        account = client.get('/account').get_data(as_text=True)
    assert '"defaultRecordingSort": "meeting_date"' in index
    assert re.search(r'value="meeting_date"\s+checked', account)
    assert not re.search(r'value="created_at"\s+checked', account)


def test_default_recording_sort_defaults_to_date_added_for_existing_accounts(cleanup_users):
    import re
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        index = client.get('/').get_data(as_text=True)
        account = client.get('/account').get_data(as_text=True)
    assert '"defaultRecordingSort": "created_at"' in index
    assert re.search(r'value="created_at"\s+checked', account)


@pytest.mark.parametrize('ui_language, output_language, expected', [
    pytest.param('en', 'Spanish', 'Spanish', id='follows the output language'),
    pytest.param('es', None, 'Spanish', id='falls back to the interface language'),
    pytest.param('en', None, 'English', id='English for an English interface'),
])
def test_default_translation_language(cleanup_users, ui_language, output_language, expected):
    user = _mk_user(cleanup_users, ui_language=ui_language, output_language=output_language)
    with _client_logged_in_as(user) as client:
        index = client.get('/').get_data(as_text=True)
    assert f'"defaultTranslationLanguage": "{expected}"' in index


def test_account_prompts_branch_persists_summary_prompt(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/account', data={
            'summary_prompt': 'Summarize tightly.',
            'extract_events': 'on',
            'transcription_hotwords': 'Speakr',
        })
        assert resp.status_code == 302
        assert '#prompts' in resp.headers['Location']
    refreshed = db.session.get(User, uid)
    assert refreshed.summary_prompt == 'Summarize tightly.'
    assert refreshed.extract_events is True
    assert refreshed.transcription_hotwords == 'Speakr'


def test_transcript_rules_belong_to_one_account_and_only_an_explicit_clear_removes_them(cleanup_users):
    user = _mk_user(cleanup_users)
    other = _mk_user(cleanup_users, transcription_corrections='Kora => Different')
    value = 'Kora => Cora\r\nAcme => </textarea><b>Labs</b>'
    with _client_logged_in_as(user) as client:
        saved = client.post('/account', data={'summary_prompt': '', 'transcription_corrections': value})
        assert saved.status_code == 302 and saved.headers['Location'].endswith('#prompts')
        html = client.get('/account').get_data(as_text=True)
        assert 'Kora =&gt; Cora' in html and '&lt;/textarea&gt;&lt;b&gt;Labs' in html
        assert 'Kora =&gt; Different' not in html
        client.post('/account', data={'summary_prompt': 'An older client'})
        db.session.expire_all()
        assert user.transcription_corrections == value.replace('\r\n', '\n')
        client.post('/account', data={'summary_prompt': '', 'transcription_corrections': '   \n'})
        db.session.expire_all()
        assert user.transcription_corrections is None
        assert other.transcription_corrections == 'Kora => Different'


@pytest.mark.parametrize('value,detail,line', [
    ('one => 1\n\none => private', '3', 3),
    ('bad => ', '1', 1),
    ('x' * 8001, '8000', None),
])
def test_invalid_rules_reject_the_whole_form_in_the_account_language(cleanup_users, value, detail, line):
    user = _mk_user(cleanup_users, ui_language='zh', summary_prompt='keep', transcription_corrections='a => b')
    with _client_logged_in_as(user) as client:
        response = client.post('/account', data={
            'summary_prompt': 'changed', 'transcription_corrections': value,
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert response.status_code == 400
        message = response.get_json()['error']
        assert '纠正' in message and detail in message and 'private' not in message
        # The rule editor marks the row of the line.
        assert response.get_json()['field'] == 'transcription_corrections'
        assert response.get_json()['line'] == line
        db.session.expire_all()
        assert user.summary_prompt == 'keep'
        assert user.transcription_corrections == 'a => b'


def test_invalid_rules_of_a_plain_form_post_are_reported_in_red_on_the_tab_that_shows_messages(cleanup_users):
    """The fallback of the page script when its request fails: a form post
    without the header. The messages are shown on the Account tab only."""
    import re
    user = _mk_user(cleanup_users, transcription_corrections='a => b')
    with _client_logged_in_as(user) as client:
        response = client.post('/account', data={'summary_prompt': '', 'transcription_corrections': 'bad'})
        assert response.status_code == 302 and '#' not in response.headers['Location']
        html = client.get('/account').get_data(as_text=True)
        assert re.search(r'bg-\[var\(--bg-danger-light\)\][^>]*>\s*Check correction rule 1\.', html)
        db.session.expire_all()
        assert user.transcription_corrections == 'a => b'


def _corrections_off_in_env(monkeypatch):
    monkeypatch.setenv('TRANSCRIPT_CORRECTIONS', 'false')


def _corrections_off_saved(monkeypatch):
    from src.utils import system_settings
    system_settings.save('transcript_corrections', 'false')
    db.session.commit()


def test_the_correction_rules_are_on_the_account_page_by_default(cleanup_users, monkeypatch):
    from src.utils import system_settings
    monkeypatch.delenv('TRANSCRIPT_CORRECTIONS', raising=False)
    assert system_settings.setting('transcript_corrections').default is True
    assert system_settings.get('transcript_corrections') is True
    user = _mk_user(cleanup_users, transcription_corrections='Kora => Cora')
    with _client_logged_in_as(user) as client:
        html = client.get('/account').get_data(as_text=True)
    assert 'id="transcript-corrections"' in html and 'Kora =&gt; Cora' in html


@pytest.mark.parametrize('turn_off', [_corrections_off_in_env, _corrections_off_saved])
def test_with_the_admin_switch_off_the_rules_are_hidden_kept_and_not_written(cleanup_users, monkeypatch, turn_off):
    from src.utils import system_settings
    user = _mk_user(cleanup_users, transcription_corrections='Kora => Cora', summary_prompt='old')
    try:
        turn_off(monkeypatch)
        assert system_settings.get('transcript_corrections') is False
        with _client_logged_in_as(user) as client:
            html = client.get('/account').get_data(as_text=True)
            assert 'transcript-corrections' not in html and 'name="transcription_corrections"' not in html
            assert 'Kora =&gt; Cora' not in html
            # Neither a new list, an empty one nor an invalid one changes the saved rules,
            # and the other fields of the form are saved as usual.
            for value, prompt in (('Ann => Anne', 'one'), ('', 'two'), ('not a rule', 'three')):
                response = client.post('/account', data={'summary_prompt': prompt, 'transcription_corrections': value},
                                       headers={'X-Requested-With': 'XMLHttpRequest'})
                assert response.status_code == 200
                db.session.expire_all()
                assert user.transcription_corrections == 'Kora => Cora'
                assert user.summary_prompt == prompt
    finally:
        system_settings.save('transcript_corrections', None)
        db.session.commit()


def test_account_ajax_returns_json(cleanup_users):
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        resp = client.post('/account', data={'user_name': 'Ajax'},
                           headers={'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True


# ---------------------------------------------------------------------------
# Password change
# ---------------------------------------------------------------------------

def test_change_password_success(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    new_pw = "Brand-New-Pw9!"
    with _client_logged_in_as(user) as client:
        resp = client.post('/change_password', data={
            'current_password': GOOD_PW,
            'new_password': new_pw,
            'confirm_password': new_pw,
        })
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    assert auth_mod.bcrypt.check_password_hash(refreshed.password, new_pw)
    assert not auth_mod.bcrypt.check_password_hash(refreshed.password, GOOD_PW)


def test_change_password_wrong_current_rejected(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/change_password', data={
            'current_password': 'not-the-real-one',
            'new_password': "Another-Pw9!",
            'confirm_password': "Another-Pw9!",
        })
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    # Password unchanged.
    assert auth_mod.bcrypt.check_password_hash(refreshed.password, GOOD_PW)


@pytest.mark.parametrize('new_password, confirm_password', [
    pytest.param("Another-Pw9!", "Different-Pw9!", id='confirmation does not match'),
    pytest.param("weak", "weak", id='weak new password'),
])
def test_change_password_rejected(cleanup_users, new_password, confirm_password):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        client.post('/change_password', data={
            'current_password': GOOD_PW,
            'new_password': new_password,
            'confirm_password': confirm_password,
        })
    refreshed = db.session.get(User, uid)
    assert auth_mod.bcrypt.check_password_hash(refreshed.password, GOOD_PW)


def test_change_password_sso_only_user_redirected_to_reset(cleanup_users):
    # GHSA-x4q4-3ww4-h329: SSO-only (no local password) cannot set password here.
    user = _mk_user(cleanup_users, password=None, sso_subject="sub-" + uuid.uuid4().hex)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/change_password', data={
            'new_password': "Brand-New-Pw9!",
            'confirm_password': "Brand-New-Pw9!",
        })
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    assert refreshed.password is None  # no password was set


def test_change_password_requires_login():
    client = app.test_client()
    resp = client.post('/change_password', data={})
    assert resp.status_code in (302, 401)


# ---------------------------------------------------------------------------
# Registration gating
# ---------------------------------------------------------------------------

def test_register_blocked_when_disabled(cleanup_users):
    with _envset(ALLOW_REGISTRATION='false'):
        client = app.test_client()
        resp = client.get('/register')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_register_allowed_creates_user(cleanup_users):
    username = "reg_" + uuid.uuid4().hex[:10]
    email = uuid.uuid4().hex[:10] + "@example.com"
    cleanup_users["usernames"].add(username)
    cleanup_users["emails"].add(email)
    pw = "Reg1ster-Pw!"
    # Force verification off so the success branch redirects to login.
    with _envset(ALLOW_REGISTRATION='true'), \
            mock.patch.object(auth_mod, 'is_email_verification_enabled', return_value=False):
        client = app.test_client()
        resp = client.post('/register', data={
            'username': username,
            'email': email,
            'password': pw,
            'confirm_password': pw,
        })
        assert resp.status_code == 302
    created = User.query.filter_by(email=email).first()
    assert created is not None
    assert created.email_verified is True  # verification disabled → verified


@pytest.mark.parametrize('value,approved', [('true', False), ('false', True), (None, True)])
def test_register_stamps_approval_from_the_setting(cleanup_users, value, approved):
    # Approval required at registration: the new account starts pending.
    # Otherwise (off, or unset and so the default off) it starts approved.
    username = "reg_" + uuid.uuid4().hex[:10]
    email = uuid.uuid4().hex[:10] + "@example.com"
    cleanup_users["usernames"].add(username)
    cleanup_users["emails"].add(email)
    pw = "Reg1ster-Pw!"
    with _envset(ALLOW_REGISTRATION='true', REGISTRATION_REQUIRES_APPROVAL=value), \
            mock.patch.object(auth_mod, 'is_email_verification_enabled', return_value=False):
        client = app.test_client()
        resp = client.post('/register', data={
            'username': username,
            'email': email,
            'password': pw,
            'confirm_password': pw,
        })
        assert resp.status_code == 302
    created = User.query.filter_by(email=email).first()
    assert created is not None
    assert created.approved is approved


def test_register_blocked_by_disallowed_domain(cleanup_users):
    username = "reg_" + uuid.uuid4().hex[:10]
    email = uuid.uuid4().hex[:10] + "@evil.com"
    pw = "Reg1ster-Pw!"
    with _envset(ALLOW_REGISTRATION='true', REGISTRATION_ALLOWED_DOMAINS='example.com'), \
            mock.patch.object(auth_mod, 'is_email_verification_enabled', return_value=False):
        client = app.test_client()
        resp = client.post('/register', data={
            'username': username,
            'email': email,
            'password': pw,
            'confirm_password': pw,
        })
        assert resp.status_code == 200  # re-renders register with flash
    assert User.query.filter_by(email=email).first() is None


# The login page and the /register route must agree on every value (#479):
# true, 1 or yes in any case opens registration, unset defaults to open, and
# any other value ('false', 'on', '') closes it.
_REGISTRATION_VALUES = [
    ('true', True), ('True', True), ('TRUE', True), (None, True),
    ('yes', True), ('1', True),
    ('false', False), ('False', False), ('FALSE', False),
    ('on', False), ('', False),
]


@pytest.mark.parametrize('value,enabled', _REGISTRATION_VALUES)
def test_registration_enabled_helper(value, enabled):
    with _envset(ALLOW_REGISTRATION=value):
        assert auth_mod.registration_enabled() is enabled


@pytest.mark.parametrize('value,enabled', _REGISTRATION_VALUES)
def test_login_register_link_matches_register_route(value, enabled):
    with _envset(ALLOW_REGISTRATION=value):
        client = app.test_client()
        page = client.get('/login')
        assert page.status_code == 200
        link_shown = b'Create an account' in page.data
        assert link_shown is enabled
        assert (b'href="/register"' in page.data) is enabled
        # The link is shown exactly when the route it points to accepts.
        route = client.get('/register')
        assert (route.status_code == 200) is enabled


def test_is_registration_domain_allowed_helper(app_ctx):
    with _envset(REGISTRATION_ALLOWED_DOMAINS='example.com'):
        assert auth_mod.is_registration_domain_allowed('a@example.com') is True
        assert auth_mod.is_registration_domain_allowed('a@evil.com') is False
        assert auth_mod.is_registration_domain_allowed('') is False
        assert auth_mod.is_registration_domain_allowed('no-at-sign') is False
    with _envset(REGISTRATION_ALLOWED_DOMAINS=None):
        assert auth_mod.is_registration_domain_allowed('anyone@anywhere.com') is True


# ---------------------------------------------------------------------------
# SSO callback paths (OIDC client mocked)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _sso_on():
    with mock.patch.object(auth_mod, 'is_sso_enabled', return_value=True), \
            mock.patch.object(auth_mod, 'init_sso_client', return_value=mock.MagicMock()), \
            mock.patch.object(auth_mod, 'get_sso_config',
                              return_value={'provider_name': 'Keycloak', 'redirect_uri': 'https://app/cb'}):
        yield


def test_sso_callback_disabled_redirects_to_login():
    with mock.patch.object(auth_mod, 'is_sso_enabled', return_value=False):
        client = app.test_client()
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_sso_callback_success_logs_in_user(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    user = _mk_user(cleanup_users, password=None, sso_subject=sub)
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {'userinfo': {'sub': sub}}
    with _sso_on(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth), \
            mock.patch.object(auth_mod, 'create_or_update_sso_user', return_value=user):
        client = app.test_client()
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/login' not in resp.headers['Location']
        with client.session_transaction() as s:
            login_id = s.get('_user_id')
            assert login_id and login_id.split(':')[0] == str(user.id)
            assert login_id.split(':')[2].startswith('s')


def test_sso_login_rotates_session_id(cleanup_users):
    # Same rotation as the password login, and clearing the session must
    # not lose the remember/next values already taken out of it.
    sub = "sub-" + uuid.uuid4().hex
    user = _mk_user(cleanup_users, password=None, sso_subject=sub)
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {'userinfo': {'sub': sub}}
    with _sso_on(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth), \
            mock.patch.object(auth_mod, 'create_or_update_sso_user', return_value=user):
        client = app.test_client()
        with client.session_transaction() as s:
            s['fixated_marker'] = 'attacker-known'
            s['sso_remember'] = True
            s['sso_next'] = '/recordings'
        pre_login_cookie = _session_cookie_value(client)
        assert pre_login_cookie
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert resp.headers['Location'].endswith('/recordings')
        post_login_cookie = _session_cookie_value(client)
        assert post_login_cookie and post_login_cookie != pre_login_cookie
        remember_name = app.config.get('REMEMBER_COOKIE_NAME', 'remember_token')
        assert any(c.startswith(remember_name + "=")
                   and "Expires=Thu, 01 Jan 1970" not in c
                   for c in resp.headers.getlist("Set-Cookie"))
        with client.session_transaction() as s:
            login_id = s.get('_user_id')
            assert login_id and login_id.split(':')[0] == str(user.id)
            assert login_id.split(':')[2].startswith('s')
            assert 'fixated_marker' not in s


def test_sso_callback_token_error_redirects_to_login():
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.side_effect = Exception("boom")
    with _sso_on(), mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth):
        client = app.test_client()
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_sso_callback_missing_subject_redirects_to_login():
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {'userinfo': {}}  # no 'sub'
    with _sso_on(), mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth):
        client = app.test_client()
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_sso_callback_permission_error_redirects_to_login():
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {'userinfo': {'sub': 'sub-' + uuid.uuid4().hex}}
    with _sso_on(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth), \
            mock.patch.object(auth_mod, 'create_or_update_sso_user',
                              side_effect=PermissionError("domain not allowed")):
        client = app.test_client()
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_sso_callback_links_to_target_user(cleanup_users):
    target = _mk_user(cleanup_users)
    uid = target.id
    sub = "sub-" + uuid.uuid4().hex
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {'userinfo': {'sub': sub, 'name': 'Linked'}}
    with _sso_on(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth), \
            mock.patch.object(auth_mod, 'update_user_profile_from_claims'):
        client = app.test_client()
        with client.session_transaction() as s:
            s['_user_id'] = str(uid)
            s['_fresh'] = True
            s['sso_link_user_id'] = uid
        resp = client.get('/auth/sso/callback')
        assert resp.status_code == 302
        assert '/account' in resp.headers['Location']
    refreshed = db.session.get(User, uid)
    cleanup_users["subjects"].add(sub)
    assert refreshed.sso_subject == sub
    assert refreshed.sso_provider == 'Keycloak'


def test_sso_login_disabled_redirects():
    with mock.patch.object(auth_mod, 'is_sso_enabled', return_value=False):
        client = app.test_client()
        resp = client.get('/auth/sso/login')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']


def test_sso_login_does_not_store_unsafe_next(cleanup_users):
    # auth.py:249 open-redirect guard — a dangerous ?next must NOT be
    # persisted to session['sso_next'] (it would be honoured after the
    # IdP round-trip). Both an absolute and a scheme-relative target.
    oauth = mock.MagicMock()
    oauth.sso.authorize_redirect.return_value = redirect("https://idp.example/authorize")
    with _sso_on(), mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth):
        for evil in ('http://evil.com', '//evil.com'):
            client = app.test_client()
            resp = client.get('/auth/sso/login', query_string={'next': evil})
            assert resp.status_code == 200
            with client.session_transaction() as s:
                assert s.get('sso_next') != evil
                assert 'sso_next' not in s


def test_sso_login_stores_safe_next(cleanup_users):
    # The safe-path companion: a local relative target IS stored.
    oauth = mock.MagicMock()
    oauth.sso.authorize_redirect.return_value = redirect("https://idp.example/authorize")
    with _sso_on(), mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth):
        client = app.test_client()
        resp = client.get('/auth/sso/login', query_string={'next': '/recordings'})
        assert resp.status_code == 200
        with client.session_transaction() as s:
            assert s.get('sso_next') == '/recordings'


def test_sso_unlink_with_password(cleanup_users):
    user = _mk_user(cleanup_users, sso_subject="sub-" + uuid.uuid4().hex, sso_provider='Keycloak')
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/auth/sso/unlink')
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    assert refreshed.sso_subject is None


def test_sso_unlink_without_password_blocked(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    user = _mk_user(cleanup_users, password=None, sso_subject=sub)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/auth/sso/unlink')
        assert resp.status_code == 302
    refreshed = db.session.get(User, uid)
    assert refreshed.sso_subject == sub  # still linked


# ---------------------------------------------------------------------------
# JSON preference endpoints (login-required)
# ---------------------------------------------------------------------------

def test_update_auto_summarization_requires_login():
    client = app.test_client()
    resp = client.post('/api/user/auto-summarization', json={'enabled': False})
    assert resp.status_code in (302, 401)


def test_update_auto_summarization_persists(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/api/user/auto-summarization', json={'enabled': False})
        assert resp.status_code == 200
        assert resp.get_json()['auto_summarization'] is False
    assert db.session.get(User, uid).auto_summarization is False


def test_update_auto_speaker_labelling_invalid_threshold(cleanup_users):
    user = _mk_user(cleanup_users)
    with _client_logged_in_as(user) as client:
        resp = client.post('/api/user/auto-speaker-labelling',
                           json={'enabled': True, 'threshold': 'bogus'})
        assert resp.status_code == 400


def test_update_auto_speaker_labelling_persists(cleanup_users):
    user = _mk_user(cleanup_users)
    uid = user.id
    with _client_logged_in_as(user) as client:
        resp = client.post('/api/user/auto-speaker-labelling',
                           json={'enabled': True, 'threshold': 'high'})
        assert resp.status_code == 200
    refreshed = db.session.get(User, uid)
    assert refreshed.auto_speaker_labelling is True
    assert refreshed.auto_speaker_labelling_threshold == 'high'


# ---------------------------------------------------------------------------
# Registration-domain parsing edge cases (is_registration_domain_allowed)
# ---------------------------------------------------------------------------

def test_registration_domain_empty_env_allows_all(app_ctx):
    # auth.py:112-113 — REGISTRATION_ALLOWED_DOMAINS unset/empty ⇒ no
    # restriction ⇒ every domain is allowed.
    with _envset(REGISTRATION_ALLOWED_DOMAINS=''):
        assert auth_mod.is_registration_domain_allowed('a@anywhere.com') is True
        assert auth_mod.is_registration_domain_allowed('b@evil.example') is True


def test_registration_domain_whitespace_env_allows_all(app_ctx):
    # auth.py:112 — a whitespace-only value strips to nothing ⇒ still no
    # restriction. (The `or not domains_env.strip()` clause covers this.)
    with _envset(REGISTRATION_ALLOWED_DOMAINS='   '):
        assert auth_mod.is_registration_domain_allowed('a@anywhere.com') is True


def test_registration_domain_commas_only_allows_all(app_ctx):
    # auth.py:115-117 — a value with content but no real domains after the
    # comma split (so `allowed` is empty) ⇒ treated as no restriction ⇒ True.
    # This reaches line 117 specifically; `return True`->`return False` here
    # would wrongly reject every registration.
    with _envset(REGISTRATION_ALLOWED_DOMAINS=', ,'):
        assert auth_mod.is_registration_domain_allowed('a@anywhere.com') is True
        assert auth_mod.is_registration_domain_allowed('b@example.com') is True


def test_registration_domain_allowlist_in_and_out(app_ctx):
    # auth.py:119-124 — a real allowlist gates by domain: in-list True,
    # out-of-list False. Case-insensitive on both env and email side.
    with _envset(REGISTRATION_ALLOWED_DOMAINS='Example.com, corp.net'):
        assert auth_mod.is_registration_domain_allowed('user@example.com') is True
        assert auth_mod.is_registration_domain_allowed('user@CORP.NET') is True
        assert auth_mod.is_registration_domain_allowed('user@evil.com') is False


# ---------------------------------------------------------------------------
# SSO client initialization on the login route (auth.py:243-244)
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _sso_enabled_with_config():
    """SSO enabled + a usable config, WITHOUT patching the client helpers so
    each test controls get_sso_client / init_sso_client itself."""
    with mock.patch.object(auth_mod, 'is_sso_enabled', return_value=True), \
            mock.patch.object(auth_mod, 'get_sso_config',
                              return_value={'provider_name': 'Keycloak',
                                            'redirect_uri': 'https://app/cb'}):
        yield


def test_sso_login_uses_cached_client_without_reinit():
    # auth.py:243 — when get_sso_client() returns a client, the `or` must
    # short-circuit and init_sso_client must NOT be called. The `or`->`and`
    # mutation would call init_sso_client (and use ITS return value instead).
    oauth = mock.MagicMock()
    oauth.sso.authorize_redirect.return_value = redirect("https://idp.example/authorize")
    with _sso_enabled_with_config(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=oauth), \
            mock.patch.object(auth_mod, 'init_sso_client') as init_mock:
        client = app.test_client()
        resp = client.get('/auth/sso/login')
        assert resp.status_code == 200
        init_mock.assert_not_called()
        oauth.sso.authorize_redirect.assert_called_once()


def test_sso_login_inits_client_when_none_cached():
    # auth.py:243 — get_sso_client() None ⇒ init_sso_client IS invoked and its
    # client is used. Under `or`->`and`, `None and init_sso_client(...)`
    # short-circuits, init is never called, and the route bails to /login.
    oauth = mock.MagicMock()
    oauth.sso.authorize_redirect.return_value = redirect("https://idp.example/authorize")
    with _sso_enabled_with_config(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=None), \
            mock.patch.object(auth_mod, 'init_sso_client', return_value=oauth) as init_mock:
        client = app.test_client()
        resp = client.get('/auth/sso/login')
        assert resp.status_code == 200
        init_mock.assert_called_once()
        oauth.sso.authorize_redirect.assert_called_once()


def test_sso_login_bails_to_login_when_client_unavailable():
    # auth.py:244 — when neither a cached nor a freshly-initialized client is
    # available (both None), `if not oauth` must redirect to login. The
    # `if not oauth`->`if oauth` mutation would instead fall through and
    # dereference None (no 302-to-login).
    with _sso_enabled_with_config(), \
            mock.patch.object(auth_mod, 'get_sso_client', return_value=None), \
            mock.patch.object(auth_mod, 'init_sso_client', return_value=None):
        client = app.test_client()
        resp = client.get('/auth/sso/login')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']
