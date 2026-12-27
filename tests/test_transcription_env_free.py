"""Transcription configured in System settings only, with no transcription
variable in the environment (#809).

One function answers which connector a recording without a chosen model
uses: asr_config.resolve_default() (default_connector() for the connector
alone). The answer is the default model saved in System settings, else the
connector of the environment, else none. Every place that asked the
environment connector on its own now asks this function, so the four states
below behave the same in every place:

- environment:              the environment only, as before;
- default and environment:  a saved default, with the environment present;
- default only:             a saved default, and an environment without any
                            transcription variable;
- nothing:                  neither. The app starts, every capability is off,
                            a transcription fails with a message that names
                            the cause, and the admin page shows a notice.

SHARED-DB: each test removes its own users, recordings and ASR settings.
"""

import hashlib
import io
import json
import logging
import os
import uuid
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.config import app_config
from src.models import Recording, TranscriptionUsage, User
from src.services import asr_config as ac
from src.services import recording_ingestion, upload_conversion
from src.services import voice_embedding_check as vec
from src.services.transcription import (
    ConfigurationError, TranscriptionNotConfigured, TranscriptionRequest, TranscriptionResponse,
)
from src.services.transcription import registry as registry_module
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
from src.services.transcription.connectors.openai_whisper import OpenAIWhisperConnector
from src.services.transcription.exceptions import NOT_CONFIGURED_MESSAGE
from src.tasks import processing as proc
from tests.support import login_client
from tests.asr_runtime_support import (
    _audio,
    _broken_profile,
    _profile,
    _recording,
    _run_transcription,
    _user,
)
from tests.asr_runtime_support import ENV_NAMES, clean_env, ctx  # noqa: F401  (fixtures)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATES = ('environment', 'default and environment', 'default only', 'nothing')
ASR_URL = 'http://asr.test:9000'


def _reset_registry():
    registry = registry_module.get_registry()
    registry._active_connector = None
    registry._connector_name = ''
    registry._environment_failure = None


def _remove_environment(monkeypatch):
    """An environment without any transcription variable."""
    for name in ENV_NAMES + ('TRANSCRIPTION_API_KEY_FILE', 'ASR_API_KEY_FILE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(app_config, 'USE_ASR_ENDPOINT', False)
    monkeypatch.setattr(app_config, 'transcription_base_url', '')
    _reset_registry()


def _save_default():
    """A default model on the ASR endpoint connector, with its own address."""
    created = ac.create_profile(_profile(
        'Own service', connector='asr_endpoint',
        config={'base_url': ASR_URL, 'model': 'large-v3',
                'return_speaker_embeddings': True})).model
    ac.set_default(created['id'])
    db.session.commit()
    return created


@pytest.fixture
def registry_reset(clean_env):
    """The registry is built again from the environment after the test."""
    yield clean_env
    _reset_registry()


@pytest.fixture(params=STATES)
def state(request, registry_reset):
    if 'default' in request.param:
        _save_default()
    if request.param in ('default only', 'nothing'):
        _remove_environment(registry_reset)
    return request.param


@pytest.fixture
def nothing(registry_reset):
    _remove_environment(registry_reset)
    return registry_reset


def _connector_class(state):
    if state == 'nothing':
        return None
    return OpenAIWhisperConnector if state == 'environment' else ASREndpointConnector


def _transcription_errors(caplog, of_the_start_only=False):
    """The logged errors about transcription; optionally only those of the start itself."""
    return [record.getMessage() for record in caplog.records
            if record.levelno >= logging.ERROR
            and (record.name == app.logger.name if of_the_start_only
                 else ('transcription' in record.getMessage().lower()
                       or record.name.startswith('src.services.transcription')))]


@pytest.fixture
def person(ctx):
    user = _user()
    try:
        yield user
    finally:
        db.session.rollback()
        TranscriptionUsage.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        Recording.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        User.query.filter_by(id=user.id).delete()
        db.session.commit()


@pytest.fixture
def admin(ctx):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f'ef_{suffix}', email=f'ef_{suffix}@local.test', password='x', is_admin=True)
    db.session.add(user)
    db.session.commit()
    try:
        yield user
    finally:
        db.session.rollback()
        User.query.filter_by(id=user.id).delete()
        db.session.commit()


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------

