"""The connector of the job decides, and a profile without a model sends no
model name (#809, in part).

A transcription job runs on the connector of its transcription model: a
saved profile, the marked default, or the environment. Three places still
asked the environment connector: the FunASR staging of a single file, the
timeout that a failed job logs, and incognito mode, where conversion,
chunking and diarization were decided before the profile was resolved. A
profile whose model field is empty also had its id sent to the service as
the model name. With a working environment connector and no saved default
nothing changes.

SHARED-DB: each test removes its own users, recordings and ASR settings.
"""

import logging
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.app import db
from src.models import Recording, TranscriptionUsage, User
from src.services import asr_config as ac
from src.services import voice_embedding_check as vec
from src.services.transcription import TranscriptionResponse, get_registry
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
from src.tasks import processing as proc
from tests.asr_runtime_support import (
    _audio,
    _connector,
    _profile,
    _recording,
    _run_transcription,
    _user,
)
from tests.asr_runtime_support import clean_env, ctx  # noqa: F401  (fixtures)


@pytest.fixture
def job(clean_env):
    """A recording with its audio file, removed afterwards."""
    user = _user()
    recording = _recording(user)
    path = _audio(recording)
    try:
        yield recording, path
    finally:
        db.session.rollback()
        if os.path.exists(path):
            os.remove(path)
        TranscriptionUsage.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        Recording.query.filter_by(id=recording.id).delete()
        User.query.filter_by(id=user.id).delete()
        db.session.commit()


def _asr_profile(model, **config):
    return ac.create_profile(_profile(
        'Own service', connector='asr_endpoint',
        config={'base_url': 'http://asr.test:9000', 'model': model, **config})).model


def _incognito(tmp_path, env_connector, **kwargs):
    """Runs transcribe_incognito on a small file. Returns the result, the
    conversion call, the chunking service and the registry."""
    wav = tmp_path / 'clip.wav'
    wav.write_bytes(b'RIFF' + b'\x00' * 512)
    converted = MagicMock()
    converted.was_converted = False
    converted.output_path = str(wav)
    converted.mime_type = 'audio/wav'
    chunker = MagicMock()
    chunker.needs_chunking.return_value = False
    chunker.get_audio_duration.return_value = 1.0
    # The connector of the environment is the active connector of the registry.
    # The registry itself stays, so a saved profile still builds its own connector.
    with patch.object(get_registry(), 'get_active_connector', return_value=env_connector) as active, \
         patch.object(proc, 'convert_if_needed', return_value=converted) as convert, \
         patch.object(proc, 'chunking_service', chunker), \
         patch.object(proc, 'get_codec_info', return_value={}), \
         patch.object(proc, '_generate_incognito_title', return_value='Incognito Recording'), \
         patch.object(proc, 'transcription_tracker') as tracker:
        tracker.check_budget.return_value = (True, 0, None)
        result = proc.transcribe_incognito(str(wav), 'incognito.wav', language='en', **kwargs)
    return result, convert, chunker, SimpleNamespace(get_active_connector=active)


# ---------------------------------------------------------------------------
# A profile without a model
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('model', ['', 'tiny'])
def test_the_model_of_a_job_is_the_model_of_its_profile_or_none(clean_env, model):
    created = _asr_profile(model)
    # Without a choice and without a default, the environment connector is left to the caller.
    assert proc._resolve_transcription_connector(None) == (None, 'whisper-1')
    connector, job_model = proc._resolve_transcription_connector(created['id'])
    assert isinstance(connector, ASREndpointConnector)
    assert job_model == (model or None)
    ac.set_default(created['id'])
    assert proc._resolve_transcription_connector(None)[1] == (model or None)


@pytest.mark.parametrize('chosen', ['by the job', 'as the default'])
@pytest.mark.parametrize('model', ['', 'tiny'])
def test_a_recording_on_a_profile_without_a_model_sends_no_model_name(job, chosen, model):
    recording, path = job
    created = _asr_profile(model)
    if chosen == 'as the default':
        ac.set_default(created['id'])
    with patch.object(ASREndpointConnector, 'transcribe', autospec=True,
                      return_value=TranscriptionResponse(text='Some words were said.')) as send:
        # A queued job has the profile id as its model (resolve_transcription_model).
        _run_transcription(recording, path, transcription_model=created['id'])
    send.assert_called_once()
    connector, request = send.call_args.args
    assert connector.base_url == 'http://asr.test:9000'
    assert request.model == (model or None)
    db.session.refresh(recording)
    assert recording.transcription == 'Some words were said.'


@pytest.mark.parametrize('model', ['', 'tiny'])
def test_incognito_on_a_default_profile_without_a_model_sends_no_model_name(clean_env, tmp_path, model):
    ac.set_default(_asr_profile(model)['id'])
    db.session.commit()
    with patch.object(ASREndpointConnector, 'transcribe', autospec=True,
                      return_value=TranscriptionResponse(text='hello incognito')) as send:
        result, _, _, registry = _incognito(tmp_path, _connector(text='wrong'))
    send.assert_called_once()
    assert send.call_args.args[1].model == (model or None)
    assert result['transcription'] == 'hello incognito'
    registry.get_active_connector.assert_not_called()


