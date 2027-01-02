"""Tests for the Android /api/v1 parity endpoints."""

import json
import struct
import pytest
from src.app import app as flask_app, bcrypt
from src.database import db
from src.models import Recording, User



@pytest.fixture(autouse=True)
def _restore_parity_system_settings():
    from src.models import SystemSetting
    keys = ('enable_attachments', 'enable_internal_sharing', 'registration_requires_approval')
    with flask_app.app_context():
        prev = {k: SystemSetting.get_setting(k) for k in keys}
    try:
        yield
    finally:
        with flask_app.app_context():
            for k, v in prev.items():
                if v is None:
                    row = SystemSetting.query.filter_by(key=k).first()
                    if row:
                        db.session.delete(row)
                else:
                    SystemSetting.set_setting(k, v)
            db.session.commit()

@pytest.fixture
def client():
    flask_app.config['TESTING'] = True
    with flask_app.test_client() as c:
        yield c


@pytest.fixture
def native_sso_accounts():
    """Ids of accounts made by a native SSO binding test; tokens and users go afterwards."""
    from src.models import APIToken
    ids = []
    yield ids
    with flask_app.app_context():
        db.session.rollback()
        for uid in ids:
            APIToken.query.filter_by(user_id=uid).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def test_native_auth_config_is_public(client):
    resp = client.get('/api/v1/auth/native-config')
    assert resp.status_code == 200
    data = resp.get_json()
    assert 'password_login' in data
    assert 'sso_enabled' in data
    assert 'sso_token_exchange' in data


def test_a_login_with_a_nul_character_is_an_unknown_account(client):
    # PostgreSQL refuses a query with a NUL character: the sign-in answers 401, not 500
    for login in ('a\x00b', 'a\x00b@example.com'):
        answer = client.post('/api/v1/auth/login', json={'username': login, 'password': 'wrong'})
        assert answer.status_code == 401 and answer.get_json()['code'] == 'invalid_credentials'


def test_native_password_login_mints_bearer_token(client):
    with flask_app.app_context():
        u = User(
            username='androidtester',
            email='androidtester@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()

    bad = client.post('/api/v1/auth/login', json={'username': 'androidtester', 'password': 'wrong'})
    assert bad.status_code == 401

    ok = client.post('/api/v1/auth/login', json={
        'username': 'androidtester',
        'password': 'fixture-value-not-a-credential',
        'token_name': 'Speakr Android Test',
    })
    assert ok.status_code == 201
    data = ok.get_json()
    token = data['token']
    assert token

    me = client.get('/api/v1/users/me', headers={'Authorization': f'Bearer {token}'})
    assert me.status_code == 200
    assert me.get_json()['username'] == 'androidtester'

    caps = client.get('/api/v1/capabilities', headers={'Authorization': f'Bearer {token}'})
    assert caps.status_code == 200
    assert caps.get_json()['features']['native_auth'] is True


def _native_login_user(username, approved=True):
    with flask_app.app_context():
        u = User(
            username=username,
            email=f'{username}@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=approved,
        )
        db.session.add(u)
        db.session.commit()
        return u.id


def _minted_token(token_id):
    from src.models import APIToken
    with flask_app.app_context():
        tok = db.session.get(APIToken, token_id)
        return {'created_at': tok.created_at, 'expires_at': tok.expires_at, 'scopes': tok.scope_list}


def test_native_login_defaults_are_unchanged(client):
    """A client that sends neither scopes nor an expiry (the Android app of
    v0.12.6) gets a full token without expiry, as before."""
    _native_login_user('natdef1')
    for body in ({}, {'expires_in_days': 0}):
        ok = client.post('/api/v1/auth/login', json=dict(
            body, username='natdef1', password='fixture-value-not-a-credential', token_name='Native Default Test'))
        assert ok.status_code == 201, ok.get_json()
        answer = ok.get_json()
        assert answer['expires_at'] is None and answer['scopes'] == ['full']
        minted = _minted_token(answer['token_id'])
        assert minted['expires_at'] is None and minted['scopes'] == ['full']
        headers = {'Authorization': f"Bearer {answer['token']}"}
        assert client.get('/api/v1/users/me', headers=headers).status_code == 200


def test_native_login_refuses_a_pending_approval_account(client, monkeypatch):
    """With REGISTRATION_REQUIRES_APPROVAL on, an unapproved account gets
    403 pending_approval and no token is minted; an approved one signs in."""
    from src.models import APIToken
    from src.utils import system_settings
    monkeypatch.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    with flask_app.app_context():
        # No saved value, so the .env value applies; the autouse fixture
        # above puts the saved row back afterwards.
        system_settings.save('registration_requires_approval', None)
        pending_id = _native_login_user('natpending1', approved=False)
        approved_id = _native_login_user('natapproved1', approved=True)
        assert APIToken.query.filter_by(user_id=pending_id).count() == 0

    resp = client.post('/api/v1/auth/login', json={
        'username': 'natpending1', 'password': 'fixture-value-not-a-credential',
    })
    assert resp.status_code == 403, resp.get_json()
    assert resp.get_json()['code'] == 'pending_approval'
    assert 'token' not in resp.get_json()
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=pending_id).count() == 0

    ok = client.post('/api/v1/auth/login', json={
        'username': 'natapproved1', 'password': 'fixture-value-not-a-credential',
    })
    assert ok.status_code == 201, ok.get_json()
    assert ok.get_json()['token']
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=approved_id).count() == 1


