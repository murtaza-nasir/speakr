"""The optional API key of the WhisperX / ASR endpoint connector.

The service is a real HTTP server that requires the key on every path except /
and /health, as the WhisperX ASR service 0.5.3 does with API_KEY set. It also
records the Authorization header of each request, so the tests show which
requests have the key, and that a request without a configured key has no
such header.
"""

import io
import json
import logging
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from src.app import app, db
from src.models import AuditEvent, ProcessingJob, SystemSetting
from src.services import asr_config as ac
from src.services.error_classification import is_permanent_error
from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import asr_endpoint as asr
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector, ServiceKeyError
from src.services.transcription.exceptions import ConfigurationError, ProviderError
from src.services.transcription.provider_tasks import cancel_remote_tasks
from src.services.transcription.registry import get_registry
from src.utils.error_formatting import format_error_for_storage
from src.utils.error_text import user_error_text

from tests.asr_jobs_support import CAPABILITIES, FakeWhisperX
from tests.asr_runtime_support import _user, clean_env, ctx  # noqa: F401
from tests.support import login_client

KEY = 'correct-horse-battery'
WRONG = 'wrong-staple-key'
OPEN_PATHS = ('/', '/health')
MODELS = {'object': 'list', 'data': [{'id': 'large-v3', 'object': 'model'}]}


class Service:
    """``with Service(key) as service: service.url``. ``redirect_to`` answers
    every path that needs the key with a redirect to another address."""

    def __init__(self, key=KEY, capabilities=CAPABILITIES, redirect_to=None, answers=None, **fake):
        self.key = key
        self.redirect_to = redirect_to
        self.answers = dict(answers or {})
        if capabilities is not None:
            capabilities = {**capabilities, 'api_key_required': bool(key)}
        self.fake = FakeWhisperX(capabilities=capabilities, **fake)
        self.seen = []  # (method, path, Authorization or None)

    def answer(self, request):
        path = request.url.path
        self.seen.append((request.method, path, request.headers.get('Authorization')))
        if path not in OPEN_PATHS:
            if self.redirect_to:
                return httpx.Response(307, headers={'Location': self.redirect_to + path})
            if self.key and request.headers.get('Authorization') != f'Bearer {self.key}':
                return httpx.Response(401, json={'detail': 'The API key is not valid.'})
        if path in self.answers:
            status, body = self.answers[path]
            return httpx.Response(status, json=body)
        if path == '/v1/models':
            return httpx.Response(200, json=MODELS)
        return self.fake.handle(request)

    def __enter__(self):
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                response = service.answer(httpx.Request(
                    self.command, service.url + self.path, headers=dict(self.headers), content=body))
                self.send_response(response.status_code)
                for name, value in response.headers.items():
                    self.send_header(name, value)
                if 'content-length' not in response.headers:
                    self.send_header('Content-Length', str(len(response.content)))
                self.end_headers()
                self.wfile.write(response.content)

            do_GET = do_POST = do_DELETE = respond

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def paths(self):
        return [(method, path) for method, path, _ in self.seen]

    def authorizations(self):
        return {header for _, _, header in self.seen}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(asr, '_sleep', lambda seconds: None)
    monkeypatch.delenv('ASR_ASYNC_JOBS', raising=False)
    yield
    get_registry()._active_connector = None


@pytest.fixture
def logs(caplog):
    """All log text, down to DEBUG. No test may write a key there."""
    caplog.set_level(logging.DEBUG)
    yield caplog
    assert KEY not in caplog.text
    assert WRONG not in caplog.text


def _request(**fields):
    return TranscriptionRequest(audio_file=io.BytesIO(b'RIFF-audio'), filename='talk.wav', mime_type='audio/wav',
                                **fields)


def _connector(service, key=None):
    config = {'base_url': service.url, 'timeout': 60}
    if key is not None:
        config['api_key'] = key
    return ASREndpointConnector(config)