def test_the_default_connector_in_each_state(state):
    connector, model = ac.resolve_default()
    expected = _connector_class(state)
    if expected is None:
        assert (connector, model) == (None, None)
        assert ac.default_connector() is None
        assert ac.default_connector_name() is None
        assert ac.transcription_configured() is False
        return
    assert type(connector) is expected
    assert ac.default_connector_name() == ('openai_whisper' if state == 'environment' else 'asr_endpoint')
    assert model == ('whisper-1' if state == 'environment' else 'large-v3')
    assert ac.transcription_configured() is True
    if state != 'environment':
        assert connector.base_url == ASR_URL


@pytest.mark.parametrize('environment', [True, False])
def test_a_broken_saved_default_is_never_the_environment(registry_reset, environment):
    ac.set_default(_broken_profile()['id'])
    if not environment:
        _remove_environment(registry_reset)
    with pytest.raises(ac.ASRProfileUnavailable):
        ac.resolve_default()
    with pytest.raises(ac.ASRProfileUnavailable):
        ac.default_connector()
    # Its own error names the model, so the instance does not count as unconfigured.
    assert ac.transcription_configured() is True


def test_an_unresolvable_chosen_connector_falls_back_to_the_saved_default_visibly(
        registry_reset, monkeypatch, caplog):
    """A chosen value that cannot be resolved at all (the saved settings
    cannot be read) uses the default connector, and the fallback is logged:
    it changes which service transcribes."""
    _save_default()
    real_resolve = ac.resolve_asr_connector

    def unreadable(value=None):
        if value is not None:
            raise RuntimeError('saved settings unreadable')
        return real_resolve(value)

    monkeypatch.setattr(ac, 'resolve_asr_connector', unreadable)
    with caplog.at_level(logging.WARNING, logger='src.services.transcription.registry'):
        connector = registry_module.get_connector('m_whichever0')
    assert isinstance(connector, ASREndpointConnector)
    assert connector.base_url == ASR_URL
    assert 'default connector is used' in caplog.text


def test_an_unreadable_saved_configuration_falls_back_to_the_environment_visibly(
        registry_reset, monkeypatch, caplog):
    """When even resolve_default cannot read the saved configuration, the
    environment connector is used, and the fallback is logged."""
    def unreadable():
        raise RuntimeError('saved settings unreadable')

    monkeypatch.setattr(ac, 'resolve_default', unreadable)
    with caplog.at_level(logging.WARNING, logger='src.services.transcription.registry'):
        connector = registry_module.get_connector()
    assert isinstance(connector, OpenAIWhisperConnector)
    assert 'environment connector is used' in caplog.text


def test_without_any_connector_the_resolution_names_the_cause(nothing):
    with pytest.raises(TranscriptionNotConfigured) as raised:
        ac.resolve_asr_connector(None)
    assert str(raised.value) == NOT_CONFIGURED_MESSAGE
    assert isinstance(raised.value, ConfigurationError)
    for value in ('whisper-1', 'env:whisper:whisper-1', 'm_0badc0de'):
        with pytest.raises(TranscriptionNotConfigured):
            ac.resolve_asr_connector(value)
    with pytest.raises(TranscriptionNotConfigured):
        registry_module.get_connector()
    with pytest.raises(TranscriptionNotConfigured):
        registry_module.transcribe(TranscriptionRequest(audio_file=None, filename='x.mp3'))
    assert registry_module.supports_diarization() is False
    assert registry_module.asr_endpoint_in_use() is False


@pytest.mark.parametrize('value', ['whisper-1', 'env:whisper:whisper-1', 'm_0badc0de'])
def test_a_value_that_names_the_environment_gets_the_default_when_the_environment_has_no_service(
        registry_reset, value):
    _save_default()
    _remove_environment(registry_reset)
    connector, model = ac.resolve_asr_connector(value)
    assert isinstance(connector, ASREndpointConnector) and connector.base_url == ASR_URL
    assert model == 'large-v3'


def test_a_legacy_model_name_still_runs_on_the_environment_connector(registry_reset):
    _save_default()
    connector, model = ac.resolve_asr_connector('whisper-large')
    assert isinstance(connector, OpenAIWhisperConnector)
    assert model == 'whisper-large'


