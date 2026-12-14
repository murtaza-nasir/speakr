"""Requests and parsed answers of the Mistral Voxtral connector
(src/services/transcription/connectors/mistral.py).

The connector runs against an in-process HTTP transport that records the
request and returns a prepared answer. Read here: the multipart request as
the provider would receive it (URL, key, model, language, diarization, the
hotwords as context_bias items, the file part), the segments, speakers and
language built from the answer, the error for a refused request, an
unreadable answer, a dropped connection and a timeout, and the model list.

test_mistral_connector.py covers the settings, capabilities, chunking and the
segment fields with a replaced post function; test_asr_probes.py covers the
probe.

No network is used and no rows are written.
"""

import io
import re

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import mistral as mistral_module
from src.services.transcription.connectors.mistral import MistralTranscriptionConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"


class Provider:
    """A provider that records each request and answers as prepared: a body
    (a str is sent as text) with ``status``, or an exception that is raised."""

    def __init__(self, status=200, body=None):
        self.status, self.body = status, body if body is not None else {"text": "hello", "segments": []}
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        if isinstance(self.body, Exception):
            raise self.body
        if isinstance(self.body, str):
            return httpx.Response(self.status, text=self.body)
        return httpx.Response(self.status, json=self.body)

    def form(self):
        """The text fields of the last multipart request, each as the list of its values."""
        fields = {}
        for name, value in re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', self.requests[-1].content, re.S):
            fields.setdefault(name.decode(), []).append(value.decode())
        return fields


@pytest.fixture
def connect(monkeypatch):
    """connect(provider, **config): a connector whose HTTP client talks to ``provider``."""
    real_client = httpx.Client
    monkeypatch.delenv("MISTRAL_ENABLE_CHUNKING", raising=False)

    def make(provider, **config):
        monkeypatch.setattr(mistral_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(provider), **kwargs))
        return MistralTranscriptionConnector({"api_key": "mistral-secret", "base_url": "https://mistral.test/",
                                              **config})

    return make


def request(**fields):
    return TranscriptionRequest(audio_file=io.BytesIO(AUDIO), filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,fields,expected", [
    ({}, {}, {"model": ["voxtral-mini-latest"]}),
    ({"model": "voxtral-small-latest"}, {"language": "fr", "diarize": True, "prompt": "A stand-up",
                                         "hotwords": "Speakr, Voxtral  Mini,\nKubernetes ,"},
     {"model": ["voxtral-small-latest"], "language": ["fr"], "diarize": ["true"],
      "context_bias": ["Speakr", "Voxtral", "Mini", "Kubernetes"]}),
    ({}, {"model": " voxtral-mini-2507 ", "hotwords": " , "}, {"model": ["voxtral-mini-2507"]}),
])
def test_the_request_has_the_model_the_options_that_were_set_and_one_context_bias_item_per_word(connect, config,
                                                                                               fields, expected):
    provider = Provider()
    result = connect(provider, **config).transcribe(request(**fields))

    (sent,) = provider.requests
    assert (sent.method, str(sent.url)) == ("POST", "https://mistral.test/v1/audio/transcriptions")
    assert sent.headers["authorization"] == "Bearer mistral-secret"
    assert provider.form() == {**expected, "timestamp_granularities": ["segment"]}
    assert b'name="file"; filename="talk.wav"\r\nContent-Type: audio/wav\r\n\r\n' + AUDIO in sent.content
    assert result.model == expected["model"][0]


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_segments_keep_speaker_times_and_score_and_speakers_are_listed_in_order_of_appearance(connect):
    provider = Provider(body={"text": "Bonjour. Salut. Ça va ? Oui.", "language": "fr", "segments": [
        {"text": "Bonjour.", "speaker_id": "speaker_1", "start": 0.0, "end": 1.5, "score": 0.95},
        {"text": "Salut.", "speaker_id": "speaker_0", "start": 1.5, "end": 3.0},
        {"text": "Ça va ?", "speaker": "speaker_1", "start": 3.0},
        {"text": "Oui."},
    ]})
    result = connect(provider).transcribe(request(diarize=True, language="en"))

    assert [(s.speaker, s.text, s.start_time, s.end_time, s.confidence) for s in result.segments] == [
        ("speaker_1", "Bonjour.", 0.0, 1.5, 0.95), ("speaker_0", "Salut.", 1.5, 3.0, None),
        ("speaker_1", "Ça va ?", 3.0, None, None), (None, "Oui.", None, None, None)]
    assert result.speakers == ["speaker_1", "speaker_0"]
    assert (result.text, result.language, result.provider) == ("Bonjour. Salut. Ça va ? Oui.", "fr", "mistral")


