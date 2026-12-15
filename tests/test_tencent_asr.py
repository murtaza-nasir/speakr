"""Tencent ASR contract tests. No credentials or external network required."""
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import tencent_asr as mod
from src.services.transcription.exceptions import ConfigurationError, ProviderError, TranscriptionError


@pytest.fixture
def connector():
    return mod.TencentASRConnector({'secret_id': 'test-id', 'secret_key': 'test-secret',
                                   'poll_interval': .001, 'timeout': .5})


def request(data=b'audio', **kwargs):
    return TranscriptionRequest(audio_file=io.BytesIO(data), filename='test.wav', **kwargs)


def transport(monkeypatch, responses):
    calls = []
    def handler(req):
        calls.append((req.headers['X-TC-Action'], json.loads(req.content)))
        value = responses.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value)
        return httpx.Response(200, json={'Response': value})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod.httpx, 'Client', lambda **kwargs: client)
    return calls


def test_submit_poll_parse_and_no_duplicate_submit(connector, monkeypatch):
    calls = transport(monkeypatch, [
        {'Data': {'TaskId': 42}}, 503, httpx.ReadTimeout('hidden'),
        {'Error': {'Code': 'RequestLimitExceeded.UinLimitExceeded'}},
        {'Data': {'Status': 1}},
        {'Data': {'Status': 2, 'AudioDuration': 2.5, 'ResultDetail': [
            {'FinalSentence': '你好', 'StartMs': 0, 'EndMs': 1200, 'SpeakerId': 0},
            {'FinalSentence': '测试', 'StartMs': 1300, 'EndMs': 2500, 'SpeakerId': 1}]}}])
    result = connector.transcribe(request(diarize=True, hotwords='志恒, Skill,志恒', model='whisper-1'))
    assert [c[0] for c in calls].count('CreateRecTask') == 1
    payload = calls[0][1]
    assert payload['DataLen'] == 5 and payload['SourceType'] == 1
    assert payload['EngineModelType'] == '16k_zh_en_meeting'
    assert payload['HotwordList'] == '志恒|5,Skill|5'
    assert result.text == '你好\n测试'
    assert result.segments[0].start_time == 0
    assert result.segments[0].end_time == 1.2
    assert result.speakers == ['SPEAKER_00', 'SPEAKER_01']
    assert result.duration == 2.5


def test_off_toggle_and_model_override(connector):
    req = request(diarize=False, model='16k_zh_en_2.0')
    assert connector._parameters(req)['SpeakerDiarization'] == 0
    result = connector._parse_result({'ResultDetail': [
        {'FinalSentence': 'hello', 'SpeakerId': 0, 'StartMs': 0, 'EndMs': 10}]}, req.model, False)
    assert result.speakers is None and not result.has_diarization()


@pytest.mark.parametrize('config', [{}, {'secret_id': 'a'},
    {'secret_id': 'a', 'secret_key': 'b', 'model': 'whisper'},
    {'secret_id': 'a', 'secret_key': 'b', 'timeout': 'nan'},
    {'secret_id': 'a', 'secret_key': 'b', 'poll_interval': 0},
    {'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': 7},
    {'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': True},
    {'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': {'vp1': 'A'}},
    {'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': ['vp1', 2]},
    {'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': ['vp1', None]}])
def test_invalid_config(config):
    with pytest.raises(ConfigurationError):
        mod.TencentASRConnector(config)


@pytest.mark.parametrize('value, ids', [
    (None, []), ('', []), (' , ,', []), ([], []),
    (' b , a,b,, c ', ['b', 'a', 'c']),
    ([' b ', 'a', 'b', '', 'c'], ['b', 'a', 'c']),
    (('a', 'a'), ['a'])])
def test_voiceprint_ids_are_trimmed_and_kept_once_in_the_order_given(value, ids):
    c = mod.TencentASRConnector({'secret_id': 'a', 'secret_key': 'b', 'voiceprint_ids': value})
    assert c.voiceprint_ids == ids
    params = c._parameters(request(diarize=True))
    assert params.get('SpeakerRoles', []) == [{'VoicePrintId': i} for i in ids]
    assert params['SpeakerDiarization'] == (3 if ids else 1)


@pytest.mark.parametrize('words, kept', [
    ('a|100,alpha', 'alpha|5'),
    ('中' * 11 + ',' + '中' * 10, '中' * 10 + '|5'),
    (','.join(str(i) for i in range(129)), ','.join(f'{i}|5' for i in range(128)))])