# --- every request has the key ----------------------------------------------------

def test_each_request_of_a_job_has_the_key(logs):
    with app.app_context(), Service() as service:
        response = _connector(service, KEY).transcribe(_request())
    assert [segment.speaker for segment in response.segments] == ['SPEAKER_00', 'SPEAKER_01']
    job = '/jobs/job0001'
    assert set(service.paths()) == {('GET', '/health'), ('POST', '/jobs'), ('GET', job), ('GET', f'{job}/result'),
                                    ('DELETE', job)}
    assert service.authorizations() == {f'Bearer {KEY}'}


def test_the_synchronous_request_has_the_key(logs):
    with app.app_context(), Service(capabilities=None) as service:
        response = _connector(service, f'  {KEY}\n').transcribe(_request())
    assert response.segments[0].text == 'sync'
    assert service.paths() == [('GET', '/health'), ('POST', '/asr')]
    assert service.authorizations() == {f'Bearer {KEY}'}


def test_the_checks_and_the_removal_of_a_saved_job_have_the_key(logs):
    with app.app_context(), Service() as service:
        service.fake.add_job(job_id='job0099')
        connector = _connector(service, KEY)
        assert connector.list_models() == [{'id': 'large-v3', 'label': 'large-v3', 'owned_by': 'unknown'}]
        assert connector.health_check() is True
        assert connector.probe().ok is True
        assert connector._remove_saved_job({'job_id': 'job0099', 'base_url': service.url}) is True
        assert service.fake.deleted == ['job0099']
    assert service.authorizations() == {f'Bearer {KEY}'}


@pytest.mark.parametrize('key', [None, '', '   '])
def test_without_a_key_no_header_is_sent(key):
    with app.app_context(), Service(key=None) as service:
        connector = _connector(service, key)
        connector.transcribe(_request())
        connector.list_models()
        assert connector.probe().ok is True
        assert asr.cancel_remote_job(service.url, 'job0001') is True
    assert service.authorizations() == {None}


# --- refused ----------------------------------------------------------------------

@pytest.mark.parametrize('capabilities', [CAPABILITIES, None], ids=['jobs', 'sync'])
@pytest.mark.parametrize('key,code,words', [
    (None, 'asr_key_required', 'The transcription service requires an API key (status 401).'),
    (WRONG, 'asr_key_rejected', 'The transcription service did not accept the API key (status 401).'),
])
def test_a_refused_key_is_a_permanent_error(logs, capabilities, key, code, words):
    with app.app_context(), Service(capabilities=capabilities) as service:
        with pytest.raises(ServiceKeyError) as error:
            _connector(service, key).transcribe(_request())
    assert error.value.permanent is True
    assert (error.value.code, error.value.status_code) == (code, 401)
    assert str(error.value).startswith(words)
    # The upload is sent once.
    assert len([path for path in service.paths() if path[0] == 'POST']) == 1

    stored = user_error_text(error.value, [])
    assert is_permanent_error(f'Chunked transcription failed: {stored}')
    shown = json.loads(format_error_for_storage(f'Transcription failed: {stored}')[len('ERROR_JSON:'):])
    assert (shown['c'], shown['y']) == ('service_key', 'auth')
    assert shown['m'] == 'The request was refused by the transcription service.'
    assert words in shown['d']


def test_a_key_refused_while_a_job_runs_ends_the_attempt(logs):
    with app.app_context(), Service() as service:
        service.fake.poll_answers = [(403, {}, {'detail': 'Forbidden'})]
        with pytest.raises(ServiceKeyError) as error:
            _connector(service, KEY).transcribe(_request())
    assert (error.value.code, error.value.status_code) == ('asr_key_rejected', 403)