def test_native_sso_exchange_refuses_a_pending_approval_account(client, monkeypatch):
    """A native SSO code issued for an account that is pending approval is
    refused at exchange (403 pending_approval) and mints no token."""
    import base64
    import hashlib
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    from src.utils import system_settings
    monkeypatch.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    verifier = 'f' * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr:/oauth2redirect'
    with flask_app.app_context():
        system_settings.save('registration_requires_approval', None)
        user_id = _native_login_user('natssopend1', approved=False)
        code = issue_native_sso_code(user_id, challenge, redirect_uri)
        assert APIToken.query.filter_by(user_id=user_id).count() == 0

    resp = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
    })
    assert resp.status_code == 403, resp.get_json()
    assert resp.get_json()['code'] == 'pending_approval'
    assert 'token' not in resp.get_json()
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=user_id).count() == 0


def test_native_login_honors_requested_scopes(client):
    user_id = _native_login_user('natread1')
    with flask_app.app_context():
        rec = Recording(
            user_id=user_id,
            title='Native Scoped Recording',
            audio_path='native-scoped.mp3',
            status='completed',
        )
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id

    ok = client.post('/api/v1/auth/login', json={
        'username': 'natread1', 'password': 'fixture-value-not-a-credential', 'scopes': ['read'],
    })
    assert ok.status_code == 201, ok.get_json()
    assert ok.get_json()['scopes'] == ['read']
    assert _minted_token(ok.get_json()['token_id'])['scopes'] == ['read']
    headers = {'Authorization': f"Bearer {ok.get_json()['token']}"}
    assert client.get('/api/v1/users/me', headers=headers).status_code == 200

    put = client.put(
        f'/api/v1/recordings/{rec_id}/transcript',
        headers=headers,
        json={'segments': [{'speaker': 'Speaker 1', 'text': 'Nope', 'start': 0.0, 'end': 1.0}]},
    )
    assert put.status_code == 403
    assert put.get_json()['code'] == 'insufficient_scope'


def test_native_login_honors_requested_expiry_and_refuses_invalid_options(client):
    from datetime import timedelta
    from src.models import APIToken
    user_id = _native_login_user('natopt1')
    ok = client.post('/api/v1/auth/login', json={
        'username': 'natopt1', 'password': 'fixture-value-not-a-credential', 'expires_in_days': 30,
    })
    assert ok.status_code == 201, ok.get_json()
    assert ok.get_json()['expires_at'] is not None
    minted = _minted_token(ok.get_json()['token_id'])
    assert timedelta(days=29) < minted['expires_at'] - minted['created_at'] < timedelta(days=31)

    full = client.post('/api/v1/auth/login', json={
        'username': 'natopt1', 'password': 'fixture-value-not-a-credential', 'scopes': ['full'],
    })
    assert full.status_code == 201, full.get_json()
    assert _minted_token(full.get_json()['token_id'])['scopes'] == ['full']

    with flask_app.app_context():
        before = APIToken.query.filter_by(user_id=user_id).count()
    for body, status, code in (
        ({'expires_in_days': 36501}, 400, 'invalid_expires_in_days'),
        ({'expires_in_days': 10 ** 12}, 400, 'invalid_expires_in_days'),
        ({'expires_in_days': -1}, 400, 'invalid_expires_in_days'),
        ({'expires_in_days': True}, 400, 'invalid_expires_in_days'),
        ({'expires_in_days': '30'}, 400, 'invalid_expires_in_days'),
        ({'scopes': []}, 400, 'invalid_parameter'),
        ({'scopes': ['bogus']}, 400, 'invalid_parameter'),
        ({'scopes': 'read'}, 400, 'invalid_parameter'),
        ({'scopes': ['full', 'read']}, 400, 'invalid_parameter'),
        # The voice scope is given in Account settings only (#705).
        ({'scopes': ['read', 'voice']}, 403, 'voice_scope_session_only'),
    ):
        resp = client.post('/api/v1/auth/login', json=dict(
            body, username='natopt1', password='fixture-value-not-a-credential'))
        assert resp.status_code == status, (body, resp.get_json())
        assert resp.get_json()['code'] == code, (body, resp.get_json())
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=user_id).count() == before