def test_hotwords_tencent_cannot_take_are_left_out(connector, words, kept):
    assert connector._parameters(request(hotwords=words))['HotwordList'] == kept


def test_hotword_table_used_when_no_request_hotword_fits():
    connector = mod.TencentASRConnector({'secret_id': 'test-id', 'secret_key': 'test-secret',
                                         'hotword_id': 'table-1'})
    params = connector._parameters(request(hotwords='a|1'))
    assert 'HotwordList' not in params and params['HotwordId'] == 'table-1'


def test_quota_error_no_secrets(connector, monkeypatch):
    calls = transport(monkeypatch, [{'Error': {'Code': 'FailedOperation.UserHasNoAmount',
                                              'Message': 'SECRET URL PRIVATE'}}])
    with pytest.raises(ProviderError, match='recording-file ASR quota') as exc:
        connector.transcribe(request())
    assert 'SECRET' not in str(exc.value) and len(calls) == 1


def test_submission_transport_failure_never_retries(connector, monkeypatch):
    calls = transport(monkeypatch, [httpx.ReadTimeout('PRIVATE')])
    with pytest.raises(TranscriptionError, match='not retried') as exc:
        connector.transcribe(request())
    assert len(calls) == 1 and 'PRIVATE' not in str(exc.value)


def test_poll_deadline_retains_task_id(connector, monkeypatch):
    monkeypatch.setattr(connector, '_call', lambda *args: {'Status': 1})
    with pytest.raises(TranscriptionError, match='task 42: polling timed out'):
        connector._poll(None, 42)


def test_empty_audio_never_submits(connector, monkeypatch):
    monkeypatch.setattr(connector, '_call', Mock(side_effect=AssertionError('network')))
    with pytest.raises(TranscriptionError, match='empty'):
        connector.transcribe(request(b''))


@pytest.mark.parametrize('status', [2, 3])
def test_large_file_uses_private_staging_and_cleans_terminal(connector, monkeypatch, status):
    monkeypatch.setattr(mod, 'INLINE_LIMIT', 5)
    storage = Mock()
    locator = object()
    def stage(path, req, *args):
        assert mod.Path(path).read_bytes() == b'123456'
        return storage, locator, 'https://bucket/file?signed=PRIVATE'
    monkeypatch.setattr(connector, '_stage', stage)
    calls = transport(monkeypatch, [{'Data': {'TaskId': 42}}, {'Data': {'Status': status, 'Result': 'text'}}])
    if status == 2:
        assert connector.transcribe(request(b'123456')).text == 'text'
    else:
        with pytest.raises(TranscriptionError, match='task 42 failed'):
            connector.transcribe(request(b'123456'))
    assert calls[0][1]['SourceType'] == 0 and 'Data' not in calls[0][1]
    storage.delete.assert_called_once_with(locator, missing_ok=True)


def test_ambiguous_submission_preserves_staging(connector, monkeypatch):
    monkeypatch.setattr(mod, 'INLINE_LIMIT', 5)
    storage = Mock()
    monkeypatch.setattr(connector, '_stage', lambda *args: (storage, object(), 'https://bucket/file'))
    transport(monkeypatch, [httpx.ReadTimeout('private')])
    with pytest.raises(TranscriptionError):
        connector.transcribe(request(b'123456'))
    storage.delete.assert_not_called()


def test_staging_requires_s3(connector, monkeypatch):
    import src.services.storage as module
    monkeypatch.setattr(module, 'get_storage_service', lambda: SimpleNamespace(s3=None))
    with pytest.raises(ConfigurationError, match='over 5 MiB'):
        connector._stage('/unused', request())


def test_registry_isolates_credentials_and_model(monkeypatch):
    from src.services.transcription.registry import get_registry
    monkeypatch.setenv('TENCENT_SECRET_ID', 'tencent-id')
    monkeypatch.setenv('TENCENT_SECRET_KEY', 'tencent-key')
    monkeypatch.setenv('TRANSCRIPTION_API_KEY', 'foreign')
    monkeypatch.setenv('TRANSCRIPTION_MODEL', 'whisper-1')
    monkeypatch.setenv('TRANSCRIPTION_BASE_URL', 'https://untrusted')
    registry = get_registry()
    config = registry._build_config_from_env('tencent_asr')
    connector = registry.create_connector('tencent_asr', config)
    assert connector.secret_id == 'tencent-id'
    assert connector.secret_key == 'tencent-key'
    assert connector.model == '16k_zh_en_meeting'
    assert 'base_url' not in config


