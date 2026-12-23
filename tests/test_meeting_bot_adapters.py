"""Meeting-bot adapters against recorded provider answers, the link check and the name rule.

No network: tests/meeting_bot_support.py answers with the shapes recorded
from Attendee v1.111.0 and Vexa v0.13.4 (tests/fixtures/meeting_bots/).
"""

import base64
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services.meeting_bots import branding
from src.services.meeting_bots.attendee import AttendeeAdapter
from src.services.meeting_bots.base import NotReady, ProviderError
from src.services.meeting_bots.platforms import MeetingUrlError, detect_platform
from src.services.meeting_bots.vexa import VexaAdapter
from tests.meeting_bot_support import (
    API_KEY, API_URL, SECRET, FakeResponse, FakeSession, attendee_signature, recorded, stub_download_dns,
    vexa_headers,
)

ATT = recorded('attendee')
VEX = recorded('vexa')
HANDLE = ATT['create']['id']


@pytest.fixture(autouse=True)
def _download_dns(monkeypatch):
    # The host of a download URL is resolved before the URL is fetched; the
    # names of the tests resolve here with no network (stub_download_dns).
    stub_download_dns(monkeypatch)


# --- Links ---------------------------------------------------------------------

@pytest.mark.parametrize('url, platform', [
    ('https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=%7b%22Tid%22%3a%221%22%7d', 'teams'),
    ('https://teams.live.com/meet/9876543210123?p=SecretPass', 'teams'),
    ('https://us02web.zoom.us/j/81234567890?pwd=AbCdEf123', 'zoom'),
    ('https://zoom.us/j/81234567890', 'zoom'),
    ('https://meet.google.com/abc-defg-hij', 'google_meet'),
    ('https://acme.webex.com/meet/jdoe', 'webex'),
    ('https://acme.webex.com/acme/j.php?MTID=m123', 'webex'),
    ('  https://meet.google.com/abc-defg-hij  ', 'google_meet'),
])
def test_known_platform_links_are_accepted(url, platform):
    assert detect_platform(url) == platform


@pytest.mark.parametrize('url, code', [
    ('http://meet.google.com/abc-defg-hij', 'invalid_url'),
    ('ftp://zoom.us/j/81234567890', 'invalid_url'),
    ('meet.google.com/abc-defg-hij', 'invalid_url'),
    ('https://user:pw@zoom.us/j/81234567890', 'invalid_url'),
    ('https://zoom.us@169.254.169.254/j/81234567890', 'invalid_url'),
    ('https://169.254.169.254/latest/meta-data', 'unsupported_host'),
    ('https://127.0.0.1/j/81234567890', 'unsupported_host'),
    ('https://[::1]/j/81234567890', 'unsupported_host'),
    ('https://localhost/j/81234567890', 'unsupported_host'),
    ('https://zoom.us.evil.test/j/81234567890', 'unsupported_host'),
    ('https://evilzoom.us/j/81234567890', 'unsupported_host'),
    ('https://meet.google.com.evil.test/abc-defg-hij', 'unsupported_host'),
    ('https://zoom.us:8443/j/81234567890', 'unsupported_host'),
    ('https://zoom.us./j/81234567890', 'unsupported_host'),
    ('https://example.com/meeting', 'unsupported_host'),
    ('https://slack.com/huddle/T1/C1', 'unsupported_host'),
    ('https://zoom.us/', 'invalid_url'),
    ('https://meet.google.com/', 'invalid_url'),
    ('https://zoom.us/j/81234567890\\@evil.test', 'invalid_url'),
    ('https://zoom.us/j/8123 4567890', 'invalid_url'),
    ('https://zoom.us/j/81234567890' + 'a' * 3000, 'invalid_url'),
    ('', 'invalid_url'),
    (None, 'invalid_url'),
    (123, 'invalid_url'),
])
def test_other_links_are_refused(url, code):
    with pytest.raises(MeetingUrlError) as refused:
        detect_platform(url)
    assert refused.value.code == code
    # The refusal never repeats the link (a passcode stays out of logs and answers).
    assert str(refused.value) == code


# --- Names -----------------------------------------------------------------------

@pytest.mark.parametrize('name, platform', [
    ('Speakr recorder', 'teams'),
    ("Ana's Notetaker", 'teams'),
    ('Aufnahme für Team', 'zoom'),
    ('Grabación de Ana', 'google_meet'),
    ('Grabando a Ana', 'zoom'),
    ('Ana\u0301 recorder', 'teams'),
    ('录音助手', 'zoom'),
    ('Recording bot @ACME', 'teams'),
])
def test_names_with_a_recorder_word_are_accepted(name, platform):
    assert branding.name_error(name, platform) is None


@pytest.mark.parametrize('name, platform', [
    ('', 'zoom'),
    ('   ', 'zoom'),
    ('Ana', 'zoom'),
    ('Speakr', 'google_meet'),
    ('Speakr recorder!', 'teams'),
    ('Speakr recorder (Ana)', 'teams'),
    ('recorder ' + 'x' * 100, 'zoom'),
    ('recorder \U0001F600', 'zoom'),
    (None, 'zoom'),
])
def test_names_without_the_word_or_with_refused_characters_are_refused(name, platform):
    assert branding.name_error(name, platform) == 'invalid_name'