def test_native_sso_exchange_defaults_and_options(client):
    import base64
    import hashlib
    from datetime import timedelta

    from src.api.api_v1_parity import issue_native_sso_code

    user_id = _native_login_user('natssodef')
    verifier = 'c' * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr:/oauth2redirect'
    with flask_app.app_context():
        code = issue_native_sso_code(user_id, challenge, redirect_uri)
        code2 = issue_native_sso_code(user_id, challenge, redirect_uri)

    # An invalid scope list is refused before the single-use code is consumed.
    bad = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
        'scopes': ['bogus'],
    })
    assert bad.status_code == 400

    # What the Android app of v0.12.6 sends: a full token without expiry.
    ok = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
    })
    assert ok.status_code == 201, ok.get_json()
    assert ok.get_json()['expires_at'] is None and ok.get_json()['scopes'] == ['full']
    minted = _minted_token(ok.get_json()['token_id'])
    assert minted['expires_at'] is None and minted['scopes'] == ['full']

    limited = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code2, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
        'scopes': ['read', 'upload'], 'expires_in_days': 30,
    })
    assert limited.status_code == 201, limited.get_json()
    minted = _minted_token(limited.get_json()['token_id'])
    assert minted['scopes'] == ['read', 'upload']
    assert timedelta(days=29) < minted['expires_at'] - minted['created_at'] < timedelta(days=31)


def test_native_login_refuses_non_string_identity_and_token_name(client):
    from src.models import APIToken
    user_id = _native_login_user('nattypes1')
    with flask_app.app_context():
        before = APIToken.query.filter_by(user_id=user_id).count()
    cases = [
        ({'username': 5, 'password': 'fixture-value-not-a-credential'}, 'username'),
        ({'username': ['nattypes1'], 'password': 'fixture-value-not-a-credential'}, 'username'),
        ({'email': {'x': 1}, 'password': 'fixture-value-not-a-credential'}, 'email'),
        ({'username': 'nattypes1', 'email': ['x'], 'password': 'fixture-value-not-a-credential'}, 'email'),
        ({'username': 'nattypes1', 'password': 'fixture-value-not-a-credential', 'token_name': 5}, 'token_name'),
        ({'username': 'nattypes1', 'password': 'fixture-value-not-a-credential', 'token_name': ['Android']}, 'token_name'),
        ({'username': 'nattypes1', 'password': 'fixture-value-not-a-credential', 'token_name': {'name': 'Android'}}, 'token_name'),
    ]
    for body, field in cases:
        resp = client.post('/api/v1/auth/login', json=body)
        assert resp.status_code == 400, (body, resp.get_json())
        assert resp.get_json()['code'] == 'field_must_be_string', (body, resp.get_json())
        assert field in resp.get_json()['error'], (body, resp.get_json())
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=user_id).count() == before

    ok = client.post('/api/v1/auth/login', json={
        'email': 'nattypes1@example.com',
        'password': 'fixture-value-not-a-credential',
        'token_name': '  Email Login  ',
    })
    assert ok.status_code == 201, ok.get_json()
    with flask_app.app_context():
        token = db.session.get(APIToken, ok.get_json()['token_id'])
        assert token.name == 'Email Login'
        assert APIToken.query.filter_by(user_id=user_id).count() == before + 1


def test_native_login_null_token_name_uses_default(client):
    from src.models import APIToken
    user_id = _native_login_user('natnull1')
    ok = client.post('/api/v1/auth/login', json={
        'username': 'natnull1',
        'password': 'fixture-value-not-a-credential',
        'token_name': None,
    })
    assert ok.status_code == 201, ok.get_json()
    with flask_app.app_context():
        token = db.session.get(APIToken, ok.get_json()['token_id'])
        assert token.name == 'Speakr Android'
        assert token.user_id == user_id