def test_a_step_before_the_start_check_leaves_the_report_to_the_start(nothing, caplog):
    """The first start of a new database runs the configuration migration
    before the transcription check. The migration asks for the environment
    connector; the missing connector is then reported by the check alone
    (the log had two error lines for the one state)."""
    registry = registry_module.get_registry()
    with caplog.at_level(logging.DEBUG, logger='src.services.transcription.registry'):
        with registry.failures_reported_by_caller():
            with pytest.raises(ConfigurationError):
                registry.get_active_connector()
            assert ac.default_connector() is None
        assert registry._caller_reports is False
        # The same environment later: known, so still no error line.
        assert ac.default_connector() is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], caplog.text
    # Outside the block a new state is reported as before.
    nothing.setenv('TRANSCRIPTION_CONNECTOR', 'no_such_connector')
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger='src.services.transcription.registry'):
        assert ac.default_connector() is None
    assert [r.levelno for r in caplog.records].count(logging.ERROR) == 1


def test_the_registry_reports_a_missing_environment_once(nothing, caplog):
    registry = registry_module.get_registry()
    with caplog.at_level(logging.DEBUG, logger='src.services.transcription.registry'):
        for _ in range(3):
            with pytest.raises(ConfigurationError):
                registry.get_active_connector()
        for _ in range(3):
            assert ac.default_connector() is None
    loud = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert [r.levelno for r in loud].count(logging.ERROR) == 1
    # The detection lines of the first attempt, then nothing above debug.
    assert len(loud) <= 2
    # A change of the environment is a new attempt with its own report.
    nothing.setenv('TRANSCRIPTION_CONNECTOR', 'no_such_connector')
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger='src.services.transcription.registry'):
        assert ac.default_connector() is None
        assert ac.default_connector() is None
    assert [r.levelno for r in caplog.records].count(logging.ERROR) == 1
    # A usable environment is found without a restart of the registry.
    nothing.setenv('TRANSCRIPTION_CONNECTOR', 'openai_whisper')
    nothing.setenv('TRANSCRIPTION_API_KEY', 'env-key')
    assert isinstance(ac.default_connector(), OpenAIWhisperConnector)


# ---------------------------------------------------------------------------
# The start of the app
# ---------------------------------------------------------------------------

def test_the_start_continues_in_every_state(state, caplog):
    with caplog.at_level(logging.INFO):
        app_config.initialize_config(app)
    errors = _transcription_errors(caplog)
    if state == 'nothing':
        assert len(errors) == 1
        assert errors[0].startswith(app_config.NO_DEFAULT_TRANSCRIPTION_MODEL)
        assert 'Admin > System settings > Transcription models' in errors[0]
        assert '.env' in errors[0]
    else:
        assert errors == []
    if state == 'default only':
        assert 'The default transcription model saved in System settings is used.' in caplog.text
    assert not any(record.exc_info for record in caplog.records)


@pytest.mark.parametrize('case', ['unselected', 'broken', 'imported'])
def test_the_start_continues_without_a_usable_default_and_without_the_environment(
        registry_reset, caplog, case):
    if case == 'unselected':
        ac.create_profile(_profile())
    elif case == 'broken':
        ac.set_default(_broken_profile()['id'])
    else:
        ac.set_default(ac.import_from_environment().profile['id'])
    db.session.commit()
    _remove_environment(registry_reset)
    with caplog.at_level(logging.INFO):
        app_config.initialize_config(app)
    # asr_config logs the model that cannot be built as well.
    errors = [message for message in _transcription_errors(caplog, of_the_start_only=True)
              if 'LLM' not in message]
    assert len(errors) == 1
    if case == 'unselected':
        assert errors[0].startswith(app_config.NO_DEFAULT_TRANSCRIPTION_MODEL)
    else:
        assert 'cannot be used' in errors[0]
        assert 'System settings > Transcription models' in errors[0]
        assert 'The environment configures no transcription service' in errors[0]