def test_the_recorder_words_come_from_every_locale_file():
    """One list per interface language in the locale files (top-level
    recorderWords); the server accepts a word of any of them."""
    from src.utils.localization import available_languages
    words = branding.recorder_words()
    assert set(words) == set(available_languages())
    assert all(words[lang] for lang in words)
    assert 'recorder' in branding.all_recorder_words() and '录音' in branding.all_recorder_words()


def test_the_page_rule_uses_the_same_words():
    """The page's word lists, where it keeps its own copy, are those of the
    locale files, so the two rules cannot drift."""
    import re
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'static', 'js', 'modules', 'utils', 'meeting-bot.js')
    source = open(path, encoding='utf-8').read()
    block = re.search(r'RECORDER_WORDS\s*=\s*\{(.*?)\};', source, re.S)
    if block is None:
        return  # the page reads the locale files itself
    page = {}
    for lang, listed in re.findall(r"'?([\w-]+)'?\s*:\s*\[([^\]]*)\]", block.group(1)):
        page[lang] = tuple(re.findall(r"'([^']*)'", listed))
    assert page == branding.recorder_words()


def test_the_picture_is_a_png_of_640_by_360():
    data = branding.picture_bytes()
    assert data[:8] == b'\x89PNG\r\n\x1a\n'
    width, height = int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    assert (width, height) == (640, 360)


# --- Attendee -------------------------------------------------------------------------

def _attendee(routes=None, secret=SECRET, callback=None):
    session = FakeSession(routes)
    return AttendeeAdapter(API_URL, API_KEY, webhook_secret=secret, callback_url=callback, session=session), session


def test_attendee_create_sends_audio_only_without_transcription():
    adapter, session = _attendee({('POST', '/api/v1/bots'): FakeResponse(201, ATT['create'])})
    created = adapter.create_bot('https://meet.google.com/abc-defg-hij', 'google_meet', 'Speakr recorder', 'Notice',
                                 image=b'PNGDATA', max_seconds=600,)
    assert created.handle == HANDLE
    assert created.status.state == 'joining'
    call = session.calls[0]
    assert call['headers']['Authorization'] == f'Token {API_KEY}'
    body = call['json']
    assert body['recording_settings'] == {'format': 'mp3'}
    assert body['transcription_settings'] == {'enabled': False}
    assert body['bot_chat_message'] == {'to': 'everyone', 'message': 'Notice'}
    assert body['bot_image'] == {'type': 'image/png', 'data': base64.b64encode(b'PNGDATA').decode()}
    assert body['automatic_leave_settings'] == {'max_uptime_seconds': 600}
    assert 'webhooks' not in body


def test_attendee_create_names_the_webhook_when_speakr_has_an_address():
    adapter, session = _attendee({('POST', '/api/v1/bots'): FakeResponse(201, ATT['create'])},
                                 callback='https://speakr.test/api/meeting-bots/webhook/attendee')
    adapter.create_bot('https://zoom.us/j/81234567890', 'zoom', 'Speakr recorder', None)
    assert session.calls[0]['json']['webhooks'] == [
        {'url': 'https://speakr.test/api/meeting-bots/webhook/attendee', 'triggers': ['bot.state_change']}]
    assert 'bot_chat_message' not in session.calls[0]['json']


@pytest.mark.parametrize('handle', ['a/b', '../bots', 'a?admin=1', 'a b', 'x' * 256])
def test_handle_with_slash_is_rejected(handle):
    adapter, _ = _attendee({('POST', '/api/v1/bots'): FakeResponse(201, dict(ATT['create'], id=handle))})
    with pytest.raises(ProviderError):
        adapter.create_bot('https://zoom.us/j/81234567890', 'zoom', 'Speakr recorder', None)


def test_handle_is_encoded_in_path(tmp_path):
    # A handle stored before ingestion validation existed must still not be
    # able to change the requested path: every bot path encodes it.
    url = ATT['recording_url']['url']
    adapter, session = _attendee({
        ('GET', '/api/v1/bots/a%20b'): ATT['create'],
        ('POST', '/api/v1/bots/a%20b/leave'): {},
        ('GET', '/api/v1/bots/a%20b/recording'): ATT['recording_url'],
        ('GET', url): FakeResponse(200, b'ID3' + b'\x00' * 100),
    })
    adapter.bot_state('a b')
    adapter.leave('a b')
    assert adapter.fetch_audio('a b', str(tmp_path / 'a.part')) == '.mp3'
    adapter.recording_started_at('a b')
    paths = [call['url'] for call in session.calls[:2]] + [session.calls[2]['url'], session.calls[4]['url']]
    assert all(path.endswith('/api/v1/bots/a%20b') or '/api/v1/bots/a%20b/' in path for path in paths)
    assert all('a b' not in path and '/a/b' not in path for path in paths)


def test_valid_handle_still_works():
    handle = '123e4567-e89b-12d3-a456-426614174000'
    adapter, session = _attendee({('POST', '/api/v1/bots'): FakeResponse(201, dict(ATT['create'], id=handle)),
                                  ('GET', f'/api/v1/bots/{handle}'): ATT['create']})
    created = adapter.create_bot('https://zoom.us/j/81234567890', 'zoom', 'Speakr recorder', None)
    assert created.handle == handle
    assert adapter.bot_state(handle).state == 'joining'
    assert session.calls[-1]['url'].endswith(f'/api/v1/bots/{handle}')


