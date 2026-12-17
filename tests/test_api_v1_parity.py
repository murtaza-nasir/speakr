"""Tests for the Android /api/v1 parity endpoints."""

import json
import struct
import pytest
from src.app import app as flask_app, bcrypt
from src.database import db
from src.models import Recording, User
from src.utils import system_settings


@pytest.fixture
def client():
    flask_app.config['TESTING'] = True
    with flask_app.test_client() as c:
        yield c


def test_native_auth_config_is_public(client):
    resp = client.get('/api/v1/auth/native-config')
    assert resp.status_code == 200
    data = resp.get_json()
    assert 'password_login' in data
    assert 'sso_enabled' in data
    assert 'sso_token_exchange' in data


def test_native_password_login_mints_bearer_token(client):
    with flask_app.app_context():
        u = User(
            username='androidtester',
            email='androidtester@example.com',
            password=bcrypt.generate_password_hash('SecretPass123!').decode('utf-8'),
            email_verified=True,
        )
        db.session.add(u)
        db.session.commit()

    bad = client.post('/api/v1/auth/login', json={'username': 'androidtester', 'password': 'wrong'})
    assert bad.status_code == 401

    ok = client.post('/api/v1/auth/login', json={
        'username': 'androidtester',
        'password': 'SecretPass123!',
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


def test_v1_transcript_edit_notifications_jobs_templates_and_attachments(client):
    with flask_app.app_context():
        from src.models import SystemSetting; SystemSetting.set_setting('enable_attachments', 'true')
        u = User(
            username='parityuser',
            email='parityuser@example.com',
            password=bcrypt.generate_password_hash('ParityPass123!').decode('utf-8'),
            email_verified=True,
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

    login = client.post('/api/v1/auth/login', json={'username': 'parityuser', 'password': 'ParityPass123!'})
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
    from src.api.api_v1_parity import _downsample_spk1_peaks
    header = json.dumps({'version': 1, 'duration': 10.0, 'levels': [{'rate': 10, 'length': 100, 'offset': 0}]}).encode('utf-8')
    pairs = b''.join(struct.pack('<bb', -64, 127) for _ in range(100))
    p = tmp_path / 'sample.bin'
    p.write_bytes(b'SPK1' + struct.pack('<I', len(header)) + header + pairs)
    bars, dur = _downsample_spk1_peaks(str(p), target_bars=32)
    assert dur == 10.0
    assert len(bars) == 32
    assert all(0.99 <= b <= 1.0 for b in bars)
