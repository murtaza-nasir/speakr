"""How far a sign-out reaches: this browser only, or every browser of the account.

session_policy.signs_out_everywhere decides, from the system setting
sign_out_everywhere (SIGN_OUT_EVERYWHERE) and the user's own switch
(User.sign_out_everywhere, NULL while never changed):

* default_on (the default): on until the user turns it off;
* default_off: off until the user turns it on;
* always: on for every account, whatever the user stored before.

The switch is saved through POST /account and only by a browser session.
"""

import itertools
import re
import types

import pytest

from tests.audit_log_support import (  # noqa: E402
    PASSWORD, anonymous_client, api_token, app, audit, bearer, client_for, db, make_user, max_id,
    names, remove_users, reset_audit_settings, rows_after, unfreeze_hot_settings,
)
from src.api import auth as auth_mod  # noqa: E402
from src.services import session_policy  # noqa: E402
from src.utils import system_settings  # noqa: E402

KEY = 'sign_out_everywhere'
ENV = 'SIGN_OUT_EVERYWHERE'
MODES = ('default_off', 'default_on', 'always')

pytestmark = pytest.mark.usefixtures('disable_csrf')


def _mode(value):
    system_settings.save(KEY, value)


@pytest.fixture
def created(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    with app.app_context():
        users = []
        _mode(None)
        yield users
        db.session.rollback()
        _mode(None)
        reset_audit_settings()
        remove_users(users)


def _user(created, **fields):
    return make_user(created, prefix='soe', **fields)


def _forget_user():
    """Flask-Login keeps the user on g, which the app context of the test shares."""
    from flask import g
    g.pop('_login_user', None)


def _get(client, path='/api/recordings'):
    _forget_user()
    return client.get(path).status_code


def _signed_in(user):
    """A browser that signed in through the form with "Remember me"."""
    _forget_user()
    client = anonymous_client()
    resp = client.post('/login', data={'email': user.email, 'password': PASSWORD, 'remember': 'y'})
    assert resp.status_code == 302, resp.data
    assert client.get_cookie('remember_token') is not None
    return client


def _cookie_value(client, name):
    cookie = client.get_cookie(name)
    return cookie.value if cookie is not None else None


def _replay(name, value):
    """A fresh browser that carries only the one captured cookie."""
    client = anonymous_client()
    client.set_cookie(name, value)
    return client


def _sign_out(client):
    _forget_user()
    resp = client.post('/logout')
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/login')


def _set(client, value):
    _forget_user()
    return client.post('/account', data={KEY: value})


# --- the decision -------------------------------------------------------------

@pytest.mark.parametrize('mode, chosen, expected', [
    ('default_off', None, False), ('default_off', False, False), ('default_off', True, True),
    ('default_on', None, True), ('default_on', False, False), ('default_on', True, True),
    ('always', None, True), ('always', False, True), ('always', True, True),
])
def test_the_decision_for_every_setting_and_choice(created, mode, chosen, expected):
    _mode(mode)
    assert session_policy.signs_out_everywhere(types.SimpleNamespace(sign_out_everywhere=chosen)) is expected
    assert session_policy.sign_out_everywhere_forced() is (mode == 'always')


def test_without_a_setting_an_existing_account_follows_the_default_on(created):
    user = _user(created)
    assert user.sign_out_everywhere is None
    assert system_settings.get(KEY) == 'default_on'
    assert session_policy.signs_out_everywhere(user) is True


def test_the_environment_variable(created, monkeypatch):
    user = _user(created)
    monkeypatch.setenv(ENV, ' Always ')
    assert session_policy.signs_out_everywhere(user) is True
    monkeypatch.setenv(ENV, 'default_on')
    assert session_policy.signs_out_everywhere(user) is True
    monkeypatch.setenv(ENV, 'sometimes')
    assert system_settings.get(KEY) == 'default_on'
    assert session_policy.signs_out_everywhere(user) is True
    # A saved value wins over .env
    monkeypatch.setenv(ENV, 'always')
    _mode('default_off')
    assert session_policy.signs_out_everywhere(user) is False


def test_an_account_without_a_choice_follows_a_changed_setting(created):
    follows, chose_off = _user(created), _user(created, sign_out_everywhere=False)
    for mode, expected in (('default_on', True), ('default_off', False), ('always', True), ('default_off', False)):
        _mode(mode)
        assert session_policy.signs_out_everywhere(follows) is expected
        assert session_policy.signs_out_everywhere(chose_off) is (mode == 'always')
    assert follows.sign_out_everywhere is None and chose_off.sign_out_everywhere is False


# --- the sign-out ---------------------------------------------------------------

@pytest.mark.parametrize('mode, chosen', list(itertools.product(MODES, (None, False, True))))
def test_a_sign_out_reaches_as_far_as_decided(created, mode, chosen):
    _mode(mode)
    user = _user(created, sign_out_everywhere=chosen)
    version = user.session_version
    everywhere = session_policy.signs_out_everywhere(user)
    here, other = _signed_in(user), _signed_in(user)
    assert _get(here) == _get(other) == 200

    _sign_out(here)

    # This browser is signed out in every mode, its remember-me cookie included.
    assert here.get_cookie('remember_token') is None
    assert _get(here) == 401
    assert _get(here, '/account') == 302
    # The other one only when the sign-out reaches everywhere.
    assert _get(other) == (401 if everywhere else 200)
    db.session.expire_all()
    assert (user.session_version or 0) == (version or 0) + (1 if everywhere else 0)


def test_signing_in_again_after_a_sign_out_everywhere(created):
    user = _user(created, sign_out_everywhere=True)
    here, other = _signed_in(user), _signed_in(user)
    _sign_out(here)
    assert _get(other) == 401
    assert _get(_signed_in(user)) == 200
    assert _get(other) == 401


def test_the_shipped_default_ends_the_sessions_of_a_fresh_account_everywhere(created):
    from src.models import SystemSetting
    SystemSetting.query.filter_by(key=KEY).delete()
    db.session.commit()
    user = _user(created)
    assert user.sign_out_everywhere is None
    assert system_settings.get(KEY) == 'default_on'
    assert system_settings.source(KEY) == 'default'
    version = user.session_version or 0
    session_name = app.config.get('SESSION_COOKIE_NAME', 'session')
    remember_name = app.config.get('REMEMBER_COOKIE_NAME', 'remember_token')
    here, other = _signed_in(user), _signed_in(user)
    copied_session = _cookie_value(here, session_name)
    copied_remember = _cookie_value(here, remember_name)
    assert copied_session and copied_remember
    # Both copied cookies work before the sign-out.
    assert _get(_replay(session_name, copied_session)) == 200
    assert _get(_replay(remember_name, copied_remember)) == 200
    assert _get(here) == _get(other) == 200

    _sign_out(here)

    # The browser that signed out is signed out.
    assert here.get_cookie('remember_token') is None
    assert _get(here) == 401
    assert _get(here, '/account') == 302
    # So is the other browser of the account.
    assert _get(other) == 401
    # Neither a copied session cookie nor a copied remember-me cookie is accepted.
    replayed = _replay(session_name, copied_session)
    assert _get(replayed) == 401
    assert _get(replayed, '/account') == 302
    replayed = _replay(remember_name, copied_remember)
    assert _get(replayed) == 401
    assert _get(replayed, '/account') == 302
    db.session.expire_all()
    assert (user.session_version or 0) == version + 1


def test_turning_the_switch_off_under_the_default_keeps_other_browsers_signed_in(created):
    user = _user(created)
    assert system_settings.get(KEY) == 'default_on'
    here, other = _signed_in(user), _signed_in(user)
    assert _set(here, 'false').status_code == 200
    db.session.expire_all()
    assert user.sign_out_everywhere is False
    version = user.session_version or 0
    assert _get(here) == _get(other) == 200

    _sign_out(here)

    assert here.get_cookie('remember_token') is None
    assert _get(here) == 401
    assert _get(other) == 200
    db.session.expire_all()
    assert (user.session_version or 0) == version


@pytest.mark.parametrize('fields', [
    {'sso_provider': 'Test', 'sso_subject': 'soe-subject', 'password': None},
    {'ldap_id': 'soe-ldap-id', 'password': None},
])
@pytest.mark.parametrize('chosen', [True, False])
def test_accounts_of_sso_and_ldap_are_treated_alike(created, fields, chosen):
    user = _user(created, sign_out_everywhere=chosen, **fields)
    here, other = client_for(user), client_for(user)
    _sign_out(here)
    assert _get(here) == 401
    assert _get(other) == (401 if chosen else 200)


def test_an_anonymous_sign_out_changes_no_account(created):
    _mode('always')
    user = _user(created)
    version = user.session_version
    signed_in = client_for(user)
    _sign_out(anonymous_client())
    db.session.expire_all()
    assert user.session_version == version
    assert _get(signed_in) == 200


def test_api_tokens_stay_valid(created):
    _mode('always')
    user = _user(created)
    plain, _token_id = api_token(user)
    _sign_out(client_for(user))
    _forget_user()
    assert anonymous_client().get('/api/recordings', headers=bearer(plain)).status_code == 200


@pytest.mark.parametrize('scopes', [None, '["read"]', '["account"]'])
@pytest.mark.parametrize('mode, chosen', [('default_off', True), ('always', None)])
def test_a_request_with_an_api_token_ends_no_browser_session(created, mode, chosen, scopes):
    _mode(mode)
    user = _user(created, sign_out_everywhere=chosen)
    version = user.session_version
    browser = _signed_in(user)
    plain, _token_id = api_token(user, scopes=scopes)
    _forget_user()
    anonymous_client().post('/logout', headers=bearer(plain))
    db.session.expire_all()
    assert user.session_version == version
    assert _get(browser) == 200
    # The same account, signed out from the browser
    other = _signed_in(user)
    _sign_out(browser)
    assert _get(other) == 401


def test_a_browser_with_only_its_remember_me_cookie_signs_out_everywhere(created):
    user = _user(created, sign_out_everywhere=True)
    here, other = _signed_in(user), _signed_in(user)
    here.delete_cookie(app.config.get('SESSION_COOKIE_NAME', 'session'))
    _sign_out(here)
    assert _get(other) == 401


def test_this_browser_is_signed_out_when_the_decision_fails(created, monkeypatch):
    user = _user(created)
    here = _signed_in(user)

    def broken(_user):
        raise RuntimeError('no settings')
    monkeypatch.setattr(auth_mod, 'signs_out_everywhere', broken)
    _sign_out(here)
    assert _get(here) == 401


@pytest.mark.parametrize('mode, chosen, everywhere', [
    ('default_off', None, False), ('default_off', True, True), ('default_on', False, False), ('always', False, True)])
def test_a_sign_out_from_a_page_with_an_expired_token(created, mode, chosen, everywhere):
    _mode(mode)
    user = _user(created, sign_out_everywhere=chosen)
    here, other = _signed_in(user), _signed_in(user)
    resp = _expired_sign_out(here, 'http://localhost')
    assert resp.status_code == 302 and resp.headers['Location'].endswith('/login')
    assert here.get_cookie('remember_token') is None
    assert _get(here) == 401
    assert _get(other) == (401 if everywhere else 200)


def _expired_sign_out(client, origin):
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        _forget_user()
        return client.post('/logout', headers={'Origin': origin, 'Accept': 'text/html'},
                           content_type='application/x-www-form-urlencoded')
    finally:
        app.config['WTF_CSRF_ENABLED'] = False


@pytest.mark.parametrize('origin', ['https://attacker.example', 'null'])
def test_another_site_cannot_end_the_sessions(created, origin):
    _mode('always')
    user = _user(created)
    here, other = _signed_in(user), _signed_in(user)
    assert _expired_sign_out(here, origin).status_code == 400
    assert _get(here) == _get(other) == 200


def test_a_sign_out_with_an_expired_token_ends_the_sessions_of_its_own_account_only(created):
    _mode('always')
    user, somebody = _user(created), _user(created)
    here, other, stranger = _signed_in(user), _signed_in(user), _signed_in(somebody)
    assert _expired_sign_out(here, 'http://localhost').status_code == 302
    assert _get(other) == 401
    assert _get(stranger) == 200


# --- the switch -------------------------------------------------------------------

def test_the_switch_is_saved_and_recorded(created):
    user = _user(created, name='Before')
    client = client_for(user)
    start = max_id()
    for value, stored in (('true', True), ('true', True), ('false', False)):
        resp = _set(client, value)
        assert resp.status_code == 200 and resp.get_json() == {'success': True, KEY: stored}
        db.session.expire_all()
        assert user.sign_out_everywhere is stored
    assert user.name == 'Before', 'the switch is saved by itself'
    rows = rows_after(start, 'auth.sign_out_everywhere.changed')
    # Saving the value it has already is not a change
    assert [r.details for r in rows] == [{'enabled': True}, {'enabled': False}]
    assert {r.actor_user_id for r in rows} == {user.id}


def test_the_other_forms_of_the_account_page_leave_the_choice_alone(created):
    user = _user(created, sign_out_everywhere=True)
    client = client_for(user)
    _forget_user()
    assert client.post('/account', data={'user_name': 'New'}).status_code == 302
    db.session.expire_all()
    assert user.name == 'New' and user.sign_out_everywhere is True


def test_a_value_that_is_not_a_switch_is_refused(created):
    user = _user(created)
    resp = _set(client_for(user), 'maybe')
    assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_boolean_value'
    db.session.expire_all()
    assert user.sign_out_everywhere is None


def test_a_choice_is_refused_and_the_stored_one_kept_while_it_is_on_for_everyone(created):
    user = _user(created, sign_out_everywhere=False)
    client = client_for(user)
    _mode('always')
    start = max_id()
    resp = _set(client, 'true')
    assert resp.status_code == 403 and resp.get_json()['code'] == 'sign_out_everywhere_managed'
    db.session.expire_all()
    assert user.sign_out_everywhere is False
    assert 'auth.sign_out_everywhere.changed' not in names(rows_after(start))
    _mode('default_on')
    assert session_policy.signs_out_everywhere(user) is False


def test_an_api_token_cannot_change_the_switch(created):
    user = _user(created)
    plain, _token_id = api_token(user)
    _forget_user()
    resp = anonymous_client().post('/account', data={KEY: 'true'}, headers=bearer(plain))
    assert resp.status_code == 403 and resp.get_json()['code'] == 'browser_session_required'
    db.session.expire_all()
    assert user.sign_out_everywhere is None


@pytest.mark.parametrize('fields', [{}, {'sso_provider': 'Test', 'sso_subject': 'soe-page', 'password': None},
                                    {'ldap_id': 'soe-page', 'password': None}])
@pytest.mark.parametrize('mode, chosen', [('default_off', None), ('default_off', True), ('default_on', None),
                                          ('default_on', False), ('always', False)])
def test_the_account_page_shows_what_applies(created, mode, chosen, fields):
    _mode(mode)
    user = _user(created, sign_out_everywhere=chosen, **fields)
    _forget_user()
    page = client_for(user).get('/account').get_data(as_text=True)
    [switch] = re.findall(r'<input[^>]*id="signOutEverywhereToggle"[^>]*>', page)
    assert (' checked' in switch) is session_policy.signs_out_everywhere(user)
    assert (' disabled' in switch) is (mode == 'always')
    assert ('data-i18n="account.signOutEverywhereManaged"' in page) is (mode == 'always')


# --- the setting --------------------------------------------------------------------

def test_an_administrator_saves_the_setting(created):
    admin = client_for(_user(created, is_admin=True))
    start = max_id()
    _forget_user()
    resp = admin.post('/admin/settings', json={'key': KEY, 'value': 'Always'})
    assert resp.status_code == 200, resp.get_json()
    assert system_settings.get(KEY) == 'always'
    row = next(r for r in admin.get('/admin/settings').get_json() if r['key'] == KEY)
    assert row['value'] == 'always'
    [event] = rows_after(start, 'admin.setting.changed')
    assert event.details['key'] == KEY and event.details['new'] == 'always'
    resp = admin.post('/admin/settings', json={'key': KEY, 'value': 'sometimes'})
    assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_sign_out_everywhere'
    assert 'default_off, default_on, always' in resp.get_json()['error']
    _forget_user()
    other = client_for(_user(created))
    assert other.post('/admin/settings', json={'key': KEY, 'value': 'default_off'}).status_code == 403
    assert system_settings.get(KEY) == 'always'