@pytest.mark.parametrize('answer, state, ready, reason', [
    ('create', 'joining', False, None),
    ('waiting_room', 'waiting_room', False, None),
    ('recording', 'recording', False, None),
    ('post_processing', 'processing', False, None),
    ('ended', 'processing', True, None),
    ('denied', 'failed', False, 'not_admitted'),
])
def test_attendee_states(answer, state, ready, reason):
    adapter, _ = _attendee({('GET', f'/api/v1/bots/{HANDLE}'): ATT[answer]})
    status = adapter.bot_state(HANDLE)
    assert (status.state, status.recording_ready, status.failure_reason) == (state, ready, reason)


def test_attendee_recording_start_comes_from_the_join():
    adapter, _ = _attendee({('GET', f'/api/v1/bots/{HANDLE}'): ATT['recording']})
    assert adapter.bot_state(HANDLE).recording_started_at.isoformat() == '2026-12-05T14:01:00'


def test_attendee_fetch_downloads_the_short_lived_url_at_once(tmp_path):
    url = ATT['recording_url']['url']
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): ATT['recording_url'],
                                  ('GET', url): FakeResponse(200, b'ID3' + b'\x00' * 100)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(HANDLE, str(dest)) == '.mp3'
    assert dest.read_bytes()[:3] == b'ID3'
    assert session.calls[-1]['url'] == url


def test_attendee_fetch_before_the_recording_exists_is_not_ready(tmp_path):
    adapter, _ = _attendee({})
    with pytest.raises(NotReady):
        adapter.fetch_audio(HANDLE, str(tmp_path / 'a.part'))


def test_attendee_expired_download_is_a_temporary_error(tmp_path):
    url = ATT['recording_url']['url']
    adapter, _ = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): ATT['recording_url'],
                            ('GET', url): FakeResponse(403, b'<Error>Request has expired</Error>')})
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(tmp_path / 'a.part'))
    assert not failed.value.permanent
    assert 'X-Amz' not in str(failed.value) and 's3.example' not in str(failed.value)


def test_attendee_partial_download_is_a_temporary_error(tmp_path):
    url = ATT['recording_url']['url']
    adapter, _ = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): ATT['recording_url'],
                            ('GET', url): FakeResponse(200, b'ID3' * 10, headers={'Content-Length': '5000'})})
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(tmp_path / 'a.part'))
    assert not failed.value.permanent and 'incomplete' in str(failed.value)


@pytest.mark.parametrize('url', [
    'https://user:pw@93.184.216.34/recording.mp3',
    'ftp://93.184.216.34/recording.mp3',
    'https://[::1/secret',
    'https://93.184.216.34:99999/recording.mp3',
])
def test_download_rejects_malformed_url(tmp_path, url):
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': url},
                                  ('GET', url): FakeResponse(200, b'SECRET')})
    dest = tmp_path / 'a.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(dest))
    assert failed.value.permanent
    assert not dest.exists()
    assert url not in [call['url'] for call in session.calls]
    assert '93.184' not in str(failed.value) and 'pw' not in str(failed.value)


@pytest.mark.parametrize('url', [
    'http://10.0.0.5:9000/recordings/a.mp3?X-Amz-Signature=abc',
    'http://192.168.68.79:9000/recordings/a.mp3',
    'http://172.18.0.3/recordings/a.mp3',
    'http://minio:9000/recordings/a.mp3?X-Amz-Signature=abc',
    'http://internal.test/recordings/a.mp3',
    'http://127.0.0.1:9000/recordings/a.mp3',
    'http://localhost:9000/recordings/a.mp3',
    'http://[::1]:9000/recordings/a.mp3',
    'http://93.184.216.34/recordings/a.mp3',
    'https://10.0.0.5/recordings/a.mp3',
    # A name that does not resolve here is left to the request (or a proxy).
    'http://unresolvable.test/recordings/a.mp3',
])
def test_download_from_storage_on_a_private_address_over_http_works(tmp_path, url):
    # A self-hosted Attendee whose storage is on the LAN, the Docker network
    # or the same host hands out such links.
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': url},
                                  ('GET', url): FakeResponse(200, b'ID3' + b'\x00' * 10)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(HANDLE, str(dest)) == '.mp3'
    assert dest.read_bytes()[:3] == b'ID3'
    assert session.calls[-1]['url'] == url
    assert session.calls[-1]['allow_redirects'] is False
    # The storage host gets no API key and no credentials.
    assert session.calls[-1]['headers'] == {} and session.calls[-1]['auth'] is None