@pytest.mark.parametrize("body,language", [({"text": "Hello world"}, "de"),
                                           ({"text": "Hello world", "segments": [], "language": None}, None)])
def test_an_answer_without_segments_is_stored_as_text_with_the_language_of_the_request(connect, body, language):
    result = connect(Provider(body=body)).transcribe(request(language="de"))
    assert (result.text, result.segments, result.speakers, result.language) == ("Hello world", [], None, language)


@pytest.mark.xfail(strict=True, reason="an answer with \"segments\": null fails instead of being stored as its text")
def test_an_answer_with_null_segments_is_stored_as_its_text(connect):
    result = connect(Provider(body={"text": "Hello world", "segments": None})).transcribe(request())
    assert (result.text, result.segments) == ("Hello world", [])


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("status,body,message", [
    (401, {"message": "Unauthorized", "request_id": "r1"}, "^Mistral API error: Unauthorized$"),
    (422, {"detail": "Audio is longer than 3 hours"}, "^Mistral API error: Audio is longer than 3 hours$"),
    (429, [{"reason": "rate limit"}], r"^Mistral API error: \[\{\"reason\": ?\"rate limit\"\}\]$"),
    (500, "upstream exploded", "^Mistral API error: upstream exploded$"),
    (502, "<html><body><h1>502 Bad Gateway</h1></body></html>", "^Mistral API error: HTML error page"),
])
def test_a_refused_request_raises_a_provider_error_with_the_status_and_the_reason(connect, status, body, message):
    provider = Provider(status=status, body=body)
    with pytest.raises(ProviderError, match=message) as error:
        connect(provider).transcribe(request())
    assert (error.value.provider, error.value.status_code) == ("mistral", status)
    assert len(provider.requests) == 1


@pytest.mark.parametrize("body,message", [
    ("not json at all", "^Mistral transcription failed: "),
    (httpx.ConnectError("connection refused"), "^Mistral transcription failed: connection refused$"),
    (httpx.ReadTimeout("no answer in 1800 s"), "^Mistral API request timed out: no answer in 1800 s$"),
])
def test_an_unreadable_answer_a_dropped_connection_and_a_timeout_raise_a_transcription_error(connect, body, message):
    provider = Provider(body=body)
    with pytest.raises(TranscriptionError, match=message) as error:
        connect(provider).transcribe(request())
    assert not isinstance(error.value, ProviderError)
    assert len(provider.requests) == 1


# --------------------------------------------------------------------------- #
# The model list
# --------------------------------------------------------------------------- #

def test_the_model_list_keeps_the_voxtral_models_of_the_catalog(connect):
    provider = Provider(body={"object": "list", "data": [
        {"id": "mistral-large-latest", "owned_by": "mistralai"},
        {"id": "Voxtral-Mini-Latest", "owned_by": "mistralai"},
        {"id": "voxtral-small-2507"},
        {"object": "model"},
    ]})
    models = connect(provider).list_models()
    assert (provider.requests[-1].method, str(provider.requests[-1].url)) == ("GET", "https://mistral.test/v1/models")
    assert provider.requests[-1].headers["authorization"] == "Bearer mistral-secret"
    assert models == [{"id": "Voxtral-Mini-Latest", "label": "Voxtral-Mini-Latest", "owned_by": "mistralai"},
                      {"id": "voxtral-small-2507", "label": "voxtral-small-2507", "owned_by": "mistralai"}]


@pytest.mark.parametrize("status,body", [(401, {"message": "Unauthorized"}), (200, "not json"),
                                         (200, httpx.ConnectError("refused"))])
def test_the_model_list_is_empty_when_the_catalog_cannot_be_read(connect, status, body):
    assert connect(Provider(status=status, body=body)).list_models() == []