@pytest.mark.parametrize('capabilities', [CAPABILITIES, None], ids=['jobs', 'sync'])
@pytest.mark.parametrize('status,expected', [(401, ServiceKeyError), (200, None)])
def test_a_connection_closed_during_the_upload_shows_a_refused_key(logs, capabilities, status, expected):
    """The service answers 401 before it reads the body and closes the
    connection, so a large upload can end with a connection error."""
    def handle(request):
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'healthy', 'capabilities': capabilities})
        if request.url.path == '/v1/models':
            return httpx.Response(status, json={})
        raise httpx.WriteError('Broken pipe', request=request)

    connector = ASREndpointConnector({'base_url': 'http://asr.test:9000', 'api_key': WRONG})
    connector._http_client = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handle), **kwargs)
    with app.app_context(), pytest.raises(Exception) as error:
        connector.transcribe(_request())
    assert isinstance(error.value, ServiceKeyError) is (expected is ServiceKeyError)
    assert getattr(error.value, 'permanent', False) is (expected is ServiceKeyError)


@pytest.mark.parametrize('capabilities,path', [(CAPABILITIES, '/jobs'), (None, '/asr')], ids=['jobs', 'sync'])
@pytest.mark.parametrize('detail', [
    "Unknown language code 'xx'. Accepted: " + ', '.join(['af', 'am', 'ar', 'as', 'az'] * 20) + '.',
    "Unknown task 'summarize'. Accepted: transcribe, translate.",
])
def test_a_refused_language_or_task_is_shown_as_the_service_words_it(capabilities, path, detail):
    """400 since 0.5.3, 500 before."""
    with app.app_context(), Service(capabilities=capabilities, answers={path: (400, {'detail': detail})}) as service:
        with pytest.raises(ProviderError) as error:
            _connector(service, KEY).transcribe(_request(language='xx'))
    assert error.value.status_code == 400
    stored = user_error_text(error.value, [])
    assert is_permanent_error(stored)
    shown = json.loads(format_error_for_storage(stored)[len('ERROR_JSON:'):])
    assert detail[:40] in shown['m']
    assert shown['t'] == 'Request Error'


def test_a_key_that_cannot_be_a_header_is_refused_without_its_value():
    for key in ('se\ncret', 'schlüssel'):
        with pytest.raises(ConfigurationError) as error:
            ASREndpointConnector({'base_url': 'http://asr.test:9000', 'api_key': key})
        assert key not in str(error.value)


# --- redirect ---------------------------------------------------------------------

def test_the_key_and_the_audio_do_not_follow_a_redirect(logs):
    with app.app_context(), Service(key=None) as other, Service(redirect_to=other.url) as service:
        connector = _connector(service, KEY)
        with pytest.raises(ProviderError) as error:
            connector.transcribe(_request())
        assert error.value.status_code == 307
        assert connector.list_models() == []
        probe = connector.probe()
        assert asr.cancel_remote_job(service.url, 'job0001', api_keys=(KEY,)) is False
    assert (probe.ok, probe.code, probe.status) == (False, 'asr_redirect', 307)
    assert other.seen == []


# --- cancel of a saved job ----------------------------------------------------------

def _profile(label, url, key=KEY):
    return ac.create_profile({'label': label, 'connector': 'asr_endpoint',
                              'config': {'base_url': url, 'api_key': key}}).profile['id']


def _saved_job(url):
    return ProcessingJob(id=1, provider_task=json.dumps(
        {'provider': 'asr_endpoint', 'task': {'job_id': 'job0042', 'base_url': url}}))


def test_a_cancel_uses_the_keys_of_exactly_this_address(clean_env, logs):
    with Service() as service, Service() as other:
        for each in (service, other):
            each.fake.add_job(job_id='job0042')
        _profile('Old key', service.url + '/', WRONG)
        _profile('Good key', service.url)
        _profile('Other', other.url, 'key-of-another-address')
        assert cancel_remote_tasks([_saved_job(service.url)]) == [1]
        assert [header for _, _, header in service.seen] == [f'Bearer {WRONG}', f'Bearer {KEY}']
        assert other.seen == []


