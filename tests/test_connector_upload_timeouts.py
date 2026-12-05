"""Write timeouts of connectors that send a whole audio file in one body (#795).

httpcore writes a request body over TLS in one send() call, so the httpx write
timeout limits the total upload time. Each connector here gets the shared
upload_timeout(): a write timeout of 1800 s, its other limits unchanged.
No test touches the network.
"""

import io

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest, upload_timeout


def _assert_timeout(t, *, write, connect=60.0, read=60.0, pool=60.0):
    assert isinstance(t, httpx.Timeout)
    assert (t.connect, t.read, t.write, t.pool) == (connect, read, write, pool)


def test_upload_timeout_helper():
    _assert_timeout(upload_timeout(), write=1800.0)
    _assert_timeout(upload_timeout(42.0, read=5.0), write=42.0, read=5.0)


def test_mistral_upload_timeout():
    from src.services.transcription.connectors.mistral import MistralTranscriptionConnector
    c = MistralTranscriptionConnector({'api_key': 'k'})
    _assert_timeout(c.client.timeout, write=1800.0, read=1800.0)


def test_vibevoice_upload_timeout():
    from src.services.transcription.connectors.vibevoice import VibeVoiceTranscriptionConnector
    c = VibeVoiceTranscriptionConnector({'base_url': 'http://vllm.invalid:8000'})
    _assert_timeout(c.client.timeout, write=1800.0, read=3600.0)


def test_mossland_upload_timeout():
    from src.services.transcription.connectors.mossland import MosslandTranscriptionConnector
    c = MosslandTranscriptionConnector({'api_key': 'k'})
    with c._client() as client:
        _assert_timeout(client.timeout, write=1800.0, connect=120.0, read=180.0, pool=120.0)


def test_tencent_upload_timeout(monkeypatch):
    from src.services.transcription.connectors import tencent_asr as mod
    seen = {}

    class _Stop(Exception):
        pass

    def fake_client(**kwargs):
        seen.update(kwargs)
        raise _Stop()

    monkeypatch.setattr(mod.httpx, 'Client', fake_client)
    c = mod.TencentASRConnector({'secret_id': 'i', 'secret_key': 's', 'poll_interval': .001, 'timeout': .5})
    with pytest.raises(Exception):
        c.transcribe(TranscriptionRequest(audio_file=io.BytesIO(b'audio'), filename='a.wav'))
    _assert_timeout(seen['timeout'], write=1800.0, connect=15.0)