def test_native_sso_exchange_null_token_name_uses_default(client):
    import base64
    import hashlib
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken

    user_id = _native_login_user('natssunull1')
    verifier = 'e' * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr:/oauth2redirect'
    with flask_app.app_context():
        code = issue_native_sso_code(user_id, challenge, redirect_uri)

    ok = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
        'token_name': None,
    })
    assert ok.status_code == 201, ok.get_json()
    with flask_app.app_context():
        token = db.session.get(APIToken, ok.get_json()['token_id'])
        assert token.name == 'Speakr Android'


def test_native_sso_exchange_refuses_non_string_token_name(client):
    import base64
    import hashlib
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken

    user_id = _native_login_user('natssotypes1')
    verifier = 'd' * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr:/oauth2redirect'
    with flask_app.app_context():
        code = issue_native_sso_code(user_id, challenge, redirect_uri)
        before = APIToken.query.filter_by(user_id=user_id).count()

    for value in (5, ['Android'], {'name': 'Android'}, True):
        resp = client.post('/api/v1/auth/sso/exchange-code', json={
            'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
            'token_name': value,
        })
        assert resp.status_code == 400, (value, resp.get_json())
        assert resp.get_json()['code'] == 'field_must_be_string'
        assert 'token_name' in resp.get_json()['error']
        with flask_app.app_context():
            assert APIToken.query.filter_by(user_id=user_id).count() == before

    ok = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': redirect_uri,
        'token_name': 'Android SSO',
    })
    assert ok.status_code == 201, ok.get_json()
    with flask_app.app_context():
        token = db.session.get(APIToken, ok.get_json()['token_id'])
        assert token.name == 'Android SSO'
        assert APIToken.query.filter_by(user_id=user_id).count() == before + 1


def test_v1_transcript_edit_notifications_jobs_templates_and_attachments(client):
    with flask_app.app_context():
        from src.models import SystemSetting; SystemSetting.set_setting('enable_attachments', 'true')
        u = User(
            username='parityuser',
            email='parityuser@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()
        rec = Recording(
            user_id=u.id,
            title='Parity Recording',
            audio_path='parity.mp3',
            status='completed',
            transcription=json.dumps({'segments': [{'speaker': 'Speaker 1', 'text': 'Hello', 'start': 0.0, 'end': 1.0}]}),
        )
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id

    login = client.post('/api/v1/auth/login', json={'username': 'parityuser', 'password': 'fixture-value-not-a-credential'})
    assert login.status_code == 201
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    put_tr = client.put(
        f'/api/v1/recordings/{rec_id}/transcript',
        headers=headers,
        json={'segments': [{'speaker': 'Murtaza', 'text': 'Updated line', 'start': 0.0, 'end': 2.0}]},
    )
    assert put_tr.status_code == 200

    att_list = client.get(f'/api/v1/recordings/{rec_id}/attachments', headers=headers)
    assert att_list.status_code == 200
    assert att_list.get_json()['attachments'] == []

    assert client.get('/api/v1/notifications', headers=headers).status_code == 200
    assert client.post('/api/v1/notifications/read', headers=headers, json={}).status_code == 200
    assert client.get('/api/v1/jobs', headers=headers).status_code == 200
    assert client.get('/api/v1/templates', headers=headers).status_code == 200


def test_downsample_spk1_peaks(tmp_path):
    from src.services.waveform_peaks import _downsample_spk1_peaks
    header = json.dumps({'version': 1, 'duration': 10.0, 'levels': [{'rate': 10, 'length': 100, 'offset': 0}]}).encode('utf-8')
    pairs = b''.join(struct.pack('<bb', -64, 127) for _ in range(100))
    p = tmp_path / 'sample.bin'
    p.write_bytes(b'SPK1' + struct.pack('<I', len(header)) + header + pairs)
    bars, dur = _downsample_spk1_peaks(str(p), target_bars=32)
    assert dur == 10.0
    assert len(bars) == 32
    assert all(0.99 <= b <= 1.0 for b in bars)


def test_native_sso_pkce_exchange_security(client, monkeypatch):
    import base64
    import hashlib
    from src.api.api_v1_parity import issue_native_sso_code, is_valid_native_redirect

    monkeypatch.setenv('SSO_NATIVE_ALLOW_DEBUG_REDIRECT', 'true')

    assert is_valid_native_redirect('io.github.murtazanasir.speakr:/oauth2redirect') is True
    assert is_valid_native_redirect('io.github.murtazanasir.speakr.debug:/oauth2redirect') is True
    assert is_valid_native_redirect('https://evil.example.com/steal') is False

    verifier = 'a' * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr.debug:/oauth2redirect'

    with flask_app.app_context():
        u = User(
            username='ssopkceuser',
            email='ssopkce@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()
        code1 = issue_native_sso_code(u.id, challenge, redirect_uri)
        code2 = issue_native_sso_code(u.id, challenge, redirect_uri)

    # Wrong verifier must fail (and consumes the code)
    bad = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code1,
        'code_verifier': 'b' * 64,
        'redirect_uri': redirect_uri,
    })
    assert bad.status_code == 401

    # Valid PKCE exchange mints a real API token
    ok = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code2,
        'code_verifier': verifier,
        'redirect_uri': redirect_uri,
        'token_name': 'Speakr Android (Pixel 9 Pro Fold)',
    })
    assert ok.status_code == 201
    token = ok.get_json()['token']
    assert token

    # Replay of the same code must fail
    replay = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code2,
        'code_verifier': verifier,
        'redirect_uri': redirect_uri,
    })
    assert replay.status_code == 401

    me = client.get('/api/v1/users/me', headers={'Authorization': f'Bearer {token}'})
    assert me.status_code == 200
    assert me.get_json()['username'] == 'ssopkceuser'