def test_a_cancel_uses_the_key_of_the_environment(clean_env, logs):
    with Service() as service:
        service.fake.add_job(job_id='job0042')
        clean_env.setenv('TRANSCRIPTION_CONNECTOR', 'asr_endpoint')
        clean_env.setenv('ASR_BASE_URL', service.url)
        clean_env.setenv('ASR_API_KEY', KEY)
        assert ac.api_keys_for_address('asr_endpoint', service.url + '/') == [KEY]
        assert ac.api_keys_for_address('asr_endpoint', 'http://127.0.0.1:1') == []
        assert cancel_remote_tasks([_saved_job(service.url)]) == [1]


def test_a_cancel_at_an_address_without_a_key_sends_none(clean_env, logs):
    """The address of the model was changed after the job was saved."""
    with Service() as service, Service() as moved:
        _profile('Moved', moved.url)
        assert cancel_remote_tasks([_saved_job(service.url)]) == []
        assert service.authorizations() == {None}
        assert moved.seen == []


# --- configuration ------------------------------------------------------------------

def _use_environment(clean_env, url, key):
    clean_env.setenv('TRANSCRIPTION_CONNECTOR', 'asr_endpoint')
    clean_env.setenv('ASR_BASE_URL', url)
    if key is not None:
        clean_env.setenv('ASR_API_KEY', key)
    registry = get_registry()
    registry._active_connector = None
    registry._connector_name = ''


def test_the_environment_key_comes_from_the_variable_or_its_file(clean_env, tmp_path):
    _use_environment(clean_env, 'http://asr.lan:9000', KEY)
    assert ac.default_connector().api_key == KEY
    assert ac.environment_profile()['config']['api_key'] == ac.MASKED_API_KEY
    clean_env.delenv('ASR_API_KEY')
    path = tmp_path / 'asr-key'
    path.write_text('file-key\n', encoding='utf-8')
    clean_env.setenv('ASR_API_KEY_FILE', str(path))
    _use_environment(clean_env, 'http://asr.lan:9000', None)
    assert ac.default_connector().api_key == 'file-key'


def test_an_imported_model_reads_the_environment_key_at_its_address_only(clean_env):
    _use_environment(clean_env, 'http://asr.lan:9000', KEY)
    ac.import_from_environment()
    profile = ac.load_document()['models'][0]
    assert KEY not in json.dumps(profile)
    assert ac.get_connector(profile['id']).api_key == KEY
    clean_env.setenv('ASR_BASE_URL', 'http://elsewhere.lan:9000')
    assert ac.get_connector(profile['id']).api_key == ''


def test_a_model_imported_before_the_key_field_is_not_imported_twice(clean_env):
    _use_environment(clean_env, 'http://asr.lan:9000', None)
    ac.import_from_environment()
    document = json.loads(SystemSetting.get_setting(ac.SETTING_KEY))
    del document['models'][0]['config']['api_key']
    ac.save_document(document)
    db.session.commit()
    assert ac.import_from_environment().created is False


# --- administration -----------------------------------------------------------------

@pytest.fixture
def admin(clean_env):
    user = _user()
    user.is_admin = True
    db.session.commit()
    app.config['WTF_CSRF_ENABLED'] = False
    yield partial(login_client, app)(user)
    db.session.delete(user)
    db.session.commit()


def _create(admin, url, key=KEY):
    response = admin.post('/admin/asr-config/models', json={
        'label': 'WhisperX', 'connector': 'asr_endpoint', 'config': {'base_url': url, 'api_key': key}})
    assert response.status_code == 201, response.get_json()
    assert KEY not in response.get_data(as_text=True)
    return response.get_json()['model']


def _stored_key(profile_id):
    return next(p for p in ac.load_document()['models'] if p['id'] == profile_id)['config'].get('api_key', '')


