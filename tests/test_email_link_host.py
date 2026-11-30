"""Links in password-reset and verification mail (#436).

The host of the link came from the request, including X-Forwarded-Host, so a
person asking for somebody else's reset link could point it at their own site
and receive the token when the link was opened. With APP_BASE_URL set, the
links are built from that address whatever the request carries.
"""

import os
from unittest.mock import patch

import pytest

from src.app import app
from src.database import db
from src.models import User
from src.services import email as email_service

FORGED = {'Host': 'attacker.example', 'X-Forwarded-Host': 'attacker.example'}


@pytest.fixture
def user():
    with app.app_context():
        u = User(username=f'linkhost_{os.getpid()}', email=f'linkhost_{os.getpid()}@example.com', password='x')
        db.session.add(u)
        db.session.commit()
        uid = u.id
    yield uid
    with app.app_context():
        u = db.session.get(User, uid)
        if u:
            db.session.delete(u)
            db.session.commit()


def _send(sender, uid, base):
    sent = {}

    def capture(to, subject, html_body, text_body=None):
        sent['html'], sent['text'] = html_body, text_body
        return True

    env = {'APP_BASE_URL': base} if base else {}
    with patch.dict(os.environ, env), \
            patch.object(email_service, 'is_smtp_configured', return_value=True), \
            patch.object(email_service, 'is_email_verification_enabled', return_value=True), \
            patch.object(email_service, '_send_email', side_effect=capture), \
            app.test_request_context('/forgot-password', headers=FORGED):
        if not base:
            os.environ.pop('APP_BASE_URL', None)
        assert sender(db.session.get(User, uid))
    return sent


@pytest.mark.parametrize('sender', [email_service.send_password_reset_email,
                                    email_service.send_verification_email])
def test_links_use_app_base_url_not_request_host(user, sender):
    sent = _send(sender, user, 'https://speakr.example.com/')
    for body in (sent['html'], sent['text']):
        assert 'https://speakr.example.com/' in body
        assert 'attacker.example' not in body


@pytest.mark.parametrize('sender, column', [
    (email_service.send_password_reset_email, 'password_reset_token'),
    (email_service.send_verification_email, 'email_verification_token'),
])
def test_without_app_base_url_no_mail_is_sent(user, sender, column, caplog):
    """No link is ever built from the request's host (#743): without
    APP_BASE_URL the mail is not sent and no token is stored."""
    env = {k: v for k, v in os.environ.items() if k != 'APP_BASE_URL'}
    with patch.dict(os.environ, env, clear=True), \
            patch.object(email_service, 'is_smtp_configured', return_value=True), \
            patch.object(email_service, 'is_email_verification_enabled', return_value=True), \
            patch.object(email_service, '_send_email') as send, \
            app.test_request_context('/forgot-password', headers=FORGED):
        assert sender(db.session.get(User, user)) is False
        db.session.commit()
        assert getattr(db.session.get(User, user), column) is None
    assert not send.called
    assert 'APP_BASE_URL is not set' in caplog.text


def test_forgot_password_answers_the_same_without_app_base_url(user):
    """The page says the same whether or not the address has an account."""
    app.config['WTF_CSRF_ENABLED'] = False
    env = {k: v for k, v in os.environ.items() if k != 'APP_BASE_URL'}
    with app.app_context():
        address = db.session.get(User, user).email
    pages = []
    with patch.dict(os.environ, env, clear=True), \
            patch('src.api.auth.is_smtp_configured', return_value=True), \
            patch.object(email_service, 'is_smtp_configured', return_value=True), \
            patch.object(email_service, '_send_email') as send:
        for email in (address, 'nobody-743@example.com'):
            r = app.test_client().post('/forgot-password', data={'email': email}, headers=FORGED)
            assert r.status_code == 200
            pages.append(r.get_data(as_text=True).replace(email, 'EMAIL'))
    assert not send.called
    assert pages[0] == pages[1]


def _notices():
    from src.models import Notification
    return [(n.message_key, n.level) for n in Notification.query.filter_by(
        kind=email_service.KIND_APP_BASE_URL_MISSING, resolved_at=None, user_id=_admin_id())]


def _admin_id():
    return User.query.filter_by(username=f'linkhost_admin_{os.getpid()}').one().id


@pytest.fixture
def admin():
    with app.app_context():
        u = User(username=f'linkhost_admin_{os.getpid()}', email=f'linkhost_admin_{os.getpid()}@example.com',
                 password='x', is_admin=True)
        db.session.add(u)
        db.session.commit()
        uid = u.id
    yield uid
    with app.app_context():
        from src.models import Notification
        Notification.query.filter_by(user_id=uid).delete()
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


@pytest.mark.parametrize('required, key', [
    (False, 'notifications.appBaseUrlMissing'),
    (True, 'notifications.appBaseUrlMissingVerificationRequired'),
])
def test_startup_check_tells_the_admins(admin, caplog, required, key):
    env = {k: v for k, v in os.environ.items() if k != 'APP_BASE_URL'}
    with app.app_context(), patch.dict(os.environ, env, clear=True), \
            patch.object(email_service, 'is_smtp_configured', return_value=True), \
            patch.object(email_service, 'is_email_verification_required', return_value=required):
        assert email_service.check_account_mail_base_url() is True
        assert _notices() == [(key, 'error')]
    assert 'APP_BASE_URL is not set' in caplog.text
    assert ('new accounts cannot be verified' in caplog.text) is required

    # The next start with APP_BASE_URL set resolves the notice
    with app.app_context(), patch.dict(os.environ, {'APP_BASE_URL': 'https://speakr.example.com'}), \
            patch.object(email_service, 'is_smtp_configured', return_value=True):
        assert email_service.check_account_mail_base_url() is False
        assert _notices() == []


def test_startup_check_is_quiet_without_smtp(admin, caplog):
    env = {k: v for k, v in os.environ.items() if k != 'APP_BASE_URL'}
    with app.app_context(), patch.dict(os.environ, env, clear=True), \
            patch.object(email_service, 'is_smtp_configured', return_value=False):
        assert email_service.check_account_mail_base_url() is False
        assert _notices() == []
    assert 'APP_BASE_URL is not set' not in caplog.text


def test_the_notices_are_in_every_language():
    import json
    import glob
    for path in glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                       'static', 'locales', '*.json')):
        with open(path, encoding='utf-8') as f:
            notifications = json.load(f)['notifications']
        for key in ('appBaseUrlMissing', 'appBaseUrlMissingVerificationRequired'):
            assert notifications.get(key), (path, key)