@pytest.mark.parametrize('variables, cause', [
    ({'USE_ASR_ENDPOINT': 'true'}, 'base_url is required'),
    ({'TRANSCRIPTION_CONNECTOR': 'asr_endpoint'}, 'base_url is required'),
    ({'TRANSCRIPTION_CONNECTOR': 'no_such_connector'}, 'Unknown connector'),
    ({'TRANSCRIPTION_BASE_URL': 'http://env.lan/v1', 'TRANSCRIPTION_MODEL': 'whisper-1'}, 'api_key is required'),
])
@pytest.mark.parametrize('saved_default', [False, True])
def test_the_start_continues_with_a_partly_set_environment(nothing, caplog, variables, cause, saved_default):
    if saved_default:
        _save_default()
    for name, value in variables.items():
        nothing.setenv(name, value)
    with caplog.at_level(logging.INFO):
        app_config.initialize_config(app)
    errors = _transcription_errors(caplog)
    if saved_default:
        assert errors == []
        assert isinstance(ac.default_connector(), ASREndpointConnector)
        assert cause in caplog.text
    else:
        assert len(errors) == 1
        assert errors[0].startswith(app_config.NO_DEFAULT_TRANSCRIPTION_MODEL)
        assert cause in errors[0]
        assert ac.default_connector() is None


@pytest.mark.parametrize('removal', ['cleared', 'deleted'])
def test_the_next_start_continues_after_the_default_is_removed_without_the_environment(
        registry_reset, caplog, removal):
    created = _save_default()
    _remove_environment(registry_reset)
    app_config.initialize_config(app)
    assert isinstance(ac.default_connector(), ASREndpointConnector)

    ac.set_default(None)
    if removal == 'deleted':
        ac.delete_profile(created['id'])
    db.session.commit()
    _reset_registry()
    with caplog.at_level(logging.ERROR):
        app_config.initialize_config(app)
    errors = _transcription_errors(caplog)
    assert len(errors) == 1 and errors[0].startswith(app_config.NO_DEFAULT_TRANSCRIPTION_MODEL)
    assert ac.default_connector() is None


def test_the_legacy_validation_reports_and_does_not_stop_the_start(nothing, caplog):
    assert app_config._validate_legacy_transcription_config(app) == (
        'TRANSCRIPTION_BASE_URL or TRANSCRIPTION_API_KEY is not set')
    nothing.setattr(app_config, 'USE_ASR_ENDPOINT', True)
    nothing.setattr(app_config, 'ASR_BASE_URL', None)
    assert 'ASR_BASE_URL is not set' in app_config._validate_legacy_transcription_config(app)
    nothing.setattr(app_config, 'USE_NEW_TRANSCRIPTION_ARCHITECTURE', False)
    with caplog.at_level(logging.ERROR):
        app_config.initialize_config(app)
    errors = [message for message in _transcription_errors(caplog, of_the_start_only=True)
              if 'LLM' not in message]
    assert len(errors) == 1 and 'ASR_BASE_URL is not set' in errors[0]


def test_a_secret_file_without_a_secret_still_stops_the_start(nothing, tmp_path, caplog):
    nothing.setenv('TRANSCRIPTION_API_KEY_FILE', str(tmp_path / 'private-missing'))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SystemExit) as stopped:
            app_config.initialize_config(app)
        with pytest.raises(SystemExit):
            app_config._report_environment_without_connector(app, 'cause')
        with pytest.raises(SystemExit):
            app_config._validate_legacy_transcription_config(app)
    assert stopped.value.code == 1
    assert 'TRANSCRIPTION_API_KEY_FILE' in caplog.text
    assert 'private-missing' not in caplog.text


# ---------------------------------------------------------------------------
# The capability flags of the interface
# ---------------------------------------------------------------------------

def _flags_of(connector_class):
    """The flags the interface gets for a connector class (None: no connector)."""
    if connector_class is None:
        return dict.fromkeys(
            ('diarization', 'speaker_count', 'exact_speaker_count', 'hotwords',
             'initial_prompt', 'language', 'speaker_embeddings'), False)
    if connector_class is OpenAIWhisperConnector:
        connector = OpenAIWhisperConnector({'api_key': 'k'})
    else:
        connector = ASREndpointConnector({'base_url': ASR_URL, 'return_speaker_embeddings': True})
    from src.services.transcription.base import TranscriptionCapability
    return {
        'diarization': connector.supports_diarization,
        'speaker_count': connector.supports_speaker_count_control,
        'exact_speaker_count': connector.supports_exact_speaker_count,
        'hotwords': connector.supports_hotwords,
        'initial_prompt': connector.supports_initial_prompt,
        'language': connector.supports_language_selection,
        'speaker_embeddings': connector.supports(TranscriptionCapability.SPEAKER_EMBEDDINGS),
    }