def test_the_key_is_stored_and_never_returned(admin, logs):
    model = _create(admin, 'http://asr.lan:9000')
    assert model['config']['api_key'] == ac.MASKED_API_KEY
    assert _stored_key(model['id']) == KEY
    page = admin.get('/admin/asr-config').get_data(as_text=True)
    assert KEY not in page
    connector = next(c for c in json.loads(page)['connectors'] if c['name'] == 'asr_endpoint')
    assert connector['config_schema']['properties']['api_key']['writeOnly'] is True
    assert KEY not in json.dumps(ac.visible_models())
    for event in AuditEvent.query.all():
        assert KEY not in json.dumps({c.name: str(getattr(event, c.name)) for c in event.__table__.columns})


def test_an_empty_or_masked_key_keeps_the_stored_one(admin):
    model = _create(admin, 'http://asr.lan:9000')
    path = f"/admin/asr-config/models/{model['id']}"
    for config in ({'base_url': 'http://asr.lan:9000/', 'api_key': ''}, {'api_key': ac.MASKED_API_KEY},
                   {'model': 'small'}):
        assert admin.post(path, json={'config': config}).status_code == 200
        assert _stored_key(model['id']) == KEY
    assert admin.post(path, json={'clear_secrets': True}).status_code == 200
    assert _stored_key(model['id']) == ''


def test_a_changed_address_drops_the_key(admin, logs):
    with Service() as service, Service() as other:
        model = _create(admin, service.url)
        changed = {'base_url': other.url, 'api_key': ''}
        # The test of the unsaved form.
        body = admin.post('/admin/asr-config/test', json={
            'profile_id': model['id'], 'connector': 'asr_endpoint', 'config': changed})
        assert body.get_json()['code'] == 'asr_key_required'
        assert admin.post(f"/admin/asr-config/models/{model['id']}", json={'config': changed}).status_code == 200
        assert _stored_key(model['id']) == ''
        with pytest.raises(ServiceKeyError):
            ac.get_connector(model['id']).transcribe(_request())
        assert other.authorizations() == {None}


@pytest.mark.parametrize('key,status,code', [
    (KEY, 200, None), ('', 502, 'asr_key_required'), (WRONG, 502, 'asr_key_rejected'),
])
@pytest.mark.parametrize('capabilities', [CAPABILITIES, None], ids=['0.5.3', 'no-capabilities'])
def test_the_connection_test_says_which(admin, logs, capabilities, key, status, code):
    with Service(capabilities=capabilities) as service:
        model = _create(admin, service.url, key)
        for route in ('test', 'discover'):
            response = admin.post(f'/admin/asr-config/{route}', json={'profile_id': model['id']})
            body = response.get_json()
            assert (response.status_code, body.get('code')) == (status, code)
            assert body['ok'] is (status == 200)
            for secret in (KEY, WRONG):
                assert secret not in response.get_data(as_text=True)
        if status == 200:
            assert [model['id'] for model in body['models']] == ['large-v3']


def test_the_advertised_requirement_is_enough(admin):
    """A service that names the requirement and answers the model list without it."""
    capabilities = {**CAPABILITIES, 'api_key_required': True}
    with Service(key=None, answers={
            '/health': (200, {'status': 'healthy', 'capabilities': capabilities}),
            '/v1/models': (404, {'detail': 'Not Found'})}) as service:
        assert _connector(service).probe().code == 'asr_key_required'
        assert _connector(service, KEY).probe().ok is True


def test_the_connection_test_of_the_environment_uses_its_key(admin, clean_env):
    with Service() as service:
        _use_environment(clean_env, service.url, KEY)
        row = admin.get('/admin/asr-config').get_json()['environment']
        assert row['config']['api_key'] == ac.MASKED_API_KEY
        body = admin.post('/admin/asr-config/test', json={
            'connector': row['connector'], 'config': row['config'], 'from_environment': True}).get_json()
        assert body['ok'] is True
        assert f'Bearer {KEY}' in service.authorizations()
