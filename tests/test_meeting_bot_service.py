"""Meeting bots end to end: the routes, the refusals, webhooks and polling, the fetch job, privacy.

The provider is a fake (tests/meeting_bot_support.py) behind the real
adapters, so the requests and answers are those of the recorded API shapes.
SHARED-DB: every row a test makes belongs to users it creates, and those
are removed afterwards.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (
    AuditEvent, MeetingBot, ProcessingJob, Recording, User, Webhook, WebhookDelivery,
)
from src.services import audit
from src.services.meeting_bots import service
from src.services.meeting_bots.attendee import AttendeeAdapter
from src.services.meeting_bots.vexa import VexaAdapter
from tests.meeting_bot_support import (
    API_KEY, API_URL, SECRET, FakeResponse, FakeSession, attendee_signature, recorded, stub_download_dns,
    vexa_headers,
)
from tests.support import login_client

# The routes are called without a CSRF token, as in the other API test modules.
app.config['WTF_CSRF_ENABLED'] = False

ATT = recorded('attendee')
VEX = recorded('vexa')
HANDLE = ATT['create']['id']
# A link with a passcode: it must appear nowhere but in the request to the provider.
PASSCODE = 'PassC0de9876'
TEAMS_URL = f'https://teams.live.com/meet/9876543210123?p={PASSCODE}'
MEET_URL = f'https://meet.google.com/abc-defg-hij?authuser={PASSCODE}'


@pytest.fixture(autouse=True)
def _download_dns(monkeypatch):
    # The host of a download URL is resolved before the URL is fetched; the
    # recorded host resolves here with no network (stub_download_dns).
    stub_download_dns(monkeypatch)


@pytest.fixture
def provider(monkeypatch):
    """Attendee as the configured provider, answering from the recorded shapes."""
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'attendee')
    monkeypatch.setenv('MEETING_BOT_API_URL', API_URL)
    monkeypatch.setenv('MEETING_BOT_API_KEY', API_KEY)
    monkeypatch.setenv('MEETING_BOT_WEBHOOK_SECRET', SECRET)
    session = FakeSession({
        ('POST', '/api/v1/bots'): FakeResponse(201, ATT['create']),
        ('GET', f'/api/v1/bots/{HANDLE}'): ATT['create'],
        ('POST', f'/api/v1/bots/{HANDLE}/leave'): ATT['recording'],
        ('GET', '/api/v1/bots'): {'results': []},
    })
    monkeypatch.setattr(service, 'get_adapter', lambda: _adapter(AttendeeAdapter, session))
    return session


def _adapter(cls, session):
    if not service.is_configured():
        raise service.MeetingBotRefused('not_configured', 503)
    return cls(API_URL, API_KEY, webhook_secret=SECRET, session=session)


@pytest.fixture
def vexa(monkeypatch):
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'vexa')
    monkeypatch.setenv('MEETING_BOT_API_URL', API_URL)
    monkeypatch.setenv('MEETING_BOT_API_KEY', API_KEY)
    monkeypatch.setenv('MEETING_BOT_WEBHOOK_SECRET', SECRET)
    session = FakeSession({
        ('POST', '/bots'): FakeResponse(201, VEX['create']),
        ('GET', '/meetings/4242'): VEX['create'],
        ('DELETE', '/bots/google_meet/abc-defg-hij'): VEX['leave'],
        ('POST', '/bots/google_meet/abc-defg-hij/chat'): {},
        ('GET', '/recordings'): VEX['no_recordings'],
    })
    monkeypatch.setattr(service, 'get_adapter', lambda: _adapter(VexaAdapter, session))
    return session


@pytest.fixture
def users():
    made = []

    def make(allowed=True, **fields):
        with app.app_context():
            s = uuid.uuid4().hex[:8]
            user = User(username=f'mb_{s}', email=f'mb_{s}@local.test', password='x', name='Ana Lima',
                        can_use_meeting_bot=allowed, **fields)
            db.session.add(user)
            db.session.commit()
            made.append(user.id)
            return user.id

    yield make
    with app.app_context():
        for uid in made:
            MeetingBot.query.filter_by(user_id=uid).delete()
            for rec in Recording.query.filter_by(user_id=uid).all():
                ProcessingJob.query.filter_by(recording_id=rec.id).delete()
                db.session.delete(rec)
            for wh in Webhook.query.filter_by(user_id=uid).all():
                WebhookDelivery.query.filter_by(webhook_id=wh.id).delete()
                db.session.delete(wh)
            AuditEvent.query.filter((AuditEvent.target_user_id == uid) | (AuditEvent.actor_user_id == uid)).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def _client(uid):
    return login_client(app, uid)


def _send(uid, **body):
    body.setdefault('url', TEAMS_URL)
    client = _client(uid)
    return client.post('/api/meeting-bots', json=body)


def _bot(bot_id):
    db.session.expire_all()
    return db.session.get(MeetingBot, bot_id)


def _post_attendee_webhook(payload):
    client = app.test_client()
    return client.post('/api/meeting-bots/webhook/attendee', data=json.dumps(payload),
                       headers={'X-Webhook-Signature': attendee_signature(payload),
                                'Content-Type': 'application/json'})


# --- Configuration and refusals --------------------------------------------------------

def test_config_is_disabled_without_the_permission_or_a_provider(users, monkeypatch):
    allowed, refused = users(True), users(False)
    answer = _client(allowed).get('/api/meeting-bots/config').get_json()
    assert answer['enabled'] is False and answer['provider'] is None
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'vexa')
    monkeypatch.setenv('MEETING_BOT_API_URL', API_URL)
    answer = _client(allowed).get('/api/meeting-bots/config').get_json()
    assert answer['enabled'] is True and answer['provider'] == 'vexa'
    assert answer['platforms'] == ['teams', 'zoom', 'google_meet']
    assert answer['notice_supported'] == {'teams': False, 'zoom': False, 'google_meet': True, 'webex': False}
    assert answer['default_name'] == 'Speakr recorder' and answer['max_minutes'] == 180
    assert _client(refused).get('/api/meeting-bots/config').get_json()['enabled'] is False


def test_detect_names_the_platform_or_the_refusal(users, provider):
    client = _client(users())
    assert client.post('/api/meeting-bots/detect', json={'url': TEAMS_URL}).get_json() == {'platform': 'teams'}
    refused = client.post('/api/meeting-bots/detect', json={'url': 'https://10.0.0.5/j/81234567890'})
    assert refused.status_code == 400 and refused.get_json()['code'] == 'unsupported_host'
    refused = client.post('/api/meeting-bots/detect', json={'url': 'not a link'})
    assert refused.get_json()['code'] == 'invalid_url'


def test_refusals_carry_their_codes(users, provider, monkeypatch):
    assert _send(users(False)).get_json()['code'] == 'not_allowed'
    uid = users()
    answer = _send(uid, bot_name='Ana')
    assert answer.status_code == 400 and answer.get_json()['code'] == 'invalid_name'
    assert _send(uid, bot_name='Speakr recorder (Ana)').get_json()['code'] == 'invalid_name'
    assert _send(uid, url='https://example.com/x').get_json()['code'] == 'unsupported_host'
    assert _send(uid, url='javascript:alert(1)').get_json()['code'] == 'invalid_url'

    from src.services import storage_quota
    def full(user, file_bytes=0):
        raise storage_quota.StorageQuotaExceeded(10, 10)
    monkeypatch.setattr(storage_quota, 'check_room', full)
    assert _send(uid).get_json()['code'] == 'quota'
    monkeypatch.undo()


def test_budget_refusal(users, provider, monkeypatch):
    from src.services import budget
    monkeypatch.setattr(budget, 'budget_level', lambda user, kind: budget.LEVEL_EXCEEDED)
    answer = _send(users())
    assert answer.status_code == 403 and answer.get_json()['code'] == 'budget'
    assert provider.calls == []


def test_not_configured(users, monkeypatch):
    monkeypatch.setenv('MEETING_BOT_PROVIDER', '')
    answer = _send(users())
    assert answer.status_code == 503 and answer.get_json()['code'] == 'not_configured'


def test_limits_per_user_and_per_instance(users, provider):
    uid = users()
    assert _send(uid).status_code == 201
    second = _send(uid)
    assert second.status_code == 429 and second.get_json()['code'] == 'limit_user'
    other = users()
    assert _send(other).status_code == 201
    third = _send(users())
    assert third.status_code == 429 and third.get_json()['code'] == 'limit_instance'


def test_provider_failure_is_provider_error(users, provider):
    provider.routes[('POST', '/api/v1/bots')] = FakeResponse(500, {'detail': f'boom {PASSCODE}'})
    answer = _send(users())
    assert answer.status_code == 502 and answer.get_json()['code'] == 'provider_error'
    assert PASSCODE not in answer.get_data(as_text=True)


# --- A bot's life -------------------------------------------------------------------

def test_send_list_and_leave(users, provider):
    uid = users()
    created = _send(uid, title='Weekly sync', tag_ids=[999999], folder_id=999999, notice=True)
    assert created.status_code == 201
    bot = created.get_json()['bot']
    assert set(bot) == {'id', 'platform', 'title', 'bot_name', 'state', 'failure_reason', 'created_at',
                        'recording_started_at', 'ended_at', 'recording_id', 'notes'}
    assert (bot['platform'], bot['state'], bot['title'], bot['bot_name']) == \
        ('teams', 'joining', 'Weekly sync', 'Speakr recorder')
    body = provider.calls[0]['json']
    assert body['meeting_url'] == TEAMS_URL
    assert body['bot_chat_message']['message'] == 'Speakr is recording this meeting for Ana Lima.'
    assert body['bot_image']['type'] == 'image/png'
    with app.app_context():
        row = _bot(bot['id'])
        assert row.tag_id_list() == [] and row.folder_id is None  # not the user's: dropped

    listed = _client(uid).get('/api/meeting-bots').get_json()['bots']
    assert [b['id'] for b in listed] == [bot['id']]

    left = _client(uid).post(f"/api/meeting-bots/{bot['id']}/leave")
    assert left.status_code == 200 and left.get_json()['bot']['state'] == 'leaving'
    assert provider.calls[-1]['url'].endswith(f'/api/v1/bots/{HANDLE}/leave')
    stranger = users()
    assert _client(stranger).post(f"/api/meeting-bots/{bot['id']}/leave").status_code == 404


def test_webhooks_and_polling_reach_the_same_states(users, provider):
    hooked, polled = users(), users()
    first = _send(hooked).get_json()['bot']['id']
    # The second bot has another handle; the poll reads it under that handle.
    provider.routes[('POST', '/api/v1/bots')] = FakeResponse(201, dict(ATT['create'], id='bot_polled'))
    second = _send(polled).get_json()['bot']['id']

    assert _post_attendee_webhook(ATT['webhook_recording']).status_code == 200
    provider.routes[('GET', '/api/v1/bots/bot_polled')] = ATT['recording']
    with app.app_context():
        service.poll_once()
        a, b = _bot(first), _bot(second)
        assert a.state == b.state == 'recording'
        assert a.recording_started_at == b.recording_started_at == datetime(2026, 12, 5, 14, 1)


def test_invalid_provider_url_is_not_configured(monkeypatch):
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'attendee')
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://169.254.169.254/latest')
    monkeypatch.setenv('MEETING_BOT_API_KEY', API_KEY)
    monkeypatch.setenv('MEETING_BOT_WEBHOOK_SECRET', SECRET)
    assert service.is_configured() is False
    with pytest.raises(service.MeetingBotRefused) as refused:
        service.get_adapter()
    assert refused.value.code == 'not_configured' and refused.value.status == 503
    assert '169.254.169.254' not in str(refused.value)
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://vexa-lite:8056')
    assert service.is_configured() is True


REFUSED_URL = 'http://proxyuser:s3cretpw@vexa-lite.internal:8056/api?token=querysecret'


def _url_warnings(caplog):
    return [record for record in caplog.records
            if record.levelno == logging.WARNING and 'MEETING_BOT_API_URL' in record.getMessage()]


def test_a_refused_provider_url_logs_one_warning_without_secrets(monkeypatch, caplog):
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'vexa')
    monkeypatch.setenv('MEETING_BOT_API_URL', REFUSED_URL)
    monkeypatch.setenv('MEETING_BOT_API_KEY', API_KEY)
    monkeypatch.setattr(service, '_logged_url_refusals', set())
    caplog.set_level(logging.DEBUG)
    with app.app_context():
        for _ in range(3):
            assert service.is_configured() is False
        with pytest.raises(service.MeetingBotRefused) as refused:
            service.get_adapter()
        assert refused.value.code == 'not_configured'
        with pytest.raises(service.MeetingBotRefused):
            service.check_connection()
        service.poll_once()
        admin = SimpleNamespace(username='admin', name='Admin', is_admin=True, can_use_meeting_bot=True,
                                meeting_bot_name=None, meeting_bot_notice=None, ui_language='en')
        config = service.config_for(admin)
        assert config['enabled'] is False and config['provider'] is None
    warnings = _url_warnings(caplog)
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert 'MEETING_BOT_API_URL was refused' in text and 'query string' in text
    assert 'Meeting bots are off' in text
    for secret in ('proxyuser', 's3cretpw', 'querysecret', 'token', 'vexa-lite', '8056', API_KEY):
        assert secret not in caplog.text
    # Another reason is another line; an accepted address is none.
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://169.254.169.254/latest')
    assert service.is_configured() is False and service.is_configured() is False
    assert len(_url_warnings(caplog)) == 2 and 'metadata' in _url_warnings(caplog)[1].getMessage()
    assert '169.254' not in caplog.text
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://vexa-lite:8056')
    assert service.is_configured() is True
    assert len(_url_warnings(caplog)) == 2


def test_a_provider_without_an_address_is_off_and_says_so_once(monkeypatch, caplog):
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'attendee')
    monkeypatch.delenv('MEETING_BOT_API_URL', raising=False)
    monkeypatch.setattr(service, '_logged_url_refusals', set())
    caplog.set_level(logging.DEBUG)
    assert service.is_configured() is False and service.is_configured() is False
    assert len(_url_warnings(caplog)) == 1 and 'empty' in _url_warnings(caplog)[0].getMessage()


def test_no_provider_is_off_without_a_warning(monkeypatch, caplog):
    monkeypatch.delenv('MEETING_BOT_PROVIDER', raising=False)
    monkeypatch.setenv('MEETING_BOT_API_URL', REFUSED_URL)
    monkeypatch.setattr(service, '_logged_url_refusals', set())
    caplog.set_level(logging.DEBUG)
    assert service.is_configured() is False
    assert _url_warnings(caplog) == []


def test_a_provider_url_with_credentials_stays_configured(monkeypatch, caplog):
    # It works without this change; the credentials go only to the provider.
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'vexa')
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://proxyuser:s3cretpw@192.168.1.10:8056')
    monkeypatch.setenv('MEETING_BOT_API_KEY', API_KEY)
    monkeypatch.delenv('MEETING_BOT_WEBHOOK_SECRET', raising=False)
    monkeypatch.setattr(service, '_logged_url_refusals', set())
    caplog.set_level(logging.DEBUG)
    with app.app_context():
        assert service.is_configured() is True
        adapter = service.get_adapter()
    assert adapter.api_url == 'http://192.168.1.10:8056'
    assert adapter._credentials() == {'auth': ('proxyuser', 's3cretpw')}
    assert _url_warnings(caplog) == [] and 's3cretpw' not in caplog.text


def test_a_refused_provider_url_is_logged_when_the_poller_starts(monkeypatch, caplog):
    import src.config.startup as startup

    started = []

    class NoThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            started.append(True)

    monkeypatch.setattr(startup.threading, 'Thread', NoThread)
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'vexa')
    monkeypatch.setenv('MEETING_BOT_API_URL', REFUSED_URL)
    monkeypatch.setattr(service, '_logged_url_refusals', set())
    caplog.set_level(logging.DEBUG)
    startup.initialize_meeting_bot_poller(app)
    assert started == [True]
    assert len(_url_warnings(caplog)) == 1
    assert 's3cretpw' not in caplog.text and 'querysecret' not in caplog.text


def test_unsigned_or_wrongly_signed_webhooks_are_refused(users, provider):
    _send(users())
    client = app.test_client()
    payload = ATT['webhook_recording']
    assert client.post('/api/meeting-bots/webhook/attendee', data=json.dumps(payload)).status_code == 401
    assert client.post('/api/meeting-bots/webhook/attendee', data=json.dumps(payload),
                       headers={'X-Webhook-Signature': attendee_signature(payload, secret='b3RoZXI=')}
                       ).status_code == 401
    assert client.post('/api/meeting-bots/webhook/vexa', data=json.dumps(payload)).status_code == 404


def test_unconfigured_or_foreign_provider_webhooks_refuse_oversized_bodies_before_reading(provider, monkeypatch):
    client = app.test_client()
    oversized = b'x' * (service.WEBHOOK_MAX_BODY_BYTES + 1)
    # Attendee is configured, so Vexa is foreign.
    answer = client.post('/api/meeting-bots/webhook/vexa', data=oversized)
    assert answer.status_code == 404 and answer.get_json()['code'] == 'not_configured'
    # No provider configured: even the attendee route refuses before the cap.
    monkeypatch.setenv('MEETING_BOT_PROVIDER', '')
    answer = client.post('/api/meeting-bots/webhook/attendee', data=oversized)
    assert answer.status_code == 404 and answer.get_json()['code'] == 'not_configured'


def test_an_oversized_configured_webhook_is_refused_before_signature_check(provider):
    answer = app.test_client().post('/api/meeting-bots/webhook/attendee',
                                    data=b'x' * (service.WEBHOOK_MAX_BODY_BYTES + 1))
    assert answer.status_code == 413 and answer.get_json()['code'] == 'file_too_large'


def test_a_chunked_oversized_webhook_is_refused_without_a_content_length(provider):
    from io import BytesIO
    body = b'x' * (service.WEBHOOK_MAX_BODY_BYTES + 1)
    answer = app.test_client().open(
        '/api/meeting-bots/webhook/attendee', method='POST', input_stream=BytesIO(body),
        environ_overrides={'wsgi.input_terminated': True},
        headers={'Transfer-Encoding': 'chunked'})
    assert answer.status_code == 413 and answer.get_json()['code'] == 'file_too_large'


def test_the_webhook_body_reader_stops_after_limit_plus_one_byte():
    class Stream:
        def __init__(self, data):
            self.data, self.offset = data, 0

        def read(self, size=-1):
            chunk = self.data[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    stream = Stream(b'x' * (service.WEBHOOK_MAX_BODY_BYTES + 100))
    body, too_large = service.read_webhook_body(stream)
    assert body is None and too_large is True
    assert stream.offset == service.WEBHOOK_MAX_BODY_BYTES + 1
    assert service.read_webhook_body(Stream(b'{"ok": true}')) == (b'{"ok": true}', False)


def test_a_signed_webhook_at_the_body_cap_is_accepted(provider):
    payload = ATT['webhook_recording']
    raw = json.dumps(payload).encode('utf-8')
    body = raw + b' ' * (service.WEBHOOK_MAX_BODY_BYTES - len(raw))
    answer = app.test_client().post('/api/meeting-bots/webhook/attendee', data=body,
                                    headers={'X-Webhook-Signature': attendee_signature(payload),
                                             'Content-Type': 'application/json'})
    assert answer.status_code == 200 and answer.get_json() == {'ok': True}


def test_a_bot_that_is_not_admitted_fails_with_the_reason(users, provider):
    uid = users()
    bot_id = _send(uid).get_json()['bot']['id']
    provider.routes[('GET', f'/api/v1/bots/{HANDLE}')] = ATT['denied']
    with app.app_context():
        service.poll_once()
        bot = _bot(bot_id)
        assert (bot.state, bot.failure_reason) == ('failed', 'not_admitted')
        assert bot.meeting_url is None and bot.ended_at is not None
        events = [e.event for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        assert 'meeting_bot.created' in events and 'meeting_bot.failed' in events


def test_the_bot_leaves_after_the_time_limit(users, provider):
    bot_id = _send(users()).get_json()['bot']['id']
    provider.routes[('GET', f'/api/v1/bots/{HANDLE}')] = ATT['recording']
    with app.app_context():
        bot = _bot(bot_id)
        bot.started_at = datetime.utcnow() - timedelta(minutes=181)
        db.session.commit()
        service.poll_once()
        assert _bot(bot_id).state == 'leaving'
    assert provider.calls[-1]['url'].endswith('/leave')


def test_vexa_notice_is_posted_once_the_bot_records(users, vexa):
    uid = users()
    bot_id = _send(uid, url=MEET_URL, notice=True).get_json()['bot']['id']
    assert 'bot_chat_message' not in (vexa.calls[0]['json'] or {})
    vexa.routes[('GET', '/meetings/4242')] = VEX['active']
    with app.app_context():
        service.poll_once()
        assert _bot(bot_id).notice_pending is False
    chat = [c for c in vexa.calls if c['url'].endswith('/chat')]
    assert chat and chat[0]['json']['text'] == 'Speakr is recording this meeting for Ana Lima.'


def test_vexa_signed_webhook_fails_the_bot(users, vexa):
    bot_id = _send(users(), url=MEET_URL).get_json()['bot']['id']
    body = json.dumps(VEX['webhook_failed']).encode()
    answer = app.test_client().post('/api/meeting-bots/webhook/vexa', data=body, headers=vexa_headers(body))
    assert answer.status_code == 200
    with app.app_context():
        assert (_bot(bot_id).state, _bot(bot_id).failure_reason) == ('failed', 'not_admitted')


# --- The audio -----------------------------------------------------------------------

@pytest.fixture(scope='module')
def mp3(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg is not installed')
    path = tmp_path_factory.mktemp('mbot') / 'meeting.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-c:a', 'libmp3lame', '-b:a', '64k', str(path)], check=True, capture_output=True)
    return path.read_bytes()


def _ended(provider, audio):
    url = ATT['recording_url']['url']
    provider.routes[('GET', f'/api/v1/bots/{HANDLE}')] = ATT['ended']
    provider.routes[('GET', f'/api/v1/bots/{HANDLE}/recording')] = ATT['recording_url']
    provider.routes[('GET', url)] = FakeResponse(200, audio)


def _run_job(recording_id):
    from src.services.job_queue import job_queue
    job = ProcessingJob.query.filter_by(recording_id=recording_id, job_type='meeting_bot_fetch').one()
    job.status = 'processing'
    db.session.commit()
    job_queue._process_job(job)
    db.session.expire_all()
    return db.session.get(ProcessingJob, job.id)


def test_ready_audio_creates_one_recording_and_the_fetch_fills_it(users, provider, mp3):
    uid = users()
    bot_id = _send(uid, title='Board meeting').get_json()['bot']['id']
    assert _post_attendee_webhook(ATT['webhook_recording']).status_code == 200
    _ended(provider, mp3)
    # The end, twice: a replayed webhook creates nothing more.
    assert _post_attendee_webhook(ATT['webhook_ended']).status_code == 200
    assert _post_attendee_webhook(ATT['webhook_ended']).status_code == 200
    with app.app_context():
        bot = _bot(bot_id)
        assert bot.state == 'processing' and bot.meeting_url is None and bot.recording_id
        assert Recording.query.filter_by(user_id=uid).count() == 1
        rec = db.session.get(Recording, bot.recording_id)
        assert (rec.status, rec.processing_source) == ('STITCHING', 'meeting_bot')
        assert rec.meeting_date == datetime(2026, 12, 5, 14, 1)

        job = _run_job(rec.id)
        assert job.status == 'completed', job.error_message
        rec = db.session.get(Recording, bot.recording_id)
        assert rec.status in ('QUEUED', 'PENDING') and rec.audio_path
        assert rec.title == 'Board meeting' and rec.title_source == 'user'
        assert rec.meeting_date == datetime(2026, 12, 5, 14, 1)
        assert _bot(bot_id).state == 'done'

        # A replay of the job finds the recording filled and adds nothing.
        from src.services.meeting_bots.service import run_fetch
        run_fetch(rec, {'meeting_bot_id': bot_id})
        assert Recording.query.filter_by(user_id=uid).count() == 1
    listed = _client(uid).get('/api/meeting-bots').get_json()['bots'][0]
    assert listed['state'] == 'done' and listed['recording_id'] == rec.id


def test_the_participants_are_stored_before_the_transcription_is_queued(users, vexa, monkeypatch):
    uid = users()
    bot_id = _send(uid, url=MEET_URL).get_json()['bot']['id']
    key = 'p_0123456789abcdef01234567'
    vexa.routes[('GET', '/meetings/4242')] = {**VEX['completed'], 'retained_context_status': 'recorded', 'retained_context': {
        'schema_version': 1, 'truncated': False, 'participants_dropped': 0, 'speaker_events_dropped': 0,
        'participants': [{'participant_key': key, 'display_name': 'Bea Room', 'identity_quality': 'ephemeral',
                          'first_seen_at': '2025-12-05T14:01:00.000Z', 'last_seen_at': '2025-12-05T14:40:00.000Z'}],
        'speaker_events': [
            {'seq': 1, 'participant_key': key, 'kind': 'started_speaking', 'at': '2025-12-05T14:01:04.000Z',
             'source': 'dom-outline'},
            {'seq': 2, 'participant_key': key, 'kind': 'stopped_speaking', 'at': '2025-12-05T14:01:09.500Z',
             'source': 'dom-outline'}]}}
    vexa.routes[('GET', '/recordings')] = VEX['recordings']
    vexa.routes[('GET', '/recordings/901/master')] = VEX['master']
    vexa.routes[('GET', '/recordings/901/media/77/raw?type=audio&download=1')] = FakeResponse(200, b'RIFF' + bytes(60))
    seen = []

    def ingest(*, existing_recording, **_):
        db.session.refresh(existing_recording)
        seen.append(existing_recording.meeting_speakers)
        return {}, 202
    monkeypatch.setattr('src.api.recordings.ingest_uploaded_recording', ingest)
    with app.app_context():
        service.poll_once()
        rec = db.session.get(Recording, _bot(bot_id).recording_id)
        service.run_fetch(rec, {'meeting_bot_id': bot_id})
    assert seen == [{'version': 1, 'source': 'vexa', 'timed': True, 'unknown': [],
                     'participants': [{'name': 'Bea Room', 'turns': [[4.0, 9.5]]}]}]


@pytest.mark.parametrize('replay_on', [False, True])
def test_meeting_audio_the_user_already_uploaded_still_fills_the_bot_recording(users, provider, mp3, replay_on):
    """replay_duplicate_uploads never applies to a bot: its recording exists
    before the audio does, and a replay would leave it STITCHING for good."""
    import io
    from tests.duplicate_replay_support import replay_setting
    uid = users()
    with replay_setting(replay_on):
        uploaded = _client(uid).post('/upload', data={'file': (io.BytesIO(mp3), 'meeting.mp3')},
                                     content_type='multipart/form-data')
        assert uploaded.status_code == 202, uploaded.get_data(as_text=True)
        uploaded_id = uploaded.get_json()['id']
        bot_id = _send(uid, title='Board meeting').get_json()['bot']['id']
        assert _post_attendee_webhook(ATT['webhook_recording']).status_code == 200
        _ended(provider, mp3)
        assert _post_attendee_webhook(ATT['webhook_ended']).status_code == 200
        with app.app_context():
            rec_id = _bot(bot_id).recording_id
            assert rec_id != uploaded_id
            job = _run_job(rec_id)
            assert job.status == 'completed', job.error_message
            rec = db.session.get(Recording, rec_id)
            assert rec.status in ('QUEUED', 'PENDING') and rec.audio_path
            assert rec.file_hash == db.session.get(Recording, uploaded_id).file_hash
            assert rec.title == 'Board meeting'
            assert _bot(bot_id).state == 'done'
            assert Recording.query.filter_by(user_id=uid).count() == 2


def test_notes_written_in_the_meeting_become_the_notes_of_the_recording(users, provider, mp3):
    uid = users()
    bot_id = _send(uid, title='Board meeting').get_json()['bot']['id']
    saved = _client(uid).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': '- budget\n- hiring'})
    assert saved.status_code == 200 and saved.get_json()['bot']['notes'] == '- budget\n- hiring'
    # Another user cannot write them; a body without notes and a text too long are refused
    assert _client(users()).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'x'}).status_code == 404
    assert _client(uid).put(f'/api/meeting-bots/{bot_id}/notes', json={}).status_code == 400
    too_long = _client(uid).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'x' * 100_001})
    assert too_long.status_code == 400 and too_long.get_json()['code'] == 'field_too_long'

    _post_attendee_webhook(ATT['webhook_recording'])
    _ended(provider, mp3)
    _post_attendee_webhook(ATT['webhook_ended'])
    with app.app_context():
        rec_id = _bot(bot_id).recording_id
        # Until the audio is stored the notes can still change
        assert _client(uid).put(f'/api/meeting-bots/{bot_id}/notes',
                                json={'notes': '- budget\n- hiring\n- offsite'}).status_code == 200
        assert _run_job(rec_id).status == 'completed'
        assert db.session.get(Recording, rec_id).notes == '- budget\n- hiring\n- offsite'
    # Once the recording holds them, the notes of the bot are closed
    closed = _client(uid).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'late'})
    assert closed.status_code == 409 and closed.get_json()['code'] == 'meeting_notes_closed'


def test_the_default_title_is_a_placeholder_the_title_step_replaces(users, provider, mp3):
    from src.utils.titles import is_placeholder_title
    uid = users()
    bot_id = _send(uid).get_json()['bot']['id']
    _post_attendee_webhook(ATT['webhook_recording'])
    _ended(provider, mp3)
    _post_attendee_webhook(ATT['webhook_ended'])
    with app.app_context():
        rec = db.session.get(Recording, _bot(bot_id).recording_id)
        _run_job(rec.id)
        rec = db.session.get(Recording, rec.id)
        assert rec.title.startswith('Teams meeting 2026-12-05 ')
        assert rec.title_source is None and is_placeholder_title(rec.title, rec.original_filename)


def test_an_expired_download_is_retried_and_a_bad_file_fails(users, provider, mp3):
    from src.services.meeting_bots.service import MeetingBotFetchError, run_fetch
    uid = users()
    bot_id = _send(uid).get_json()['bot']['id']
    _post_attendee_webhook(ATT['webhook_recording'])
    _ended(provider, mp3)
    url = ATT['recording_url']['url']
    provider.routes[('GET', url)] = FakeResponse(403, b'expired')
    _post_attendee_webhook(ATT['webhook_ended'])
    with app.app_context():
        rec = db.session.get(Recording, _bot(bot_id).recording_id)
        with pytest.raises(MeetingBotFetchError) as failed:
            run_fetch(rec, {'meeting_bot_id': bot_id})
        assert not failed.value.permanent
        provider.routes[('GET', url)] = FakeResponse(200, b'ID3', headers={'Content-Length': '999'})
        with pytest.raises(MeetingBotFetchError) as failed:
            run_fetch(rec, {'meeting_bot_id': bot_id})
        assert not failed.value.permanent
        provider.routes[('GET', url)] = FakeResponse(200, b'this is not audio at all' * 50)
        with pytest.raises(MeetingBotFetchError) as failed:
            run_fetch(rec, {'meeting_bot_id': bot_id})
        assert failed.value.permanent
        # The job queue marks the placeholder FAILED; the next poll fails the bot.
        from src.services.recording_outcome import mark_failed
        rec = db.session.get(Recording, rec.id)
        mark_failed(rec, 'x')
        db.session.commit()
        service.poll_once()
        assert (_bot(bot_id).state, _bot(bot_id).failure_reason) == ('failed', 'provider_error')


def test_a_job_for_another_bot_touches_nothing(users, provider, mp3):
    from src.services.meeting_bots.service import MeetingBotTargetMismatch, run_fetch
    uid = users()
    bot_id = _send(uid).get_json()['bot']['id']
    _post_attendee_webhook(ATT['webhook_recording'])
    _ended(provider, mp3)
    _post_attendee_webhook(ATT['webhook_ended'])
    with app.app_context():
        rec = db.session.get(Recording, _bot(bot_id).recording_id)
        with pytest.raises(MeetingBotTargetMismatch):
            run_fetch(rec, {'meeting_bot_id': bot_id + 100000})


# --- Privacy ----------------------------------------------------------------------------

def test_no_answer_log_line_webhook_or_audit_row_holds_the_url_or_the_handle(users, provider, mp3, caplog):
    uid = users()
    with app.app_context():
        db.session.add(Webhook(user_id=uid, name='hook', url='https://hooks.example.test/in',
                               events=json.dumps(['meeting_bot.started', 'meeting_bot.recording',
                                                  'meeting_bot.ended', 'meeting_bot.failed'])))
        db.session.commit()
    caplog.set_level(logging.DEBUG)
    answers = []
    created = _send(uid, notice=True)
    answers.append(created.get_data(as_text=True))
    bot_id = created.get_json()['bot']['id']
    _post_attendee_webhook(ATT['webhook_recording'])
    answers.append(_client(uid).get('/api/meeting-bots').get_data(as_text=True))
    answers.append(_client(uid).get('/api/meeting-bots/config').get_data(as_text=True))
    _ended(provider, mp3)
    _post_attendee_webhook(ATT['webhook_ended'])
    with app.app_context():
        rec = db.session.get(Recording, _bot(bot_id).recording_id)
        _run_job(rec.id)
        audit.flush()
        payloads = [d.payload for d in WebhookDelivery.query.join(Webhook).filter(Webhook.user_id == uid).all()]
        events = [json.loads(p)['type'] for p in payloads]
        assert events == ['meeting_bot.started', 'meeting_bot.recording', 'meeting_bot.ended']
        details = [str(e.details) for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        assert _bot(bot_id).meeting_url is None
    answers.append(_client(uid).get('/api/meeting-bots').get_data(as_text=True))
    for secret in (PASSCODE, 'teams.live.com', HANDLE, 'X-Amz-Signature'):
        for text in answers + payloads + details + [caplog.text]:
            assert secret not in text, (secret, text[:200])


def test_ended_bots_are_removed_after_seven_days(users, provider):
    uid = users()
    with app.app_context():
        old = MeetingBot(user_id=uid, provider='attendee', provider_handle='bot_old', platform='zoom',
                         bot_name='Speakr recorder', state='done', meeting_url='https://zoom.us/j/81234567890',
                         ended_at=datetime.utcnow() - timedelta(days=8))
        recent = MeetingBot(user_id=uid, provider='attendee', provider_handle='bot_new', platform='zoom',
                            bot_name='Speakr recorder', state='failed', meeting_url='https://zoom.us/j/81234567890',
                            ended_at=datetime.utcnow() - timedelta(days=1))
        db.session.add_all([old, recent])
        db.session.commit()
        old_id, recent_id = old.id, recent.id
        service.purge()
        assert _bot(old_id) is None
        assert _bot(recent_id).meeting_url is None


def test_preferences_set_the_default_name_and_notice(users, provider):
    uid = users()
    client = _client(uid)
    saved = client.put('/api/meeting-bots/preferences', json={'bot_name': 'Ana notetaker', 'notice': False})
    assert saved.status_code == 200
    assert (saved.get_json()['default_name'], saved.get_json()['notice_default']) == ('Ana notetaker', False)
    assert client.put('/api/meeting-bots/preferences', json={'bot_name': 'Ana'}).get_json()['code'] == 'invalid_name'
    assert client.put('/api/meeting-bots/preferences', json={'bot_name': ''}).get_json()['default_name'] == \
        'Speakr recorder'


def test_admin_test_connection(users, provider):
    assert _client(users()).post('/admin/meeting-bots/test').status_code == 403
    admin = users(is_admin=True)
    answer = _client(admin).post('/admin/meeting-bots/test')
    assert answer.status_code == 200
    body = answer.get_json()
    assert body['success'] is True and body['provider'] == 'attendee' and 'Attendee' in body['message']
    provider.routes[('GET', '/api/v1/bots')] = FakeResponse(401, {'detail': 'bad key'})
    refused = _client(admin).post('/admin/meeting-bots/test')
    assert refused.status_code == 502 and set(refused.get_json()) == {'error', 'code'}
    assert refused.get_json()['code'] == 'provider_error'


def test_config_names_the_provider_to_admins_without_the_permission(users, provider):
    admin, plain = users(False, is_admin=True), users(False)
    answer = _client(admin).get('/api/meeting-bots/config').get_json()
    assert answer['enabled'] is False and answer['provider'] == 'attendee'
    assert _client(plain).get('/api/meeting-bots/config').get_json()['provider'] is None
    allowed = _client(users()).get('/api/meeting-bots/config').get_json()
    assert allowed['notice_default'] is True and allowed['default_name'] == 'Speakr recorder'
    assert 'recorder' in allowed['recorder_words']['en']


def test_the_account_form_saves_the_meeting_bot_defaults_only_when_shown(users):
    uid = users()
    client = _client(uid)
    form = {'preferences_form': '1', 'ui_language': 'en', 'meeting_bot_shown': '1',
            'meeting_bot_name': 'Ana notetaker'}
    client.post('/account', data=form, headers={'X-Requested-With': 'XMLHttpRequest'})
    with app.app_context():
        user = db.session.get(User, uid)
        assert (user.meeting_bot_name, user.meeting_bot_notice) == ('Ana notetaker', False)
    client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'},
                headers={'X-Requested-With': 'XMLHttpRequest'})
    with app.app_context():
        user = db.session.get(User, uid)
        assert (user.meeting_bot_name, user.meeting_bot_notice) == ('Ana notetaker', False)
    refused = client.post('/account', data=dict(form, meeting_bot_name='Ana', meeting_bot_notice='on'),
                          headers={'X-Requested-With': 'XMLHttpRequest'})
    assert refused.status_code == 400 and refused.get_json()['code'] == 'invalid_name'
    client.post('/account', data=dict(form, meeting_bot_name='', meeting_bot_notice='on'),
                headers={'X-Requested-With': 'XMLHttpRequest'})
    with app.app_context():
        user = db.session.get(User, uid)
        assert (user.meeting_bot_name, user.meeting_bot_notice) == (None, True)


def test_admin_grants_the_permission(users):
    admin, uid = users(is_admin=True), users(False)
    answer = _client(admin).put(f'/admin/users/{uid}', json={'can_use_meeting_bot': True})
    assert answer.status_code == 200 and answer.get_json()['can_use_meeting_bot'] is True
    with app.app_context():
        assert db.session.get(User, uid).can_use_meeting_bot is True


def test_the_jobs_overview_counts_active_bots_on_the_convert_card(users, provider):
    admin = users(is_admin=True)
    _send(users())
    cards = _client(admin).get('/admin/jobs/overview').get_json()['queues']
    convert = next(card for card in cards if card['name'] == 'convert')
    assert convert['meeting_bots'] >= 1 and 'meeting_bot_fetch' in convert['job_types']