def test_the_two_connectors_of_these_tests_differ():
    whisper, endpoint = _flags_of(OpenAIWhisperConnector), _flags_of(ASREndpointConnector)
    assert whisper['diarization'] is False and endpoint['diarization'] is True
    assert whisper['speaker_count'] is False and endpoint['speaker_count'] is True
    assert whisper['speaker_embeddings'] is False and endpoint['speaker_embeddings'] is True


def test_api_config_follows_the_default_connector(state, person):
    body = login_client(app, person).get('/api/config').get_json()
    flags = _flags_of(_connector_class(state))
    assert body['connector_supports_diarization'] is flags['diarization']
    assert body['connector_supports_speaker_count'] is flags['speaker_count']
    assert body['connector_supports_exact_speaker_count'] is flags['exact_speaker_count']
    assert body['connector_supports_hotwords'] is flags['hotwords']
    assert body['connector_supports_initial_prompt'] is flags['initial_prompt']
    assert body['use_asr_endpoint'] is (_connector_class(state) is ASREndpointConnector)


def test_system_info_follows_the_default_connector(state, admin):
    body = login_client(app, admin).get('/api/system/info').get_json()
    flags = _flags_of(_connector_class(state))
    info = body['transcription']
    assert info['supports_diarization'] is flags['diarization']
    assert info['supports_speaker_embeddings'] is flags['speaker_embeddings']
    if state == 'nothing':
        assert info['connector'] == 'unknown' and info['model'] is None
        assert body['asr_enabled'] is False
    elif state == 'environment':
        assert info['connector'] == 'openai_whisper'
        assert body['asr_enabled'] is False
        assert body['transcription_endpoint'] == 'http://env.lan/v1'
    else:
        assert info['connector'] == 'asr_endpoint'
        assert body['asr_enabled'] is True
        # The address of the saved default, not a variable of the environment.
        assert body['transcription_endpoint'] == ASR_URL


def test_the_v1_transcription_capabilities_follow_the_default_connector(state, person):
    body = login_client(app, person).get('/api/v1/transcription').get_json()
    flags = _flags_of(_connector_class(state))
    assert body['capabilities']['diarization'] is flags['diarization']
    assert body['capabilities']['speaker_count_control'] is flags['speaker_count']
    assert body['capabilities']['hotwords'] is flags['hotwords']
    assert body['capabilities']['initial_prompt'] is flags['initial_prompt']
    assert body['connector'] == {'nothing': None, 'environment': 'openai_whisper'}.get(state, 'asr_endpoint')


def test_the_v1_capabilities_diarize_default_follows_the_default_connector(state, person):
    from src.api import api_v1
    assert api_v1._effective_diarize() is (_connector_class(state) is ASREndpointConnector)


def _rendered_with(module, path, user):
    with patch.object(module, 'render_template', return_value='ok') as render:
        response = login_client(app, user).get(path)
    assert response.status_code == 200
    return render.call_args.kwargs


def test_the_main_page_follows_the_default_connector(state, person):
    from src.api import recordings
    values = _rendered_with(recordings, '/', person)
    flags = _flags_of(_connector_class(state))
    assert values['connector_supports_diarization'] is flags['diarization']
    assert values['connector_supports_speaker_count'] is flags['speaker_count']
    assert values['connector_supports_exact_speaker_count'] is flags['exact_speaker_count']
    assert values['connector_supports_hotwords'] is flags['hotwords']
    assert values['connector_supports_initial_prompt'] is flags['initial_prompt']
    assert values['connector_supports_language'] is flags['language']


def test_the_account_page_follows_the_default_connector(state, person):
    from src.api import auth
    values = _rendered_with(auth, '/account', person)
    flags = _flags_of(_connector_class(state))
    assert values['connector_supports_diarization'] is flags['diarization']
    assert values['connector_supports_hotwords'] is flags['hotwords']
    assert values['connector_supports_initial_prompt'] is flags['initial_prompt']
    assert values['connector_supports_language'] is flags['language']
    # Voice matching by embeddings, else the contextual match of a diarizing connector.
    assert values['contextual_labelling_available'] is (
        flags['diarization'] and not flags['speaker_embeddings'])


