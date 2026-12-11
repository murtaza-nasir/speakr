"""The app must set baseline security headers itself, so deployments without
a hardening reverse proxy are still protected. Previously only X-Robots-Tag
was set, leaving direct/plain-proxy installs with no clickjacking, MIME-sniff,
or CSP defense.
"""

import os
import sys
import uuid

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


def test_permissions_policy_mic_follows_disable_browser_recording():
    # disable_browser_recording (DISABLE_BROWSER_RECORDING in .env) defaults
    # to false (the microphone is enabled by default), so Permissions-Policy
    # must allow the microphone unless the flag was explicitly set. The flag
    # is a hot setting read through src/utils/system_settings.py at every
    # request, so check the module attribute the same way the header is read.
    import src.app as app_module
    if not app_module.DISABLE_BROWSER_RECORDING:
        # The default: no DISABLE_BROWSER_RECORDING in the environment.
        assert app_module.DISABLE_BROWSER_RECORDING is False
        pp = _headers().get('Permissions-Policy', '')
        assert 'microphone=(self)' in pp
        assert 'microphone=()' not in pp
    else:
        pp = _headers().get('Permissions-Policy', '')
        assert 'microphone=()' in pp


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
    finally:
        with app.app_context():
            system_settings.save('disable_browser_recording', None)
            db.session.delete(db.session.get(User, admin_id))
            db.session.commit()
