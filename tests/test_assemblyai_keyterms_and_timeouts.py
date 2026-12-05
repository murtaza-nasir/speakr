"""AssemblyAI request changes for #794 and the upload timeouts of #795.

#794: from 8 December 2026 AssemblyAI's default model is assemblyai-stt-3-7,
which rejects word_boost. Hotwords go out as keyterms_prompt within the
term limit of the model, the current models are accepted, and
disfluencies=false keeps filler words out unless the setting is off.

#795: the audio file goes out in one request body, and the httpx write
timeout limits the total upload time, so the upload gets its own, longer
write timeout. No test touches the network.
"""

import io
import logging

import httpx
import pytest
from unittest.mock import patch

from src.services.transcription.base import (
    TranscriptionRequest, UPLOAD_WRITE_TIMEOUT_SECONDS,
)
from src.services.transcription.connectors.assemblyai import AssemblyAITranscriptionConnector


def _conn(**cfg):
    base = {'api_key': 'fake', 'poll_interval': 0}
    base.update(cfg)
    return AssemblyAITranscriptionConnector(base)


def _req(**kw):
    kw.setdefault('audio_file', io.BytesIO(b'audio-bytes'))
    kw.setdefault('filename', 'a.mp3')
    kw.setdefault('language', 'en')
    kw.setdefault('diarize', False)
    return TranscriptionRequest(**kw)


def _terms(n):
    return ', '.join(f'term{i}' for i in range(n))


# --- keyterms_prompt -----------------------------------------------------------

def test_hotwords_go_out_as_keyterms_prompt_in_resolved_order():
    p = _conn(model='assemblyai-stt-3-7')._build_payload(_req(hotwords='Zeta, Alpha,  Mid ,,'), 'u')
    assert p['keyterms_prompt'] == ['Zeta', 'Alpha', 'Mid']
    assert 'word_boost' not in p and 'boost_param' not in p


def test_no_hotwords_no_keyterms_prompt():
    for hotwords in (None, '', ' , '):
        p = _conn()._build_payload(_req(hotwords=hotwords), 'u')
        assert 'keyterms_prompt' not in p and 'word_boost' not in p


@pytest.mark.parametrize('model', ['assemblyai-stt-3-7', 'universal-3-5-pro'])
def test_current_models_are_accepted(model):
    p = _conn(model=model)._build_payload(_req(), 'u')
    assert p['speech_models'] == [model]


def test_older_models_are_still_accepted():
    p = _conn(model='universal-3-pro,universal-2,slam-1')._build_payload(_req(), 'u')
    assert p['speech_models'] == ['universal-3-pro', 'universal-2', 'slam-1']


def test_stt_3_7_takes_1000_terms():
    p = _conn(model='assemblyai-stt-3-7')._build_payload(_req(hotwords=_terms(1000)), 'u')
    assert len(p['keyterms_prompt']) == 1000


def test_stt_3_7_truncates_past_1000_with_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger='src.services.transcription.connectors.assemblyai'):
        p = _conn(model='assemblyai-stt-3-7')._build_payload(_req(hotwords=_terms(1005)), 'u')
    assert p['keyterms_prompt'] == [f'term{i}' for i in range(1000)]
    assert any('1005 hotwords' in r.getMessage() for r in caplog.records)


def test_universal_2_truncates_past_200():
    p = _conn(model='universal-2')._build_payload(_req(hotwords=_terms(250)), 'u')
    assert p['keyterms_prompt'] == [f'term{i}' for i in range(200)]


def test_fallback_list_uses_the_lowest_limit():
    p = _conn(model='assemblyai-stt-3-7,universal-2')._build_payload(_req(hotwords=_terms(300)), 'u')
    assert len(p['keyterms_prompt']) == 200


def test_account_default_takes_1000_terms():
    p = _conn()._build_payload(_req(hotwords=_terms(1200)), 'u')
    assert 'speech_models' not in p
    assert len(p['keyterms_prompt']) == 1000