@pytest.mark.parametrize('diarizes,embeds', [(True, False), (True, True), (False, False)])
def test_the_account_page_with_vectors_computed_on_this_server(nothing, person, diarizes, embeds):
    """A diarizing connector without embeddings and an active local extractor:
    the voice threshold is offered, and the page is told that both matches run.
    A service with vectors of its own, or without diarization, is unchanged."""
    from src.api import auth
    from src.services import local_voice_embeddings
    connector = MagicMock(supports_diarization=diarizes, supports_hotwords=False,
                          supports_initial_prompt=False, supports_language_selection=True)
    connector.supports.return_value = embeds
    local = diarizes and not embeds
    with patch.object(ac, 'default_connector', return_value=connector):
        with patch.object(local_voice_embeddings, 'active', return_value=True) as active:
            values = _rendered_with(auth, '/account', person)
        assert values['local_voice_vectors'] is local
        assert active.called is local
        assert values['speaker_embeddings_enabled'] is (embeds or local)
        assert values['contextual_labelling_available'] is False
        with patch.object(local_voice_embeddings, 'active', return_value=False):
            values = _rendered_with(auth, '/account', person)
        assert values['local_voice_vectors'] is False
        assert values['speaker_embeddings_enabled'] is embeds
        assert values['contextual_labelling_available'] is local


@pytest.mark.parametrize('variable', ['USE_ASR_ENDPOINT', 'ASR_RETURN_SPEAKER_EMBEDDINGS', 'ASR_DIARIZE'])
def test_a_deprecated_flag_alone_turns_no_capability_on(nothing, person, variable):
    """The flags were the fallback of every capability when no connector was found."""
    from src.api import auth, recordings, system
    nothing.setenv(variable, 'true')
    for module in (recordings, system):
        nothing.setattr(module, 'USE_ASR_ENDPOINT', True)
    nothing.setattr(app_config, 'USE_ASR_ENDPOINT', True)
    body = login_client(app, person).get('/api/config').get_json()
    assert not any(body[key] for key in body if key.startswith('connector_supports_'))
    assert body['use_asr_endpoint'] is False
    values = _rendered_with(recordings, '/', person)
    assert not any(values[key] for key in values if key.startswith('connector_supports_'))
    values = _rendered_with(auth, '/account', person)
    assert not any(values[key] for key in values if key.startswith('connector_supports_'))
    assert values['contextual_labelling_available'] is False
    capabilities = login_client(app, person).get('/api/v1/transcription').get_json()['capabilities']
    assert not any(capabilities[key] for key in ('diarization', 'speaker_count_control', 'hotwords', 'initial_prompt'))


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------

def _specifications(connector_class):
    if connector_class is None:
        return None
    if connector_class is OpenAIWhisperConnector:
        return OpenAIWhisperConnector({'api_key': 'k'}).specifications
    return ASREndpointConnector({'base_url': ASR_URL}).specifications


def test_the_upload_size_policy_reads_the_default_connector(state):
    assert _specifications(OpenAIWhisperConnector) != _specifications(ASREndpointConnector)
    with patch.object(recording_ingestion, 'USE_NEW_TRANSCRIPTION_ARCHITECTURE', True), \
         patch.object(recording_ingestion, 'chunking_service', MagicMock()):
        policy = recording_ingestion.resolve_size_policy(
            file=io.BytesIO(b'x' * 1024), form={}, original_filename='talk.wav',
            enforce_upload_limits=True)
    assert policy.connector_specs == _specifications(_connector_class(state))


def test_the_upload_conversion_reads_the_default_connector(state, tmp_path):
    clip = tmp_path / 'clip.wav'
    clip.write_bytes(b'RIFF' + b'\x00' * 512)
    chunker = MagicMock()
    chunker.needs_chunking.return_value = False
    with patch.object(app_config, 'USE_NEW_TRANSCRIPTION_ARCHITECTURE', True), \
         patch.object(app_config, 'chunking_service', chunker):
        specs, needs_chunking = upload_conversion.conversion_settings(str(clip))
    assert specs == _specifications(_connector_class(state))
    assert needs_chunking is False
    assert chunker.needs_chunking.call_args.args[2] == specs
    # AAC is converted for an ASR endpoint: the default connector decides.
    assert registry_module.asr_endpoint_in_use() is (_connector_class(state) is ASREndpointConnector)