NATIVE_REDIRECT_URI = 'io.github.murtazanasir.speakr:/oauth2redirect'


def _native_pkce_challenge(verifier):
    import base64
    import hashlib
    return base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')


def _bound_native_sso_user(accounts, username, *, subject, provider='Test',
                           session_version=5, approved=True, directory_disabled_at=None):
    with flask_app.app_context():
        user = User(
            username=username,
            email=f'{username}@example.com',
            password=None,
            email_verified=True,
            approved=approved,
            sso_provider=provider if subject is not None else None,
            sso_subject=subject,
            session_version=session_version,
            directory_disabled_at=directory_disabled_at,
        )
        db.session.add(user)
        db.session.commit()
        accounts.append(user.id)
        return user.id


def test_native_sso_code_refused_after_account_deletion_and_id_reuse(client, native_sso_accounts):
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    verifier = 'h' * 64
    challenge = _native_pkce_challenge(verifier)
    with flask_app.app_context():
        old = User(
            username='natbindold1',
            email='natbindold1@example.com',
            password=None,
            email_verified=True,
            approved=True,
            sso_provider='Test',
            sso_subject='native-old-sub',
            session_version=5,
        )
        db.session.add(old)
        db.session.commit()
        uid = old.id
        native_sso_accounts.append(uid)
        code_deleted = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)
        code_reused = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)
        db.session.delete(old)
        db.session.commit()

    deleted = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code_deleted, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert deleted.status_code == 401, deleted.get_json()
    assert deleted.get_json()['code'] == 'invalid_sso_code'
    with flask_app.app_context():
        assert db.session.get(User, uid) is None
        assert APIToken.query.filter_by(user_id=uid).count() == 0
        replacement = User(
            id=uid,
            username='natbindnew1',
            email='natbindnew1@example.com',
            password=None,
            email_verified=True,
            approved=True,
            sso_provider='Test',
            sso_subject='native-new-sub',
            session_version=6,
        )
        db.session.add(replacement)
        db.session.commit()
        assert replacement.id == uid

    reused = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code_reused, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert reused.status_code == 401, reused.get_json()
    assert reused.get_json()['code'] == 'invalid_sso_code'
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize('field, new_value, suffix', [
    ('session_version', 6, 'ver'),
    ('sso_subject', 'native-changed-sub', 'sub'),
    ('sso_provider', 'ChangedProvider', 'prov'),
])
def test_native_sso_code_refused_when_account_binding_changes(
        client, native_sso_accounts, field, new_value, suffix):
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    verifier = 'i' * 64
    challenge = _native_pkce_challenge(verifier)
    uid = _bound_native_sso_user(
        native_sso_accounts, f'natbind_{suffix}',
        subject='native-bind-sub', provider='Test', session_version=5,
    )
    with flask_app.app_context():
        code = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)
        user = db.session.get(User, uid)
        setattr(user, field, new_value)
        db.session.commit()

    resp = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert resp.status_code == 401, resp.get_json()
    assert resp.get_json()['code'] == 'invalid_sso_code'
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize('ldap_on', [False, True])
def test_native_sso_code_refused_for_directory_disabled_account(
        client, native_sso_accounts, monkeypatch, ldap_on):
    from datetime import datetime
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    if ldap_on:
        monkeypatch.setenv('LDAP_ENABLED', 'true')
    else:
        monkeypatch.delenv('LDAP_ENABLED', raising=False)
    suffix = 'on' if ldap_on else 'off'
    verifier = 'j' * 64
    challenge = _native_pkce_challenge(verifier)
    uid = _bound_native_sso_user(
        native_sso_accounts, f'natbind_dis{suffix}',
        subject=f'native-disabled-{suffix}', provider='Test',
        session_version=5, directory_disabled_at=datetime.utcnow(),
    )
    with flask_app.app_context():
        code = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)

    resp = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert resp.status_code == 401, resp.get_json()
    assert resp.get_json()['code'] == 'invalid_sso_code'
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


