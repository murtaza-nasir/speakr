"""Whether a failed synchronous ASR request is sent again (#756, #771).

A read timeout means the whole file reached the service and its answer did
not come back: the service may still be working on the audio, so the job is
not retried with a second upload of the file. A connect or write timeout
means the service did not receive the whole file, so the job is retried.
The job queue reads the ``permanent`` flag of the error to decide.
"""

import io
import os
import sys
from unittest.mock import patch

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector


class _Client:
    """The service answers no jobs API and fails the upload with ``error``."""

    def __init__(self, error):
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, **kwargs):
        return httpx.Response(200, json={'status': 'healthy'}, request=httpx.Request('GET', url))

    def post(self, url, **kwargs):
        raise self.error


def _transcribe(error):
    request = TranscriptionRequest(audio_file=io.BytesIO(b'x'), filename='clip.mp3')
    connector = ASREndpointConnector({'base_url': 'http://asr.test:9000', 'timeout': 5})
    with patch('src.services.transcription.connectors.asr_endpoint.httpx.Client',
               return_value=_Client(error)):
        with pytest.raises(Exception) as exc:
            connector.transcribe(request)
    return exc.value


def test_read_timeout_after_the_upload_is_not_retried():
    error = _transcribe(httpx.ReadTimeout("timed out"))
    assert getattr(error, 'permanent', False) is True
    assert 'may still be processing' in str(error)


@pytest.mark.parametrize('error', [httpx.ConnectTimeout("timed out"), httpx.WriteTimeout("timed out"),
                                   httpx.ConnectError("refused")])
def test_a_request_the_service_did_not_fully_receive_is_retried(error):
    assert getattr(_transcribe(error), 'permanent', False) is False


class _StatusClient:
    """The service answers no jobs API and answers the upload with a status."""

    def __init__(self, status, headers=None):
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, **kwargs):
        return httpx.Response(200, json={'status': 'healthy'}, request=httpx.Request('GET', url))

    def post(self, url, **kwargs):
        return httpx.Response(self.status, text='gateway answer', headers=self.headers,
                              request=httpx.Request('POST', url))


def _transcribe_status(status, headers=None):
    request = TranscriptionRequest(audio_file=io.BytesIO(b'x'), filename='clip.mp3')
    connector = ASREndpointConnector({'base_url': 'http://asr.test:9000', 'timeout': 5})
    with patch('src.services.transcription.connectors.asr_endpoint.httpx.Client',
               return_value=_StatusClient(status, headers)):
        with pytest.raises(Exception) as exc:
            connector.transcribe(request)
    return exc.value


def test_a_gateway_timeout_after_the_upload_is_not_resent():
    """A gateway that gave up waiting may leave the service still working."""
    error = _transcribe_status(504)
    assert getattr(error, 'permanent', False) is True
    assert 'status 504' in str(error)


def test_a_bad_gateway_answer_is_retried():
    """A 502 means the service behind the gateway is down or restarting."""
    error = _transcribe_status(502, {'Retry-After': '20'})
    assert getattr(error, 'permanent', False) is False
    assert getattr(error, 'retry_after', None) == 20


def test_a_busy_answer_keeps_its_retry_after_for_the_job_queue():
    error = _transcribe_status(503, {'Retry-After': '120'})
    assert getattr(error, 'permanent', False) is False
    assert getattr(error, 'retry_after', None) == 120


def test_a_plain_500_stays_retryable_without_a_retry_delay():
    error = _transcribe_status(500)
    assert getattr(error, 'permanent', False) is False
    assert getattr(error, 'retry_after', None) is None