def test_the_deprecated_asr_flag_does_not_override_a_saved_default(registry_reset):
    registry_reset.setenv('USE_ASR_ENDPOINT', 'true')
    registry_reset.setenv('ASR_BASE_URL', 'http://env-asr.lan:9000')
    registry_reset.delenv('TRANSCRIPTION_CONNECTOR')
    _reset_registry()
    assert registry_module.asr_endpoint_in_use() is True
    created = ac.create_profile(_profile()).model  # OpenAI Whisper
    ac.set_default(created['id'])
    assert registry_module.asr_endpoint_in_use() is False


# ---------------------------------------------------------------------------
# The voice check
# ---------------------------------------------------------------------------

def test_the_voice_check_reads_the_default_connector(state):
    expected = _connector_class(state)
    assert vec.embeddings_supported() is (expected is ASREndpointConnector)
    unknown = hashlib.sha256(b'unknown').hexdigest()[:16]
    assert (vec.backend_fingerprint() == unknown) is (expected is None)
    if expected is None:
        with pytest.raises(vec.CanaryUnavailable) as raised:
            vec.probe_backend()
        assert str(raised.value) == NOT_CONFIGURED_MESSAGE
        return
    response = TranscriptionResponse(text='test', speaker_embeddings={'SPEAKER_00': [0.1] * 256})
    with patch.object(expected, 'transcribe', autospec=True, return_value=response) as send:
        vec.probe_backend()
    connector, request = send.call_args.args
    if expected is ASREndpointConnector:
        assert connector.base_url == ASR_URL and request.model == 'large-v3'
    else:
        assert connector.config['api_key'] == 'env-key' and request.model is None


def test_the_voice_fingerprint_of_a_saved_default_does_not_depend_on_the_environment(registry_reset):
    _save_default()
    with_environment = vec.backend_fingerprint()
    _remove_environment(registry_reset)
    assert vec.backend_fingerprint() == with_environment


# ---------------------------------------------------------------------------
# A transcription job, and incognito
# ---------------------------------------------------------------------------

def test_a_recording_runs_on_the_default_connector(state, person, caplog):
    recording = _recording(person)
    path = _audio(recording)
    expected = _connector_class(state)
    try:
        if expected is None:
            with caplog.at_level(logging.ERROR):
                # The job returns the message: the queue completes it without a retry.
                message = _run_transcription(recording, path)
            db.session.refresh(recording)
            assert message == NOT_CONFIGURED_MESSAGE
            assert recording.status == 'FAILED'
            assert recording.error_message == NOT_CONFIGURED_MESSAGE
            assert not recording.transcription
            assert NOT_CONFIGURED_MESSAGE in caplog.text
            assert not any(record.exc_info for record in caplog.records)
            return
        with patch.object(expected, 'transcribe', autospec=True,
                          return_value=TranscriptionResponse(text='Some words were said.')) as send:
            _run_transcription(recording, path)
        send.assert_called_once()
        connector, request = send.call_args.args
        if expected is ASREndpointConnector:
            assert connector.base_url == ASR_URL and request.model == 'large-v3'
        else:
            assert connector.config['api_key'] == 'env-key' and request.model == 'whisper-1'
        db.session.refresh(recording)
        assert recording.status != 'FAILED'
        assert recording.transcription == 'Some words were said.'
    finally:
        if os.path.exists(path):
            os.remove(path)


@pytest.mark.parametrize('model', ['whisper-1', 'm_0badc0de'])
def test_a_job_with_a_model_that_no_longer_resolves_fails_with_the_same_message(nothing, person, model):
    recording = _recording(person)
    path = _audio(recording)
    try:
        message = _run_transcription(recording, path, transcription_model=model)
        db.session.refresh(recording)
        assert message == recording.error_message == NOT_CONFIGURED_MESSAGE
        assert recording.status == 'FAILED'
    finally:
        if os.path.exists(path):
            os.remove(path)


def test_the_message_of_a_failed_job_names_the_cause():
    assert NOT_CONFIGURED_MESSAGE == (
        'No default transcription model is configured. An administrator can set one '
        'in Admin > System settings > Transcription models.')
    assert str(TranscriptionNotConfigured()) == NOT_CONFIGURED_MESSAGE