def test_foreign_model_counts_as_account_default():
    p = _conn(model='large-v3')._build_payload(_req(hotwords=_terms(300)), 'u')
    assert 'speech_models' not in p
    assert len(p['keyterms_prompt']) == 300


# --- disfluencies --------------------------------------------------------------

def test_disfluencies_false_is_sent_by_default():
    assert _conn()._build_payload(_req(), 'u')['disfluencies'] is False


@pytest.mark.parametrize('value', [False, 'false', '0', 'no', ''])
def test_disfluencies_omitted_when_the_setting_is_off(value):
    p = _conn(remove_disfluencies=value)._build_payload(_req(), 'u')
    assert 'disfluencies' not in p


@pytest.mark.parametrize('value', [True, 'true', 'TRUE', '1', 'yes'])
def test_disfluencies_false_when_the_setting_is_on(value):
    assert _conn(remove_disfluencies=value)._build_payload(_req(), 'u')['disfluencies'] is False


def test_registry_reads_the_assemblyai_settings(monkeypatch):
    from src.services.transcription.registry import get_registry
    registry = get_registry()
    monkeypatch.delenv('ASSEMBLYAI_REMOVE_DISFLUENCIES', raising=False)
    monkeypatch.delenv('ASSEMBLYAI_UPLOAD_TIMEOUT', raising=False)
    c = AssemblyAITranscriptionConnector(registry._build_config_from_env('assemblyai') | {'api_key': 'k'})
    assert c.remove_disfluencies is True
    assert c.upload_timeout == UPLOAD_WRITE_TIMEOUT_SECONDS

    monkeypatch.setenv('ASSEMBLYAI_REMOVE_DISFLUENCIES', 'false')
    monkeypatch.setenv('ASSEMBLYAI_UPLOAD_TIMEOUT', '3600')
    c = AssemblyAITranscriptionConnector(registry._build_config_from_env('assemblyai') | {'api_key': 'k'})
    assert c.remove_disfluencies is False
    assert c.upload_timeout == 3600.0


def test_submitted_payload_end_to_end():
    """The JSON that reaches /v2/transcript, through a mocked transport."""
    seen = {}

    def handler(request):
        if request.url.path == '/v2/upload':
            return httpx.Response(200, json={'upload_url': 'https://cdn/x'})
        if request.url.path == '/v2/transcript':
            import json
            seen['payload'] = json.loads(request.content)
            return httpx.Response(200, json={'id': 't1'})
        return httpx.Response(200, json={'status': 'completed', 'text': 'hi'})

    c = _conn(model='assemblyai-stt-3-7')
    transport = httpx.MockTransport(handler)
    with patch.object(c, '_client', lambda: httpx.Client(base_url=c.base_url, transport=transport)):
        c.transcribe(_req(hotwords='Speakr, Voxtral'))
    p = seen['payload']
    assert p['speech_models'] == ['assemblyai-stt-3-7']
    assert p['keyterms_prompt'] == ['Speakr', 'Voxtral']
    assert p['disfluencies'] is False
    assert 'word_boost' not in p and 'boost_param' not in p


# --- upload timeouts (#795) ------------------------------------------------------

def _assert_timeout(t, *, write, connect=60.0, read=60.0, pool=60.0):
    assert isinstance(t, httpx.Timeout)
    assert (t.connect, t.read, t.write, t.pool) == (connect, read, write, pool)


def test_assemblyai_client_timeout_default():
    with _conn()._client() as client:
        _assert_timeout(client.timeout, write=1800.0)


def test_assemblyai_client_timeout_configured():
    with _conn(upload_timeout='3600')._client() as client:
        _assert_timeout(client.timeout, write=3600.0)


@pytest.mark.parametrize('value', [None, '', 'abc', '0', '-5', 'inf', 'nan'])
def test_assemblyai_upload_timeout_falls_back_to_default(value):
    assert _conn(upload_timeout=value).upload_timeout == UPLOAD_WRITE_TIMEOUT_SECONDS
