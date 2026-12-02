"""Whether a failed synchronous ASR request is worth another upload (#756).

A read timeout means the request reached the service and its answer did not
come back: the service may still be working on the audio, so sending the
whole file again would duplicate that work. A connect timeout means the
request never arrived, so a retry costs nothing. The job queue reads the
``permanent`` flag of the error to decide.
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


def test_connect_timeout_stays_retryable():
    error = _transcribe(httpx.ConnectTimeout("timed out"))
    assert getattr(error, 'permanent', False) is False
