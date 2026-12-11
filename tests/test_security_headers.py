"""The app must set baseline security headers itself, so deployments without
a hardening reverse proxy are still protected. Previously only X-Robots-Tag
was set, leaving direct/plain-proxy installs with no clickjacking, MIME-sniff,
or CSP defense.
"""

import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app


def _headers(path='/login', secure=False):
    client = app.test_client()
    env = {'HTTP_X_FORWARDED_PROTO': 'https'} if secure else {}
    return client.get(path, environ_overrides=env).headers


def test_clickjacking_and_mime_headers_present():
    h = _headers()
    assert h.get('X-Frame-Options') == 'SAMEORIGIN'
    assert h.get('X-Content-Type-Options') == 'nosniff'
    assert h.get('Referrer-Policy') == 'strict-origin-when-cross-origin'
    assert 'Permissions-Policy' in h


def test_csp_present_and_locks_dangerous_directives():
    csp = _headers().get('Content-Security-Policy', '')
    assert csp, 'CSP header missing'
    # These are the directives that add value even with the unavoidable
    # 'unsafe-inline'/'unsafe-eval' on scripts (Vue runtime compiler).
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp
    assert "frame-ancestors 'self'" in csp
    assert "default-src 'self'" in csp


def test_hsts_only_over_https():
    assert 'Strict-Transport-Security' not in _headers(secure=False)
    assert 'Strict-Transport-Security' in _headers(secure=True)


def test_permissions_policy_denies_geolocation():
    pp = _headers().get('Permissions-Policy', '')
    assert 'geolocation=()' in pp


@pytest.fixture
def browser_recording_unset(monkeypatch):
    """disable_browser_recording neither saved in System Settings nor set in
    the environment, as on a fresh install; a saved value is put back after."""
    from src.models import SystemSetting
    from src.utils import system_settings

    monkeypatch.delenv('DISABLE_BROWSER_RECORDING', raising=False)
    with app.app_context():
        row = SystemSetting.query.filter_by(key='disable_browser_recording').first()
        saved = row.value if row else None
        if saved is not None:
            system_settings.save('disable_browser_recording', None)
    yield
    if saved is not None:
        with app.app_context():
            system_settings.save('disable_browser_recording', saved)


def test_permissions_policy_allows_mic_and_screen_capture_by_default(browser_recording_unset):
    pp = _headers().get('Permissions-Policy', '')
    assert 'microphone=(self)' in pp
    assert 'display-capture=(self)' in pp
    assert 'geolocation=()' in pp


def test_permissions_policy_denies_mic_and_screen_capture_with_the_flag_on(browser_recording_unset, monkeypatch):
    monkeypatch.setenv('DISABLE_BROWSER_RECORDING', 'true')
    pp = _headers().get('Permissions-Policy', '')
    assert 'microphone=()' in pp
    assert 'display-capture=()' in pp
    assert 'microphone=(self)' not in pp
    assert 'display-capture=(self)' not in pp
    # The directives the app never uses stay denied.
    assert 'geolocation=()' in pp
    assert 'camera=()' in pp


def test_permissions_policy_mic_denied_when_the_hot_setting_is_saved(monkeypatch):
    # A value saved in System Settings applies at the next read, without a
    # restart: with the flag on, Permissions-Policy denies the microphone.
    from src.app import app, db
    from src.models import SystemSetting, User
    from src.utils import system_settings

    monkeypatch.delenv('DISABLE_BROWSER_RECORDING', raising=False)
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        admin = User(username=f'mic_{suffix}', email=f'mic_{suffix}@local.test', password='x', is_admin=True)
        db.session.add(admin)
        db.session.commit()
        admin_id = admin.id
    try:
        with app.app_context():
            SystemSetting.set_setting('disable_browser_recording', 'true', None, 'boolean')
        client = app.test_client()
        with client.session_transaction() as s:
            s['_user_id'] = str(admin_id)
            s['_fresh'] = True
        pp = client.get('/login').headers.get('Permissions-Policy', '')
        assert 'microphone=()' in pp
        assert 'microphone=(self)' not in pp
        assert 'display-capture=()' in pp
    finally:
        with app.app_context():
            system_settings.save('disable_browser_recording', None)
            db.session.delete(db.session.get(User, admin_id))
            db.session.commit()