METADATA_URLS = [
    'http://169.254.169.254/latest/meta-data/iam/security-credentials/',
    'https://169.254.169.254/latest/meta-data/',
    'http://169.254.169.254./latest/meta-data/',
    'http://[fd00:ec2::254]/latest/meta-data/',
    'http://metadata.google.internal/computeMetadata/v1/',
    'http://METADATA.google.internal./computeMetadata/v1/',
    'http://100.100.100.200/latest/meta-data/',
    'http://192.0.0.192/latest/',
    'http://[fd20:ce::254]/computeMetadata/v1/',
    # The link-local range in general.
    'http://169.254.10.10/a.mp3',
    'http://[fe80::1]/a.mp3',
    # IPv6 forms that hold the IPv4 address.
    'http://[::ffff:169.254.169.254]/latest/',
    'http://[64:ff9b::a9fe:a9fe]/latest/',
    'http://[2002:a9fe:a9fe::1]/latest/',
    # A name that resolves to a metadata address, alone or among others.
    'http://metadata-by-name.test/latest/',
    'https://two-answers.test/latest/',
]


@pytest.mark.parametrize('url', METADATA_URLS)
def test_download_from_a_metadata_or_link_local_address_is_refused(tmp_path, url):
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': url},
                                  ('GET', url): FakeResponse(200, b'SECRET')})
    dest = tmp_path / 'a.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(dest))
    assert failed.value.permanent and 'refused' in str(failed.value)
    assert not dest.exists()
    assert url not in [call['url'] for call in session.calls]
    assert '169.254' not in str(failed.value) and 'metadata' not in str(failed.value)


@pytest.mark.parametrize('target', METADATA_URLS)
def test_download_does_not_follow_a_redirect_to_a_metadata_address(tmp_path, target):
    raw = API_URL + '/recordings/901/media/77/raw?type=audio&download=1'
    adapter, session = _vexa({('GET', '/recordings'): VEX['recordings'],
                              ('GET', '/recordings/901/master'): VEX['master'],
                              ('GET', raw): FakeResponse(302, b'', headers={'Location': target}),
                              ('GET', target): FakeResponse(200, b'SECRET')})
    dest = tmp_path / 'a.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(VEXA_HANDLE, str(dest))
    assert failed.value.permanent and 'refused' in str(failed.value)
    assert not dest.exists()
    assert session.calls[-1]['url'] == raw
    assert target not in [call['url'] for call in session.calls]