def test_inline_boundary(connector, monkeypatch):
    monkeypatch.setattr(mod, 'INLINE_LIMIT', 5)
    monkeypatch.setattr(connector, '_stage', Mock(side_effect=AssertionError('unexpected staging')))
    calls = transport(monkeypatch, [{'Data': {'TaskId': 42}}, {'Data': {'Status': 2, 'Result': 'ok'}}])
    assert connector.transcribe(request(b'12345')).text == 'ok'
    assert calls[0][1]['SourceType'] == 1


def test_file_limit_before_upload(connector, monkeypatch):
    monkeypatch.setattr(mod, 'INLINE_LIMIT', 5)
    monkeypatch.setattr(mod, 'FILE_LIMIT', 10)
    monkeypatch.setattr(connector, '_stage', Mock(side_effect=AssertionError('unexpected staging')))
    with pytest.raises(TranscriptionError, match='exceeds'):
        connector.transcribe(request(b'12345678901'))


def test_staging_presigns_and_cleans_partial_failure(connector, monkeypatch, tmp_path):
    import src.services.storage as module
    backend = Mock()
    backend.build_locator.return_value = 's3://bucket/tencent-asr/test.wav'
    backend.presign_get_url.return_value = 'https://bucket/test?signed=PRIVATE'
    monkeypatch.setattr(module, 'get_storage_service', lambda: SimpleNamespace(s3=backend))
    path = tmp_path / 'audio'
    path.write_bytes(b'audio')
    actual_backend, locator, url = connector._stage(str(path), request())
    assert actual_backend is backend and 'signed=' in url
    assert backend.upload_local_file.call_args.args[1].startswith('tencent-asr/')
    backend.presign_get_url.assert_called_once_with(locator, expires_seconds=86400)
    backend.presign_get_url.side_effect = RuntimeError('PRIVATE')
    with pytest.raises(TranscriptionError) as exc:
        connector._stage(str(path), request())
    assert 'PRIVATE' not in str(exc.value)
    backend.delete.assert_called_once()


def test_submission_rejection_removes_staging(connector, monkeypatch):
    monkeypatch.setattr(mod, 'INLINE_LIMIT', 5)
    storage = Mock()
    monkeypatch.setattr(connector, '_stage', lambda *args: (storage, 'locator', 'https://bucket/file'))
    transport(monkeypatch, [{'Error': {'Code': 'AuthFailure.SecretIdNotFound'}}])
    with pytest.raises(ProviderError):
        connector.transcribe(request(b'123456'))
    storage.delete.assert_called_once_with('locator', missing_ok=True)


@pytest.mark.parametrize('envelope', [[], {'Data': []}, {'Error': 'bad'}, {}])
def test_malformed_response_is_safe(connector, monkeypatch, envelope):
    transport(monkeypatch, [envelope])
    with pytest.raises(ProviderError, match='invalid JSON'):
        connector.transcribe(request())


def test_unknown_speaker_not_fabricated(connector):
    result = connector._parse_result({'ResultDetail': [
        {'FinalSentence': 'one', 'SpeakerId': -1}, {'FinalSentence': 'two'}]}, mod.MODELS[0], True)
    assert not result.has_diarization()
    assert result.segments[0].start_time is None


def test_cos_client_configuration_and_private_upload(tmp_path):
    from unittest.mock import patch
    from src.services.storage.s3 import S3StorageBackend
    backend=S3StorageBackend(bucket='test-123',region='ap-hongkong',
                             endpoint_url='https://cos.ap-hongkong.myqcloud.com')
    with patch('boto3.client') as factory:
        backend._create_client()
        config=factory.call_args.kwargs['config']
        assert config.s3['addressing_style']=='virtual'
        assert config.request_checksum_calculation=='when_required'
        assert config.response_checksum_validation=='when_required'
    path=tmp_path/'audio.webm'
    path.write_bytes(b'original audio unchanged')
    fake=Mock()
    with patch.object(backend,'_get_client',return_value=fake), patch.object(backend,'stat'):
        backend.upload_local_file(str(path),'recordings/audio.webm',acl='private')
        fake.upload_file.assert_called_once_with(str(path),'test-123','recordings/audio.webm',ExtraArgs={'ACL':'private'})
    assert path.read_bytes()==b'original audio unchanged'