def test_native_sso_code_bound_account_exchanges_once(client, native_sso_accounts):
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    verifier = 'k' * 64
    challenge = _native_pkce_challenge(verifier)
    uid = _bound_native_sso_user(
        native_sso_accounts, 'natbind_ok',
        subject='native-valid-sub', provider='Test', session_version=5,
    )
    with flask_app.app_context():
        code = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)

    ok = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert ok.status_code == 201, ok.get_json()
    assert ok.get_json()['token']
    replay = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert replay.status_code == 401, replay.get_json()
    assert replay.get_json()['code'] == 'invalid_sso_code'
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 1


def test_native_sso_code_bound_pending_account_stays_pending(
        client, native_sso_accounts, monkeypatch):
    from src.api.api_v1_parity import issue_native_sso_code
    from src.models import APIToken
    from src.utils import system_settings
    monkeypatch.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    verifier = 'l' * 64
    challenge = _native_pkce_challenge(verifier)
    uid = _bound_native_sso_user(
        native_sso_accounts, 'natbind_pend',
        subject='native-pending-sub', provider='Test', session_version=5, approved=False,
    )
    with flask_app.app_context():
        system_settings.save('registration_requires_approval', None)
        code = issue_native_sso_code(uid, challenge, NATIVE_REDIRECT_URI)

    resp = client.post('/api/v1/auth/sso/exchange-code', json={
        'code': code, 'code_verifier': verifier, 'redirect_uri': NATIVE_REDIRECT_URI,
    })
    assert resp.status_code == 403, resp.get_json()
    assert resp.get_json()['code'] == 'pending_approval'
    with flask_app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


def test_malformed_code_returns_none(tmp_path, monkeypatch):
    import base64
    import hashlib
    import os
    import time

    from src.api.api_v1_parity import _native_auth_dir, consume_native_sso_code, issue_native_sso_code

    monkeypatch.setitem(flask_app.config, 'UPLOAD_FOLDER', str(tmp_path))
    monkeypatch.delenv('SSO_NATIVE_ALLOW_DEBUG_REDIRECT', raising=False)
    verifier = 'a' * 64
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    redirect_uri = 'io.github.murtazanasir.speakr:/oauth2redirect'
    with flask_app.app_context():
        auth_dir = _native_auth_dir()
        for payload in (
            {'user_id': 'not-a-number', 'code_challenge': challenge,
             'redirect_uri': redirect_uri, 'expires_at': 'not-a-time'},
            {'user_id': 'not-a-number', 'code_challenge': challenge,
             'redirect_uri': redirect_uri, 'expires_at': time.time() + 60},
        ):
            code = issue_native_sso_code(7, challenge, redirect_uri)
            digest = hashlib.sha256(code.encode('ascii')).hexdigest()
            path = os.path.join(auth_dir, f'{digest}.json')
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump(payload, fh)
            assert consume_native_sso_code(code, verifier, redirect_uri) is None


def test_auth_dir_perms_hardened(tmp_path, monkeypatch):
    import os
    import stat

    from src.api.api_v1_parity import _native_auth_dir

    monkeypatch.setitem(flask_app.config, 'UPLOAD_FOLDER', str(tmp_path))
    auth_dir = tmp_path / '_native_auth'
    auth_dir.mkdir()
    os.chmod(auth_dir, 0o755)
    with flask_app.app_context():
        result = _native_auth_dir()
    assert result == str(auth_dir)
    assert stat.S_IMODE(os.stat(result).st_mode) == 0o700