@pytest.mark.parametrize('model', ['', 'tiny'])
def test_the_voice_check_on_a_default_profile_without_a_model_sends_no_model_name(clean_env, model):
    ac.set_default(_asr_profile(model, return_speaker_embeddings=True)['id'])
    response = TranscriptionResponse(text='test', speaker_embeddings={'SPEAKER_00': [0.1] * 256})
    with patch.object(ASREndpointConnector, 'transcribe', return_value=response) as send:
        vec.probe_backend()
    assert send.call_args.args[0].model == (model or None)


# ---------------------------------------------------------------------------
# The connector of the job
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('job_provider, environment, staged', [
    ('funasr', 'openai_whisper', True),
    ('test-connector', 'funasr', False),
])
def test_funasr_staging_follows_the_connector_of_the_job(job, job_provider, environment, staged):
    recording, path = job
    connector = _connector()
    connector.PROVIDER_NAME = job_provider
    registry = MagicMock()
    registry.get_active_connector_name.return_value = environment
    urls = ['https://bucket.test/staged.mp3']
    with patch('src.services.asr_config.resolve_asr_connector', return_value=(connector, 'small')), \
         patch('src.services.transcription.registry.get_registry', return_value=registry), \
         patch('src.services.transcription.connectors.alibaba_funasr.prepare_funasr_file_url',
               return_value=(True, urls)) as prepare, \
         patch('src.services.transcription.connectors.alibaba_funasr.cleanup_funasr_staging') as cleanup:
        _run_transcription(recording, path, transcription_model='m_x')
    request = connector.transcribe.call_args.args[0]
    if staged:
        prepare.assert_called_once()
        cleanup.assert_called_once()
        assert request.extra_options == {'funasr_file_urls': urls}
    else:
        prepare.assert_not_called()
        cleanup.assert_not_called()
        assert not request.extra_options


def test_a_timeout_logs_the_timeout_of_the_connector_of_the_job(job, caplog):
    recording, path = job
    connector = _connector()
    connector.timeout = 77
    connector.transcribe.side_effect = TimeoutError('the request timed out')
    environment = _connector()
    environment.timeout = 999
    registry = MagicMock()
    registry.get_active_connector.return_value = environment
    with caplog.at_level(logging.ERROR), \
         patch('src.services.asr_config.resolve_asr_connector', return_value=(connector, 'small')), \
         patch('src.services.transcription.registry.get_registry', return_value=registry):
        try:
            _run_transcription(recording, path, transcription_model='m_x')
        except Exception:  # noqa: BLE001  (the job runner retries a failed job)
            pass
    connector.transcribe.assert_called_once()
    assert 'configured connector timeout: 77s' in caplog.text
    assert '999s' not in caplog.text  # with the unit: the log also has line numbers


def test_incognito_takes_conversion_chunking_and_diarization_from_the_connector_of_the_job(
        ctx, clean_env, tmp_path):
    connector = _connector(text='hello incognito')
    connector.supports_diarization = True
    connector.default_diarize = True
    environment = _connector(text='wrong')
    with patch('src.services.asr_config.resolve_asr_connector', return_value=(connector, 'small')):
        result, convert, chunker, registry = _incognito(tmp_path, environment, transcription_model='m_x')
    assert result['transcription'] == 'hello incognito'
    assert convert.call_args.kwargs['connector_specs'] is connector.specifications
    assert chunker.needs_chunking.call_count == 2
    assert all(call.args[2] is connector.specifications for call in chunker.needs_chunking.call_args_list)
    request = connector.transcribe.call_args.args[0]
    assert request.diarize is True and request.model == 'small'
    registry.get_active_connector.assert_not_called()
    environment.transcribe.assert_not_called()


# ---------------------------------------------------------------------------
# No saved default: the environment, as before. These two tests also pass on
# the code before the change.
# ---------------------------------------------------------------------------

def test_a_recording_without_a_saved_default_runs_on_the_environment_connector(job):
    recording, path = job
    environment = _connector()
    with patch('src.services.transcription.get_connector', return_value=environment) as get_connector:
        _run_transcription(recording, path)
    get_connector.assert_called_once_with()
    environment.transcribe.assert_called_once()
    assert environment.transcribe.call_args.args[0].model == 'whisper-1'


def test_incognito_without_a_saved_default_runs_on_the_environment_connector(ctx, clean_env, tmp_path):
    environment = _connector(text='hello incognito')
    environment.supports_diarization = True
    environment.default_diarize = True
    result, convert, chunker, registry = _incognito(tmp_path, environment)
    assert result['transcription'] == 'hello incognito'
    registry.get_active_connector.assert_called_once_with()
    assert convert.call_args.kwargs['connector_specs'] is environment.specifications
    assert all(call.args[2] is environment.specifications for call in chunker.needs_chunking.call_args_list)
    request = environment.transcribe.call_args.args[0]
    assert request.diarize is True and request.model == 'whisper-1'


def test_incognito_on_a_broken_profile_does_not_fall_back_to_the_environment(ctx, clean_env, tmp_path):
    environment = _connector(text='wrong')
    error = ac.ASRProfileUnavailable('m_broken', 'Broken', 'no key')
    with patch('src.services.asr_config.resolve_asr_connector', side_effect=error):
        result, _, _, registry = _incognito(tmp_path, environment, transcription_model='m_x')
    assert result['transcription'] is None and result['error']
    registry.get_active_connector.assert_not_called()
    environment.transcribe.assert_not_called()