def test_webm_pipeline_preserves_original_even_when_compression_enabled(tmp_path,monkeypatch):
    import src.utils.audio_conversion as conversion
    p=tmp_path/'meeting.webm'
    p.write_bytes(b'original webm bytes')
    monkeypatch.setattr(conversion,'AUDIO_COMPRESS_UPLOADS',True)
    monkeypatch.setattr(conversion,'get_codec_info',Mock(side_effect=AssertionError('must not inspect or convert')))
    result=conversion.convert_if_needed(str(p),connector_specs=mod.TencentASRConnector.SPECIFICATIONS)
    assert result.output_path==str(p)
    assert not result.was_compressed and not result.was_converted
    assert p.read_bytes()==b'original webm bytes'

def test_enrolled_roles_require_meeting_engine_and_diarization():
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key',
                                'voiceprint_ids': ' first,second,first '})
    params = c._parameters(request(diarize=True))
    assert params['SpeakerRoles'] == [{'VoicePrintId': 'first'}, {'VoicePrintId': 'second'}]
    assert params['SpeakerDiarization'] == 3
    for req in (request(diarize=False), request(diarize=True, model='16k_zh_en_2.0')):
        params = c._parameters(req)
        assert params['SpeakerDiarization'] != 3 and 'SpeakerRoles' not in params


def test_enrolled_names_survive_chunk_merge_and_storage():
    from src.tasks.processing import merge_diarized_chunks
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key', 'voiceprint_ids': 'vp1'})
    detail = [{'FinalSentence': 'hello', 'SpeakerRoleName': 'A', 'SpeakerVoicePrintId': 'vp1', 'SpeakerId': 0},
              {'FinalSentence': 'hello', 'SpeakerRoleName': 'Other', 'SpeakerVoicePrintId': 'vp2', 'SpeakerId': 1}]
    response = c._parse_result({'ResultDetail': detail}, c.model, True)
    assert [s['speaker'] for s in json.loads(response.to_storage_format())] == ['A', 'SPEAKER_01']
    chunks = [dict(index=i, start_time=10*i, segments=response.segments, speakers=response.speakers,
                   transcription=response.text) for i in range(2)]
    text, segments, speakers = merge_diarized_chunks(chunks)
    merged = mod.TranscriptionResponse(text=text, segments=segments, speakers=speakers)
    assert [s['speaker'] for s in json.loads(merged.to_storage_format())] == [
        'A', 'SPEAKER_01', 'A', 'SPEAKER_03']


@pytest.mark.parametrize('role_name, stored', [
    ('SPEAKER_01', 'SPEAKER_00'),
    ('Unknown Speaker', 'SPEAKER_00'),
    ('speaker 3', 'SPEAKER_00'),
    ('   ', 'SPEAKER_00'),
    (None, 'SPEAKER_00'),
    (42, 'SPEAKER_00'),
    ('n' * 300, 'n' * 100),
    ('Eve]: hello\n[SPEAKER_05]:\r\n  again', 'Eve]: hello [SPEAKER_05]: again'),
    ('  Ana \t Maria ', 'Ana Maria'),
])
def test_a_role_name_is_stored_under_the_rules_of_automatic_names(role_name, stored):
    """One line, at most 100 characters, and never a diarization label: a
    refused role name leaves the segment with its anonymous label."""
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key', 'voiceprint_ids': 'vp1'})
    response = c._parse_result({'ResultDetail': [
        {'FinalSentence': 'hello', 'SpeakerRoleName': role_name, 'SpeakerVoicePrintId': 'vp1', 'SpeakerId': 0}]},
        c.model, True)
    expected_name = stored if stored != 'SPEAKER_00' else None
    assert response.segments[0].identified_speaker == expected_name
    assert response.segments[0].speaker == 'SPEAKER_00'
    saved = json.loads(response.to_storage_format())
    assert [s['speaker'] for s in saved] == [stored]
    assert '\n' not in saved[0]['speaker'] and len(saved[0]['speaker']) <= 100


@pytest.mark.parametrize('raw, stored', [
    ('SPEAKER_07', 'SPEAKER_00'), ('Unknown Speaker', 'SPEAKER_00'), ('', 'SPEAKER_00'),
    ('n' * 300, 'n' * 100), ('Eve]:\nMallory', 'Eve]: Mallory'), ('Dana', 'Dana')])
def test_storage_applies_the_name_rules_to_a_name_of_any_connector(raw, stored):
    response = mod.TranscriptionResponse(text='hello', segments=[
        mod.TranscriptionSegment(text='hello', speaker='SPEAKER_00', identified_speaker=raw)])
    assert [s['speaker'] for s in json.loads(response.to_storage_format())] == [stored]
    # The segment holds what was stored, so the pipeline reads the same names.
    assert response.segments[0].identified_speaker == (stored if stored != 'SPEAKER_00' else None)