@pytest.mark.parametrize('target', [
    'http://vexa-lite-storage:7070/vexa/recordings/7/901/master.wav?X-Amz-Signature=abc',
    'http://172.19.0.4:7070/vexa/recordings/7/901/master.wav',
    'http://192.168.68.79:9000/vexa/master.wav',
    'http://127.0.0.1:9000/vexa/master.wav',
    'https://storage.example.com/vexa/master.wav?X-Amz-Signature=abc',
])
def test_a_redirect_from_the_provider_to_its_storage_works_and_gets_no_credentials(tmp_path, target):
    # Vexa with credentials in its address, answering the raw file with a
    # redirect to its storage on the Docker network.
    session = FakeSession()
    adapter = VexaAdapter('http://proxyuser:proxypw@bots.test:8000', API_KEY, webhook_secret=SECRET,
                          session=session)
    raw = API_URL + '/recordings/901/media/77/raw?type=audio&download=1'
    session.routes.update({('GET', '/recordings'): VEX['recordings'],
                           ('GET', '/recordings/901/master'): VEX['master'],
                           ('GET', raw): FakeResponse(302, b'', headers={'Location': target}),
                           ('GET', target): FakeResponse(200, b'RIFF' + b'\x00' * 60)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(VEXA_HANDLE, str(dest)) == '.wav'
    assert dest.read_bytes()[:4] == b'RIFF'
    first, second = session.calls[-2], session.calls[-1]
    assert (first['url'], second['url']) == (raw, target)
    assert first['headers'] == {'X-API-Key': API_KEY} and first['auth'] == ('proxyuser', 'proxypw')
    assert second['headers'] == {} and second['auth'] is None
    assert first['allow_redirects'] is False and second['allow_redirects'] is False


@pytest.mark.parametrize('target, on_provider', [
    # A relative redirect and one to the same origin stay on the provider.
    ('/files/901.wav', True),
    ('http://bots.test:8000/files/901.wav', True),
    ('http://BOTS.test.:8000/files/901.wav', True),
    # Another host, another port or another scheme is another origin.
    ('http://other.test:8000/files/901.wav', False),
    ('http://bots.test:9000/files/901.wav', False),
    ('http://bots.test/files/901.wav', False),
    ('https://bots.test:8000/files/901.wav', False),
    ('http://bots.test.evil.example:8000/files/901.wav', False),
    ('http://evil.example:8000/bots.test:8000/901.wav', False),
])
def test_credentials_never_leave_the_provider_origin(tmp_path, target, on_provider):
    session = FakeSession()
    adapter = VexaAdapter('http://proxyuser:proxypw@bots.test:8000', API_KEY, session=session)
    raw = API_URL + '/recordings/901/media/77/raw?type=audio&download=1'
    absolute = target if '://' in target else API_URL + target
    session.routes.update({('GET', '/recordings'): VEX['recordings'],
                           ('GET', '/recordings/901/master'): VEX['master'],
                           ('GET', raw): FakeResponse(302, b'', headers={'Location': target}),
                           ('GET', absolute): FakeResponse(200, b'RIFF' + b'\x00' * 60)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(VEXA_HANDLE, str(dest)) == '.wav'
    last = session.calls[-1]
    assert last['url'] == absolute
    if on_provider:
        assert last['headers'] == {'X-API-Key': API_KEY} and last['auth'] == ('proxyuser', 'proxypw')
    else:
        assert last['headers'] == {} and last['auth'] is None
    # Every call that has the key or the credentials goes to the provider.
    for call in session.calls:
        if (call['headers'] or {}).get('X-API-Key') or call['auth']:
            assert call['url'].lower().startswith(('http://bots.test:8000/', 'http://bots.test.:8000/'))


def test_credentials_stay_on_the_provider_origin_with_the_real_http_client(tmp_path):
    """The same with the requests library and two servers on this host: the
    provider (with credentials in its address) redirects the raw file to a
    storage server on another port, which gets neither the API key nor the
    credentials, and the redirect is followed by the adapter, not by requests."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {'provider': [], 'storage': []}
    audio = b'RIFF' + b'\x00' * 60

    class Storage(BaseHTTPRequestHandler):
        def do_GET(self):
            seen['storage'].append(dict(self.headers))
            self.send_response(200)
            self.send_header('Content-Length', str(len(audio)))
            self.end_headers()
            self.wfile.write(audio)

        def log_message(self, *args):
            pass

    storage = HTTPServer(('127.0.0.1', 0), Storage)

    class Provider(BaseHTTPRequestHandler):
        def do_GET(self):
            seen['provider'].append(dict(self.headers))
            path = self.path.split('?')[0]
            if path == '/recordings':
                body = json.dumps(VEX['recordings']).encode()
            elif path == '/recordings/901/master':
                body = json.dumps(VEX['master']).encode()
            elif path == '/recordings/901/media/77/raw':
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{storage.server_port}/vexa/master.wav')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            else:
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    provider = HTTPServer(('127.0.0.1', 0), Provider)
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (provider, storage)]
    for thread in threads:
        thread.start()
    try:
        adapter = VexaAdapter(f'http://proxyuser:proxypw@127.0.0.1:{provider.server_port}', API_KEY)
        dest = tmp_path / 'a.part'
        assert adapter.fetch_audio(VEXA_HANDLE, str(dest)) == '.wav'
        assert dest.read_bytes() == audio
    finally:
        for server in (provider, storage):
            server.shutdown()
            server.server_close()
    assert len(seen['provider']) == 3 and len(seen['storage']) == 1
    for headers in seen['provider']:
        assert headers.get('X-API-Key') == API_KEY
        assert headers.get('Authorization') == 'Basic ' + base64.b64encode(b'proxyuser:proxypw').decode()
    lowered = {name.lower(): value for name, value in seen['storage'][0].items()}
    assert 'x-api-key' not in lowered and 'authorization' not in lowered
    assert API_KEY not in ' '.join(lowered.values()) and 'proxypw' not in ' '.join(lowered.values())


def test_attendee_download_gets_no_api_key(tmp_path):
    url = ATT['recording_url']['url']
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): ATT['recording_url'],
                                  ('GET', url): FakeResponse(200, b'ID3' + b'\x00' * 100)})
    assert adapter.fetch_audio(HANDLE, str(tmp_path / 'a.part')) == '.mp3'
    assert session.calls[0]['headers']['Authorization'] == f'Token {API_KEY}'
    assert session.calls[-1]['url'] == url
    assert session.calls[-1]['headers'] == {} and session.calls[-1]['auth'] is None


def test_download_refuses_a_redirect_without_a_target(tmp_path):
    start = 'https://s3.example.test/recording.mp3'
    adapter, _ = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': start},
                            ('GET', start): FakeResponse(302, b'')})
    dest = tmp_path / 'a.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(dest))
    assert failed.value.status == 302 and not dest.exists()


def test_download_follows_at_most_five_redirects(tmp_path):
    from src.services.meeting_bots.base import MAX_DOWNLOAD_REDIRECTS
    assert MAX_DOWNLOAD_REDIRECTS == 5
    hops = [f'https://s3.example.test/hop{n}.mp3' for n in range(8)]

    def chain(length):
        routes = {('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': hops[0]}}
        for n in range(length):
            routes[('GET', hops[n])] = FakeResponse(302, b'', headers={'Location': hops[n + 1]})
        routes[('GET', hops[length])] = FakeResponse(200, b'ID3' + b'\x00' * 10)
        return _attendee(routes)

    adapter, session = chain(5)
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(HANDLE, str(dest)) == '.mp3'
    assert [call['url'] for call in session.calls[1:]] == hops[:6]
    adapter, session = chain(6)
    dest = tmp_path / 'b.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(dest))
    assert failed.value.permanent and 'redirected too many times' in str(failed.value)
    assert not dest.exists()
    assert hops[6] not in [call['url'] for call in session.calls]


def test_download_allows_public_https(tmp_path):
    url = 'https://downloads.example.test/recording.mp3'
    adapter, session = _attendee({('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': url},
                                  ('GET', url): FakeResponse(200, b'ID3' + b'\x00' * 10)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(HANDLE, str(dest)) == '.mp3'
    assert dest.read_bytes()[:3] == b'ID3'
    assert session.calls[-1]['allow_redirects'] is False


def test_download_follows_a_redirect_validated_at_each_hop(tmp_path):
    start = 'https://s3.example.test/recording.mp3'
    final = 'https://cdn.example.test/recording.mp3'
    adapter, session = _attendee({
        ('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': start},
        ('GET', start): FakeResponse(302, b'', headers={'Location': final}),
        ('GET', final): FakeResponse(200, b'ID3' + b'\x00' * 10)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(HANDLE, str(dest)) == '.mp3'
    assert dest.read_bytes()[:3] == b'ID3'
    assert [call['url'] for call in session.calls if call['url'] in (start, final)] == [start, final]
    assert all(call['allow_redirects'] is False for call in session.calls if call['url'] in (start, final))


def test_download_refuses_a_redirect_loop(tmp_path):
    start = 'https://s3.example.test/recording.mp3'
    adapter, _ = _attendee({
        ('GET', f'/api/v1/bots/{HANDLE}/recording'): {'url': start},
        ('GET', start): FakeResponse(302, b'', headers={'Location': start})})
    dest = tmp_path / 'a.part'
    with pytest.raises(ProviderError) as failed:
        adapter.fetch_audio(HANDLE, str(dest))
    assert failed.value.permanent and 'redirected too many times' in str(failed.value)
    assert not dest.exists()


def test_attendee_leave_tolerates_a_bot_that_left_already():
    adapter, session = _attendee({('POST', f'/api/v1/bots/{HANDLE}/leave'): FakeResponse(400, {'error': 'x'})})
    adapter.leave(HANDLE)
    assert session.calls[0]['method'] == 'POST'


def test_attendee_errors_hold_no_answer_text():
    adapter, _ = _attendee({('POST', '/api/v1/bots'): FakeResponse(401, {'detail': 'Invalid token SECRETKEY'})})
    with pytest.raises(ProviderError) as failed:
        adapter.create_bot('https://zoom.us/j/81234567890', 'zoom', 'Speakr recorder', None)
    assert failed.value.permanent and 'SECRETKEY' not in str(failed.value)


def test_attendee_webhook_signature_is_checked_over_canonical_json():
    adapter, _ = _attendee()
    payload = ATT['webhook_ended']
    body = json.dumps(payload, indent=2).encode()  # whitespace does not matter, the content does
    assert adapter.verify_webhook({'X-Webhook-Signature': attendee_signature(payload)}, body)
    tampered = dict(payload, bot_id='bot_other')
    assert not adapter.verify_webhook({'X-Webhook-Signature': attendee_signature(payload)},
                                      json.dumps(tampered).encode())
    assert not adapter.verify_webhook({}, body)
    other, _ = _attendee(secret='')
    assert not other.verify_webhook({'X-Webhook-Signature': attendee_signature(payload)}, body)


@pytest.mark.parametrize('url', [
    '',
    None,
    123,
    'bots.test:8000',
    'ftp://bots.test:8000',
    'http://',
    'http://user:pw@',
    'http://bots.test:8000?x=1',
    'http://bots.test:8000?',
    'http://user:pw@bots.test:8000/?token=abc',
    'http://bots.test:8000#frag',
    'http://bots.test:notaport',
    'http://bots.test:99999',
    'http://bots .test:8000',
    'http://169.254.169.254/latest',
    'http://169.254.169.254./latest',
    'http://metadata.google.internal',
    'http://metadata.google.internal./',
    'https://[fd00:ec2::254]',
    'http://169.254.10.10:8056',
    'http://[fe80::1]:8056',
    'http://[::ffff:169.254.169.254]',
    'http://user:pw@169.254.169.254',
])
def test_provider_url_validated(url):
    with pytest.raises(ValueError):
        AttendeeAdapter(url, API_KEY, session=FakeSession())
    with pytest.raises(ValueError):
        VexaAdapter(url, API_KEY, session=FakeSession())


@pytest.mark.parametrize('url', [
    'http://bots.test:8000',
    'http://vexa-lite:8056',
    'http://192.168.1.10:8056',
    'http://localhost:8000',
    'https://bots.example.com',
    'https://bots.example.com/prefix',
])
def test_provider_url_accepts_documented_self_hosted_forms(url):
    # The documented setups reach the provider over a LAN or Docker-network
    # address (docs/admin-guide/meeting-bots.md), so those forms stay valid;
    # only malformed, credential-bearing and cloud-metadata addresses refuse.
    adapter = AttendeeAdapter(url, API_KEY, session=FakeSession())
    assert adapter.api_url == url.rstrip('/')
    assert adapter._credentials() == {}


@pytest.mark.parametrize('url, reason', [
    ('', 'empty'),
    ('bots.test:8000', 'http://'),
    ('http://', 'no host'),
    ('http://bots.test:notaport', 'port'),
    ('http://bots .test:8000', 'space'),
    ('http://user:s3cretpw@bots.test:8000?token=querysecret', 'query string'),
    ('http://bots.test:8000#section', 'fragment'),
    ('http://169.254.169.254/latest', 'metadata'),
])
def test_a_refused_provider_url_names_the_reason_and_no_part_of_the_address(url, reason):
    from src.services.meeting_bots.base import validate_api_url
    with pytest.raises(ValueError) as refused:
        validate_api_url(url)
    text = str(refused.value)
    assert reason in text
    for part in ('bots', 's3cretpw', 'querysecret', 'user', 'section', '169.254', 'notaport', '8000'):
        assert part not in text


@pytest.mark.parametrize('url, clean, credentials', [
    ('http://user:pw@bots.test:8000', 'http://bots.test:8000', ('user', 'pw')),
    ('https://us%40er:p%3Aw%2F@bots.example.com/prefix/', 'https://bots.example.com/prefix', ('us@er', 'p:w/')),
    ('http://user:@bots.test:8000', 'http://bots.test:8000', ('user', '')),
    # As the requests library: a user name without a password sends nothing.
    ('http://user@bots.test:8000', 'http://bots.test:8000', None),
])
def test_provider_url_credentials_are_taken_out_of_the_address(url, clean, credentials):
    # A provider behind a proxy that asks for a user name and a password
    # works on such an address; the credentials are kept apart from it.
    from src.services.meeting_bots.base import split_api_url, validate_api_url
    assert split_api_url(url) == (clean, credentials)
    assert validate_api_url(url) == clean
    session = FakeSession({('GET', clean + '/bots/status'): {}})
    adapter = VexaAdapter(url, API_KEY, session=session)
    assert adapter.api_url == clean
    adapter.check_connection()
    assert session.calls[-1]['url'] == clean + '/bots/status'
    assert session.calls[-1]['auth'] == credentials
    assert session.calls[-1]['headers']['X-API-Key'] == API_KEY


def test_attendee_webhook_is_parsed_into_a_status():
    adapter, _ = _attendee()
    key, status = adapter.parse_webhook(ATT['webhook_ended'])
    assert key == HANDLE and status.state == 'processing' and status.recording_ready
    key, status = adapter.parse_webhook(ATT['webhook_recording'])
    assert status.state == 'recording' and status.recording_started_at is not None
    assert adapter.parse_webhook({'trigger': 'transcript.update', 'bot_id': HANDLE}) is None


# --- Vexa -------------------------------------------------------------------------------

VEXA_HANDLE = json.dumps({'id': 4242, 'platform': 'google_meet', 'native': 'abc-defg-hij'}, separators=(',', ':'))


def _vexa(routes=None, secret=SECRET):
    session = FakeSession(routes)
    return VexaAdapter(API_URL, API_KEY, webhook_secret=secret, session=session), session


def test_vexa_create_turns_transcription_off():
    adapter, session = _vexa({('POST', '/bots'): FakeResponse(201, VEX['create'])})
    created = adapter.create_bot('https://meet.google.com/abc-defg-hij', 'google_meet', 'Speakr recorder', None,
                                 image=b'ignored', max_seconds=600)
    assert json.loads(created.handle) == json.loads(VEXA_HANDLE)
    body = session.calls[0]['json']
    assert session.calls[0]['headers']['X-API-Key'] == API_KEY
    assert body == {'meeting_url': 'https://meet.google.com/abc-defg-hij', 'platform': 'google_meet',
                    'bot_name': 'Speakr recorder', 'transcribe_enabled': False, 'recording_enabled': True}
    assert adapter.handle_key(created.handle) == '4242'


@pytest.mark.parametrize('answer, state, reason', [
    ('create', 'joining', None),
    ('awaiting', 'waiting_room', None),
    ('active', 'recording', None),
    ('rejected', 'failed', 'not_admitted'),
    ('join_failed', 'failed', 'join_failed'),
])
def test_vexa_states(answer, state, reason):
    adapter, _ = _vexa({('GET', '/meetings/4242'): VEX[answer]})
    status = adapter.bot_state(VEXA_HANDLE)
    assert (status.state, status.failure_reason) == (state, reason)


def test_vexa_completed_is_ready_only_with_a_recording():
    adapter, _ = _vexa({('GET', '/meetings/4242'): VEX['completed'], ('GET', '/recordings'): VEX['no_recordings']})
    assert adapter.bot_state(VEXA_HANDLE).recording_ready is False
    adapter, _ = _vexa({('GET', '/meetings/4242'): VEX['completed'], ('GET', '/recordings'): VEX['recordings']})
    status = adapter.bot_state(VEXA_HANDLE)
    assert status.state == 'processing' and status.recording_ready


def test_vexa_fetch_reads_the_master_audio(tmp_path):
    adapter, session = _vexa({('GET', '/recordings'): VEX['recordings'],
                              ('GET', '/recordings/901/master'): VEX['master'],
                              ('GET', '/recordings/901/media/77/raw?type=audio&download=1'):
                                  FakeResponse(200, b'RIFF' + b'\x00' * 60)})
    dest = tmp_path / 'a.part'
    assert adapter.fetch_audio(VEXA_HANDLE, str(dest)) == '.wav'
    assert dest.read_bytes()[:4] == b'RIFF'
    assert session.calls[-1]['headers'] == {'X-API-Key': API_KEY}


def test_vexa_leave_and_chat_use_the_native_meeting_id():
    adapter, session = _vexa({('DELETE', '/bots/google_meet/abc-defg-hij'): VEX['leave'],
                              ('POST', '/bots/google_meet/abc-defg-hij/chat'): {}})
    adapter.leave(VEXA_HANDLE)
    assert adapter.post_notice(VEXA_HANDLE, 'Speakr is recording') is True
    assert session.calls[1]['json'] == {'text': 'Speakr is recording'}
    teams = json.dumps({'id': 1, 'platform': 'teams', 'native': '123'})
    assert adapter.post_notice(teams, 'x') is False


def test_platform_validated():
    """A platform the provider answers with outside Vexa's known set is
    refused instead of being stored in the bot handle; a missing one falls
    back to the platform that was asked for."""
    for bad in ('webex', '../../etc', 123, ['google_meet']):
        answer = dict(VEX['create'], platform=bad)
        adapter, _ = _vexa({('POST', '/bots'): FakeResponse(201, answer)})
        with pytest.raises(ProviderError) as failed:
            adapter.create_bot('https://meet.google.com/abc-defg-hij', 'google_meet',
                               'Speakr recorder', None)
        assert failed.value.permanent
        assert str(bad) not in str(failed.value)
    answer = {k: v for k, v in VEX['create'].items() if k != 'platform'}
    adapter, _ = _vexa({('POST', '/bots'): FakeResponse(201, answer)})
    created = adapter.create_bot('https://meet.google.com/abc-defg-hij', 'google_meet',
                                 'Speakr recorder', None)
    assert json.loads(created.handle)['platform'] == 'google_meet'


def test_vexa_webhook_signature_covers_the_timestamp_and_the_raw_body():
    adapter, _ = _vexa()
    body = json.dumps(VEX['webhook_completed']).encode()
    assert adapter.verify_webhook(vexa_headers(body), body)
    assert not adapter.verify_webhook(vexa_headers(body), body + b' ')
    assert not adapter.verify_webhook(vexa_headers(body, timestamp=1000), body)
    assert not adapter.verify_webhook(vexa_headers(body, secret='other'), body)


def test_vexa_webhooks_are_parsed_into_statuses():
    adapter, _ = _vexa()
    assert adapter.parse_webhook(VEX['webhook_completed'])[1].state == 'processing'
    key, status = adapter.parse_webhook(VEX['webhook_failed'])
    assert key == '4242' and (status.state, status.failure_reason) == ('failed', 'not_admitted')
    assert adapter.parse_webhook(VEX['webhook_active'])[1].state == 'recording'
    assert adapter.parse_webhook({'event_type': 'transcript.ready', 'data': {}}) is None


# --- A bot whose answer was lost, and a second bot in one meeting -------------------------

def test_attendee_finds_the_bot_of_a_request_by_its_key():
    url = 'https://zoom.us/j/81234567890?pwd=x'
    listed = {'results': [
        dict(ATT['create'], id='bot_ended', state='ended', meeting_url=url),
        dict(ATT['create'], id='bot_known', state='joining', meeting_url=url),
        dict(ATT['create'], id='bot_elsewhere', state='joining', meeting_url='https://zoom.us/j/81234567899'),
        dict(ATT['create'], id='bot_lost', state='joining', meeting_url=url)]}
    adapter, session = _attendee({('POST', '/api/v1/bots'): FakeResponse(201, ATT['create']),
                                  ('GET', '/api/v1/bots'): listed})
    adapter.create_bot(url, 'zoom', 'Speakr recorder', None, request_id='speakr-1')
    assert session.calls[0]['json']['deduplication_key'] == 'speakr-1'
    found = adapter.find_bot(url, 'zoom', request_id='speakr-1', known={'bot_known'})
    assert found.handle == 'bot_lost' and session.calls[1]['params'] == {'deduplication_key': 'speakr-1'}
    assert adapter.find_bot(url, 'zoom', request_id='speakr-1', known={'bot_known', 'bot_lost'}) is None


def test_vexa_finds_the_bot_of_a_meeting_among_the_running_ones():
    def row(number, native, status='active', platform='teams'):
        return {'id': number, 'platform': platform, 'native_meeting_id': native, 'status': status}

    adapter, _ = _vexa({('GET', '/bots/status'): {'running_bots': [
        row(1, '2123456789012', 'stopping'), row(2, '2123456789012'), row(3, '2123456789099'),
        row(4, '2123456789012', platform='zoom'), row(5, '2123456789012')]}})
    url = 'https://teams.microsoft.com/meet/2123456789012?p=x'
    assert json.loads(adapter.find_bot(url, 'teams', known={'2'}).handle)['id'] == 5
    assert adapter.find_bot(url, 'teams', known={'2', '5'}) is None


@pytest.mark.parametrize('platform, native, url, same', [
    ('teams', '2123456789012', 'https://teams.live.com/meet/2123456789012?p=x', True),
    ('teams', '2123456789012', 'https://teams.microsoft.com/meet/2123456789013', False),
    ('teams', '19:meeting_abc@thread.v2', 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0',
     True),
    ('zoom', '81234567890', 'https://us02web.zoom.us/j/81234567890?pwd=x', True),
    ('google_meet', 'abc-defg-hij', 'https://meet.google.com/ABC-defg-hij', True),
    ('zoom', '2123456789012', 'https://teams.microsoft.com/meet/2123456789012', False),
])
def test_vexa_counts_a_link_to_a_meeting_it_is_in(platform, native, url, same):
    adapter, _ = _vexa()
    asked = 'teams' if 'teams' in url else 'zoom' if 'zoom' in url else 'google_meet'
    assert adapter.in_meeting_of(json.dumps({'id': 1, 'platform': platform, 'native': native}), url, asked) is same