def test_debug_redirect_gated(monkeypatch):
    from src.api.api_v1_parity import is_valid_native_redirect

    monkeypatch.delenv('SSO_NATIVE_ALLOW_DEBUG_REDIRECT', raising=False)
    assert is_valid_native_redirect('io.github.murtazanasir.speakr:/oauth2redirect') is True
    assert is_valid_native_redirect('io.github.murtazanasir.speakr.debug:/oauth2redirect') is False
    monkeypatch.setenv('SSO_NATIVE_ALLOW_DEBUG_REDIRECT', 'true')
    assert is_valid_native_redirect('io.github.murtazanasir.speakr.debug:/oauth2redirect') is True


def test_v1_internal_shares_canonical_lifecycle(client):
    from src.models import SystemSetting
    with flask_app.app_context():
        SystemSetting.set_setting('enable_internal_sharing', 'true')
        owner = User(
            username='shareowner',
            email='shareowner@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        guest = User(
            username='shareguest',
            email='shareguest@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add_all([owner, guest])
        db.session.commit()
        rec = Recording(
            user_id=owner.id,
            title='Shared Meeting',
            audio_path='shared.mp3',
            status='completed',
        )
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id

    login = client.post('/api/v1/auth/login', json={'username': 'shareowner', 'password': 'fixture-value-not-a-credential'})
    assert login.status_code == 201
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    # Create internal share via canonical shares.py payload
    created = client.post(
        f'/api/v1/recordings/{rec_id}/internal-shares',
        headers=headers,
        json={'identifier': 'shareguest', 'can_edit': True, 'can_reshare': False},
    )
    assert created.status_code == 201, created.get_json()
    share_id = created.get_json()['share']['id']

    # List returns owner + guest with canonical fields
    listed = client.get(f'/api/v1/recordings/{rec_id}/internal-shares', headers=headers)
    assert listed.status_code == 200
    shares = listed.get_json()['shares']
    assert any(s.get('is_owner') for s in shares)
    assert any(s.get('id') == share_id and s.get('can_edit') is True for s in shares)

    # Patch permissions via canonical handler
    patched = client.patch(
        f'/api/v1/internal-shares/{share_id}',
        headers=headers,
        json={'can_edit': False, 'can_reshare': False},
    )
    assert patched.status_code == 200, patched.get_json()

    # Revoke via canonical handler (cascade-aware + audited)
    revoked = client.delete(f'/api/v1/internal-shares/{share_id}', headers=headers)
    assert revoked.status_code == 200
    assert revoked.get_json()['success'] is True


def test_v1_templates_all_kinds_and_openapi_lockstep(client):
    with flask_app.app_context():
        u = User(
            username='specuser',
            email='specuser@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()

    login = client.post('/api/v1/auth/login', json={'username': 'specuser', 'password': 'fixture-value-not-a-credential'})
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    for kind in ('summary', 'transcript', 'initial_prompt', 'export', 'naming'):
        r = client.get(f'/api/v1/templates?kind={kind}', headers=headers)
        assert r.status_code == 200
        assert r.get_json()['kind'] == kind
        assert isinstance(r.get_json()['templates'], list)

    bad_kind = client.get('/api/v1/templates?kind=unknown', headers=headers)
    assert bad_kind.status_code == 400

    # Drift guard: every parity path must be present in /api/v1/openapi.json
    from src.api.api_v1_parity import PARITY_OPENAPI_PATHS
    spec_resp = client.get('/api/v1/openapi.json', headers=headers)
    assert spec_resp.status_code == 200
    spec_paths = spec_resp.get_json()['paths']
    for path, ops in PARITY_OPENAPI_PATHS.items():
        assert path in spec_paths, f'Missing parity path in OpenAPI spec: {path}'
        for method in ops:
            assert method in spec_paths[path], f'Missing {method.upper()} {path} in OpenAPI spec'


def test_v1_templates_refuse_a_kind_of_only_spaces(client):
    """A kind of only spaces names no template family: 400, and no template
    of the summary family is listed, created, changed or deleted."""
    with flask_app.app_context():
        u = User(
            username='blankkinduser',
            email='blankkinduser@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()

    login = client.post('/api/v1/auth/login', json={'username': 'blankkinduser', 'password': 'fixture-value-not-a-credential'})
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    created = client.post('/api/v1/templates?kind=summary', headers=headers, json={
        'name': 'Blank Kind Probe',
        'template': 'Probe body',
    })
    assert created.status_code == 201, created.get_json()
    tpl_id = created.get_json()['id']

    answers = [
        client.get('/api/v1/templates?kind=%20', headers=headers),
        client.post('/api/v1/templates?kind=%20', headers=headers, json={'name': 'Second', 'template': 'Body'}),
        client.put(f'/api/v1/templates/{tpl_id}?kind=%20', headers=headers, json={'name': 'Renamed'}),
        client.delete(f'/api/v1/templates/{tpl_id}?kind=%20', headers=headers),
        client.post('/api/v1/templates', headers=headers, json={'kind': '  ', 'name': 'Third', 'template': 'Body'}),
    ]
    for answer in answers:
        assert answer.status_code == 400, answer.get_json()
        assert answer.get_json()["code"] == 'invalid_setting_type', answer.get_json()

    listed = client.get('/api/v1/templates?kind=summary', headers=headers).get_json()['templates']
    assert [t['name'] for t in listed if t['id'] == tpl_id] == ['Blank Kind Probe']
    assert all(t['name'] not in ('Second', 'Third') for t in listed)


def test_v1_delete_template_ignores_json_body_kind(client):
    with flask_app.app_context():
        u = User(
            username='delkinduser',
            email='delkinduser@example.com',
            password=bcrypt.generate_password_hash('fixture-value-not-a-credential').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()

    login = client.post('/api/v1/auth/login', json={'username': 'delkinduser', 'password': 'fixture-value-not-a-credential'})
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    created = client.post('/api/v1/templates?kind=summary', headers=headers, json={
        'name': 'Kind Probe',
        'template': 'Probe body',
    })
    assert created.status_code == 201, created.get_json()
    tpl_id = created.get_json()['id']

    deleted = client.delete(f'/api/v1/templates/{tpl_id}', headers=headers, json={'kind': 'naming'})
    assert deleted.status_code == 200, deleted.get_json()
    listed = client.get('/api/v1/templates?kind=summary', headers=headers).get_json()['templates']
    assert all(t['id'] != tpl_id for t in listed)


def test_v1_sprints_2_to_4_canonical_delegates(client):
    with flask_app.app_context():
        u = User(
            username='s24user',
            email='s24user@example.com',
            password=bcrypt.generate_password_hash('Pass1234!').decode('utf-8'),
            email_verified=True,
            approved=True,
        )
        db.session.add(u)
        db.session.commit()

    login = client.post('/api/v1/auth/login', json={'username': 's24user', 'password': 'Pass1234!'})
    assert login.status_code == 201
    headers = {'Authorization': f"Bearer {login.get_json()['token']}"}

    # Account profile & prompts update
    patched = client.patch('/api/v1/users/me', headers=headers, json={
        'name': 'Murtaza Nasir',
        'job_title': 'Architect',
        'summary_prompt': 'Focus on decisions',
        'summary_include_notes': True,
    })
    assert patched.status_code == 200
    assert patched.get_json()['name'] == 'Murtaza Nasir'

    # Account usage & storage
    usage = client.get('/api/v1/account/usage', headers=headers)
    assert usage.status_code == 200
    assert 'storage' in usage.get_json()

    # Shares overview
    overview = client.get('/api/v1/shares/overview', headers=headers)
    assert overview.status_code == 200

    # API Tokens list / create / revoke
    created_tok = client.post('/api/v1/tokens', headers=headers, json={'name': 'CI Token'})
    assert created_tok.status_code == 201, created_tok.get_json()
    tok_id = created_tok.get_json()['id']
    assert client.get('/api/v1/tokens', headers=headers).status_code == 200
    assert client.delete(f'/api/v1/tokens/{tok_id}', headers=headers).status_code == 200

    # Templates CRUD
    ct = client.post('/api/v1/templates?kind=summary', headers=headers, json={
        'name': 'Weekly Brief',
        'template': 'Bullet points only',
    })
    assert ct.status_code == 201, ct.get_json()
    tpl_id = ct.get_json()['id']
    ut = client.put(f'/api/v1/templates/{tpl_id}?kind=summary', headers=headers, json={
        'name': 'Weekly Brief v2',
        'template': 'Updated bullets',
    })
    assert ut.status_code == 200
    assert client.delete(f'/api/v1/templates/{tpl_id}?kind=summary', headers=headers).status_code == 200