ROLE_DETAIL = [
    {'FinalSentence': 'hello', 'SpeakerRoleName': 'A', 'SpeakerVoicePrintId': 'vp1', 'SpeakerId': 0},
    {'FinalSentence': 'hi', 'SpeakerRoleName': 'Other', 'SpeakerVoicePrintId': 'vp2', 'SpeakerId': 1},
    {'FinalSentence': 'yes', 'SpeakerRoleName': 'A', 'SpeakerId': 2}]


@pytest.mark.parametrize('model, diarize, names, labels', [
    ('16k_zh_en_meeting', True, ['A', None, None], ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02']),
    ('16k_zh_en_2.0', True, [None, None, None], ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02']),
    ('16k_zh_en_meeting', False, [None, None, None], [None, None, None]),
    ('16k_zh_en_2.0', False, [None, None, None], [None, None, None])])
def test_a_role_name_is_read_only_from_a_diarized_meeting_engine_result(model, diarize, names, labels):
    """The name of a sentence is taken when the request was diarized, the
    engine is the meeting engine and the voiceprint ID is one of the option."""
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key', 'voiceprint_ids': 'vp1'})
    response = c._parse_result({'ResultDetail': ROLE_DETAIL}, model, diarize)
    assert [s.identified_speaker for s in response.segments] == names
    assert [s.speaker for s in response.segments] == labels
    assert response.has_diarization() is diarize


def test_role_names_are_ignored_without_voiceprint_ids():
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key'})
    response = c._parse_result({'ResultDetail': ROLE_DETAIL}, c.model, True)
    assert [s.identified_speaker for s in response.segments] == [None, None, None]
    assert 'SpeakerRoles' not in c._parameters(request(diarize=True))


@pytest.mark.parametrize('diarize, mode, stored', [
    (True, 3, ['A', 'SPEAKER_01', 'SPEAKER_02']),
    (False, 1, None)])
def test_role_recognition_from_the_request_to_the_stored_transcript(monkeypatch, diarize, mode, stored):
    """With diarization off no voiceprint ID is sent, so the paid option is
    not requested, and a role name in the answer is not used."""
    c = mod.TencentASRConnector({'secret_id': 'id', 'secret_key': 'key', 'voiceprint_ids': 'vp1, vp9',
                                'poll_interval': .001, 'timeout': .5})
    calls = transport(monkeypatch, [{'Data': {'TaskId': 7}},
                                    {'Data': {'Status': 2, 'ResultDetail': ROLE_DETAIL}}])
    result = c.transcribe(request(diarize=diarize))
    payload = calls[0][1]
    assert payload['SpeakerDiarization'] == mode
    assert payload.get('SpeakerRoles') == ([{'VoicePrintId': 'vp1'}, {'VoicePrintId': 'vp9'}] if diarize else None)
    assert result.has_diarization() is diarize
    if diarize:
        assert [s['speaker'] for s in json.loads(result.to_storage_format())] == stored
    else:
        assert [(s.speaker, s.identified_speaker) for s in result.segments] == [(None, None)] * 3


@pytest.mark.parametrize('locale', ['en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh'])
def test_every_option_has_a_label_in_every_language(locale):
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, 'static', 'locales', f'{locale}.json'), encoding='utf-8') as handle:
        labels = json.load(handle)['adminDashboard']['asrFields']
    for name in mod.TencentASRConnector.get_config_schema()['properties']:
        assert labels.get(name, '').strip(), f'{locale}: no label for {name}'


def test_the_form_has_an_english_label_for_every_option():
    import os
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, 'static', 'js', 'modules', 'admin', 'asr-models.js'), encoding='utf-8') as handle:
        source = handle.read()
    block = source[source.index('export const FIELD_LABELS'):]
    block = block[:block.index('});')]
    for name in mod.TencentASRConnector.get_config_schema()['properties']:
        assert re.search(rf"^\s*{name}: '", block, re.M), f'FIELD_LABELS has no {name}'


def test_the_voiceprint_option_is_a_text_field_with_a_description():
    option = mod.TencentASRConnector.get_config_schema()['properties']['voiceprint_ids']
    assert (option['type'], option['default']) == ('string', '')
    assert 'Tencent' in option['description'] and 'TENCENT_' not in option['description']