def _incognito(tmp_path, **kwargs):
    wav = tmp_path / 'clip.wav'
    wav.write_bytes(b'RIFF' + b'\x00' * 512)
    converted = MagicMock()
    converted.was_converted = False
    converted.output_path = str(wav)
    converted.mime_type = 'audio/wav'
    chunker = MagicMock()
    chunker.needs_chunking.return_value = False
    chunker.get_audio_duration.return_value = 1.0
    with patch.object(proc, 'convert_if_needed', return_value=converted) as convert, \
         patch.object(proc, 'chunking_service', chunker), \
         patch.object(proc, 'get_codec_info', return_value={}), \
         patch.object(proc, '_generate_incognito_title', return_value='Incognito Recording'), \
         patch.object(proc, 'transcription_tracker') as tracker:
        tracker.check_budget.return_value = (True, 0, None)
        result = proc.transcribe_incognito(str(wav), 'incognito.wav', language='en', **kwargs)
    return result, convert


def test_incognito_runs_on_the_default_connector(state, tmp_path):
    expected = _connector_class(state)
    if expected is None:
        result, convert = _incognito(tmp_path)
        assert result['transcription'] is None
        assert result['error'] == NOT_CONFIGURED_MESSAGE
        assert result['error_type'] == 'configuration'
        convert.assert_not_called()
        return
    with patch.object(expected, 'transcribe', autospec=True,
                      return_value=TranscriptionResponse(text='hello incognito')) as send:
        result, convert = _incognito(tmp_path)
    assert result['transcription'] == 'hello incognito'
    connector, request = send.call_args.args
    assert convert.call_args.kwargs['connector_specs'] == _specifications(expected)
    if expected is ASREndpointConnector:
        assert connector.base_url == ASR_URL and request.model == 'large-v3'
    else:
        assert connector.config['api_key'] == 'env-key' and request.model == 'whisper-1'


# ---------------------------------------------------------------------------
# The admin page
# ---------------------------------------------------------------------------

def test_the_admin_model_list_says_whether_a_default_connector_exists(state, admin):
    body = login_client(app, admin).get('/admin/asr-config').get_json()
    assert body['configured'] is (state != 'nothing')
    if state in ('default only', 'nothing'):
        # An environment without a service is no row of the list, and no model to copy.
        assert body['environment'] is None
        answer = login_client(app, admin).post('/admin/asr-config/import')
        assert answer.status_code >= 400
    else:
        assert body['environment']['connector'] == 'openai_whisper'
    assert (body['default'] is None) is ('default' not in state)


@pytest.mark.parametrize('case', ['unselected', 'broken'])
def test_the_admin_notice_state_without_the_environment(nothing, admin, case):
    if case == 'unselected':
        ac.create_profile(_profile())
    else:
        ac.set_default(_broken_profile()['id'])
    db.session.commit()
    body = login_client(app, admin).get('/admin/asr-config').get_json()
    # No default: the notice. A broken default has its own error on the model.
    assert body['configured'] is (case == 'broken')


def test_the_admin_page_has_the_notice_and_its_text_in_every_language():
    with open(os.path.join(ROOT, 'templates', 'admin.html'), encoding='utf-8') as handle:
        page = handle.read()
    notice = page.split('data-asr-not-configured', 1)
    assert len(notice) == 2
    assert 'v-if="!isTeamAdminOnly && !asrConfigured"' in notice[0][-400:]
    assert "t('adminDashboard.noDefaultModel')" in notice[1][:400]
    # Above the tabs, so it shows on every tab of the admin page.
    assert page.index('data-asr-not-configured') < page.index('data-tabs-scroller')
    with open(os.path.join(ROOT, 'static', 'js', 'admin', 'main.js'), encoding='utf-8') as handle:
        script = handle.read()
    assert 'asrConfigured.value = body.configured !== false;' in script
    locales = os.path.join(ROOT, 'static', 'locales')
    names = sorted(name for name in os.listdir(locales) if name.endswith('.json'))
    assert len(names) == 8
    texts = set()
    for name in names:
        with open(os.path.join(locales, name), encoding='utf-8') as handle:
            text = json.load(handle)['adminDashboard']['noDefaultModel']
        assert text.strip() and '.env' in text
        texts.add(text)
    assert len(texts) == 8
