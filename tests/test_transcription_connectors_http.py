"""Requests and parsed answers of the OpenAI Whisper and Azure OpenAI connectors
(src/services/transcription/connectors/openai_whisper.py, azure_openai_transcribe.py).

The connectors run against an in-process HTTP transport that records the
request and returns a prepared answer, so the request a provider would
receive and the result the application stores are both read here:
the form fields of a transcription request (model, language, prompt with
hotwords, temperature, response format, chunking, known speakers), the URL
and key of an Azure deployment, the parsing of plain, timed and diarized
answers, the error raised for a refused request, an unreachable provider and
an unreadable answer, the model list of the Whisper connector, the per-model
limits and capabilities of the Azure connector, its required settings, and
the connection test of an Azure endpoint.

No network is used and no rows are written.
"""

import io
import json
import re

import httpx
import pytest

from src.services.transcription.base import TranscriptionCapability, TranscriptionRequest
from src.services.transcription.connectors import azure_openai_transcribe as azure_module
from src.services.transcription.connectors.azure_openai_transcribe import AzureOpenAITranscribeConnector
from src.services.transcription.connectors.openai_whisper import OpenAIWhisperConnector
from src.services.transcription.exceptions import ConfigurationError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"


class Provider:
    """A provider that records each request and answers with the prepared response."""

    def __init__(self, status=200, body=None, text=None, error=None):
        self.status, self.body, self.text, self.error = status, body, text, error
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        if self.error:
            raise self.error
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body)

    @property
    def last(self):
        return self.requests[-1]

    def form(self):
        """The text fields of the last multipart request, and the uploaded file."""
        body = self.last.content
        fields = {name.decode(): value.decode() for name, value in
                  re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', body, re.S)}
        upload = re.search(rb'name="file"; filename="([^"]+)"\r\nContent-Type: ([^\r]+)\r\n\r\n(.*?)\r\n--', body, re.S)
        return fields, (upload.group(1).decode(), upload.group(2).decode(), upload.group(3)) if upload else None


def request(**fields):
    audio = io.BytesIO(AUDIO)
    audio.name = "talk.wav"  # as the opened file of a recording has
    return TranscriptionRequest(audio_file=audio, filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# OpenAI Whisper
# --------------------------------------------------------------------------- #

def whisper(provider, **config):
    client = httpx.Client(transport=httpx.MockTransport(provider))
    return OpenAIWhisperConnector({"api_key": "sk-test", "base_url": "http://provider.test/v1",
                                   "http_client": client, **config})


@pytest.mark.parametrize("fields,config,expected", [
    ({}, {}, {"model": "whisper-1"}),
    ({"language": "de", "temperature": 0.2}, {"model": "whisper-large"},
     {"model": "whisper-large", "language": "de", "temperature": "0.2"}),
    ({"prompt": "A budget meeting", "hotwords": "Speakr, Ambrose"}, {},
     {"model": "whisper-1", "prompt": "A budget meeting. Speakr, Ambrose"}),
    ({"hotwords": "Speakr"}, {}, {"model": "whisper-1", "prompt": "Speakr"}),
    ({"temperature": 0.0}, {}, {"model": "whisper-1", "temperature": "0.0"}),
    ({"model": " whisper-other "}, {"model": "whisper-large"}, {"model": "whisper-other"}),
])
def test_the_whisper_request_has_the_model_and_only_the_options_that_were_set(fields, config, expected):
    provider = Provider(body={"text": "hello there"})

    result = whisper(provider, **config).transcribe(request(**fields))

    sent, upload = provider.form()
    assert sent == expected
    assert upload[0] == "talk.wav" and upload[2] == AUDIO
    assert provider.last.url == "http://provider.test/v1/audio/transcriptions"
    assert provider.last.headers["authorization"] == "Bearer sk-test"
    assert (result.text, result.provider, result.model) == ("hello there", "openai_whisper", expected["model"])


@pytest.mark.parametrize("provider,fragment", [
    (Provider(status=401, body={"error": {"message": "Incorrect API key provided"}}), "Incorrect API key provided"),
    (Provider(status=400, body={"error": {"message": "Unsupported audio format"}}), "Unsupported audio format"),
])
def test_a_refused_whisper_request_raises_a_transcription_error_with_the_providers_reason(provider, fragment):
    with pytest.raises(TranscriptionError) as raised:
        whisper(provider).transcribe(request())
    assert str(raised.value).startswith("Whisper transcription failed: ")
    assert fragment in str(raised.value)


def test_the_whisper_model_list_keeps_the_whisper_models_of_the_catalog():
    provider = Provider(body={"object": "list", "data": [
        {"id": "gpt-4o", "object": "model", "created": 1, "owned_by": "openai"},
        {"id": "whisper-1", "object": "model", "created": 1, "owned_by": "openai-internal"},
        {"id": "Systran/faster-Whisper-large-v3", "object": "model", "created": 1, "owned_by": "local"},
    ]})

    models = whisper(provider).list_models()

    assert provider.last.url == "http://provider.test/v1/models"
    assert models == [
        {"id": "whisper-1", "label": "whisper-1", "owned_by": "openai-internal"},
        {"id": "Systran/faster-Whisper-large-v3", "label": "Systran/faster-Whisper-large-v3", "owned_by": "local"},
    ]


def test_the_whisper_model_list_is_empty_when_the_catalog_cannot_be_read():
    assert whisper(Provider(status=401, body={"error": {"message": "no"}})).list_models() == []


# --------------------------------------------------------------------------- #
# Azure OpenAI
# --------------------------------------------------------------------------- #

def azure(provider, **config):
    settings = {"api_key": "azure-key", "endpoint": "https://unit.openai.azure.test/",
                "deployment_name": "my-deployment", **config}
    connector = AzureOpenAITranscribeConnector(settings)
    headers = dict(connector.http_client.headers)
    connector.http_client.close()
    connector.http_client = httpx.Client(transport=httpx.MockTransport(provider), headers=headers)
    return connector


PLAIN = {"text": "hello there", "language": "en",
         "segments": [{"text": "hello", "start": 0.0, "end": 1.2}, {"text": "there", "start": 1.2, "end": 2.0}]}


@pytest.mark.parametrize("config,url", [
    ({}, "https://unit.openai.azure.test/openai/deployments/my-deployment/audio/transcriptions"
         "?api-version=2025-04-01-preview"),
    ({"api_version": "2024-06-01", "deployment_name": "other"},
     "https://unit.openai.azure.test/openai/deployments/other/audio/transcriptions?api-version=2024-06-01"),
])
def test_the_azure_request_goes_to_the_deployment_with_the_api_version_and_the_key(config, url):
    provider = Provider(body=PLAIN)
    azure(provider, **config).transcribe(request())
    assert str(provider.last.url) == url
    assert provider.last.headers["api-key"] == "azure-key"
    assert provider.form()[1] == ("talk.wav", "audio/wav", AUDIO)


@pytest.mark.parametrize("fields,expected", [
    ({}, {"response_format": "verbose_json"}),
    ({"language": "de", "prompt": "A budget meeting", "hotwords": "Speakr, Ambrose"},
     {"response_format": "verbose_json", "language": "de", "prompt": "A budget meeting. Speakr, Ambrose"}),
    ({"hotwords": "Speakr"}, {"response_format": "verbose_json", "prompt": "Speakr"}),
    # Diarization is asked of a model that has none: the request stays a plain one
    ({"diarize": True}, {"response_format": "verbose_json"}),
])
def test_an_azure_request_to_a_plain_model_asks_for_timed_text(fields, expected):
    provider = Provider(body=PLAIN)

    result = azure(provider, model="gpt-4o-transcribe").transcribe(request(**fields))

    assert provider.form()[0] == expected
    assert (result.text, result.language, result.provider, result.model) == (
        "hello there", "en", "azure_openai_transcribe", "gpt-4o-transcribe")
    assert [(s.text, s.start_time, s.end_time, s.speaker) for s in result.segments] == [
        ("hello", 0.0, 1.2, None), ("there", 1.2, 2.0, None)]
    assert result.speakers is None


def test_an_azure_answer_without_segments_is_stored_as_text_alone():
    result = azure(Provider(body={"text": "hello there"}), model="whisper-1").transcribe(request())
    assert (result.text, result.segments, result.language) == ("hello there", None, None)


DIARIZED = {"language": "en", "segments": [
    {"speaker": "B", "text": "Good morning.", "start": 0.0, "end": 1.5},
    {"speaker": "A", "text": "   ", "start": 1.5, "end": 1.6},
    {"speaker": "A", "text": "Morning, all.", "start": 1.6, "end": 3.0},
    {"text": "No label here.", "start": 3.0, "end": 4.0},
]}


def test_an_azure_request_to_the_diarize_model_asks_for_speakers_and_stores_the_labelled_segments():
    provider = Provider(body=DIARIZED)
    reference_names = ["Ana", "Ben", "Cleo"]
    references = {"Ana": "data:audio/wav;base64,QUJD", "Cleo": "data:audio/wav;base64,REVG"}

    result = azure(provider, model="gpt-4o-transcribe-diarize").transcribe(request(
        diarize=True, language="en", prompt="ignored for this model", hotwords="ignored",
        known_speaker_names=reference_names, known_speaker_references=references))

    assert provider.form()[0] == {
        "language": "en", "chunking_strategy": "auto", "response_format": "diarized_json",
        "known_speaker_names[0]": "Ana", "known_speaker_references[0]": "data:audio/wav;base64,QUJD",
        "known_speaker_names[2]": "Cleo", "known_speaker_references[2]": "data:audio/wav;base64,REVG",
    }
    assert result.text == "[B]: Good morning.\n[A]: Morning, all.\n[Unknown]: No label here."
    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("B", "Good morning.", 0.0, 1.5), ("A", "Morning, all.", 1.6, 3.0), ("Unknown", "No label here.", 3.0, 4.0)]
    assert result.speakers == ["A", "B", "Unknown"]
    assert (result.language, result.model) == ("en", "gpt-4o-transcribe-diarize")


def test_the_diarize_model_without_a_diarization_request_gets_no_response_format_and_a_plain_result():
    provider = Provider(body={"text": "hello there"})
    result = azure(provider, model="gpt-4o-transcribe-diarize").transcribe(request(prompt="unused"))
    assert provider.form()[0] == {"chunking_strategy": "auto"}
    assert (result.text, result.segments, result.speakers) == ("hello there", None, None)


def test_a_diarized_azure_answer_without_segments_is_stored_as_its_text():
    provider = Provider(body={"text": "hello there", "segments": []})
    result = azure(provider, model="gpt-4o-transcribe-diarize").transcribe(request(diarize=True))
    assert (result.text, result.segments, result.speakers) == ("hello there", None, None)


def test_a_model_named_in_the_request_decides_the_format_of_an_azure_request():
    provider = Provider(body=DIARIZED)
    result = azure(provider, model="whisper-1").transcribe(request(diarize=True, model="gpt-4o-transcribe-diarize"))
    assert provider.form()[0]["response_format"] == "diarized_json"
    assert result.model == "gpt-4o-transcribe-diarize"
    assert result.speakers == ["A", "B", "Unknown"]
    # The deployment in the URL stays the configured one
    assert "/deployments/my-deployment/" in str(provider.last.url)


@pytest.mark.parametrize("provider,message", [
    (Provider(status=401, body={"error": {"code": "401", "message": "Access denied due to invalid subscription key."}}),
     "Azure OpenAI transcription failed: 401 - Access denied due to invalid subscription key."),
    (Provider(status=404, body={"error": {"code": "DeploymentNotFound"}}),
     'Azure OpenAI transcription failed: 404 - {"error":{"code":"DeploymentNotFound"}}'),
    (Provider(status=502, text="Bad Gateway"), "Azure OpenAI transcription failed: 502 - Bad Gateway"),
    (Provider(error=httpx.ConnectError("Name or service not known")),
     "Azure OpenAI transcription failed: Name or service not known"),
])
def test_a_failed_azure_request_raises_a_transcription_error_with_the_status_and_reason(provider, message):
    with pytest.raises(TranscriptionError) as raised:
        azure(provider).transcribe(request())
    assert str(raised.value) == message


def test_an_azure_answer_that_is_not_json_raises_a_transcription_error():
    with pytest.raises(TranscriptionError) as raised:
        azure(Provider(text="<html>ok</html>")).transcribe(request())
    assert str(raised.value).startswith("Azure OpenAI transcription failed: ")


@pytest.mark.parametrize("model,max_seconds,diarizes", [
    ("whisper-1", 1500, False),
    ("gpt-4o-transcribe", 1500, False),
    ("gpt-4o-transcribe-diarize", 1400, True),
    ("a-deployment-of-an-unlisted-model", 1400, False),
])
def test_the_azure_limits_and_capabilities_follow_the_model(model, max_seconds, diarizes):
    connector = azure(Provider(), model=model)
    assert connector.SPECIFICATIONS.max_duration_seconds == max_seconds
    assert connector.supports_diarization is diarizes
    assert (TranscriptionCapability.KNOWN_SPEAKERS in connector.get_capabilities()) is diarizes
    # One connector's capabilities are not another's
    assert TranscriptionCapability.DIARIZATION not in AzureOpenAITranscribeConnector.CAPABILITIES


def test_the_azure_model_defaults_to_the_deployment_name():
    connector = azure(Provider(), deployment_name="gpt-4o-transcribe-diarize")
    assert connector.model == "gpt-4o-transcribe-diarize"
    assert connector.supports_diarization is True


@pytest.mark.parametrize("missing", ["api_key", "endpoint", "deployment_name"])
def test_the_azure_connector_requires_the_key_the_endpoint_and_the_deployment(missing):
    settings = {"api_key": "k", "endpoint": "https://unit.openai.azure.test", "deployment_name": "d"}
    settings[missing] = ""
    with pytest.raises(ConfigurationError) as raised:
        AzureOpenAITranscribeConnector(settings)
    assert missing in str(raised.value)


# --------------------------------------------------------------------------- #
# Connection test of an Azure endpoint
# --------------------------------------------------------------------------- #

def _answer(status):
    if isinstance(status, Exception):
        raise status
    body = {"data": [{"id": "my-deployment"}]} if status == 200 else {"error": {"message": "nope"}}
    return httpx.Response(status, json=body)


@pytest.mark.parametrize("deployments,head,expected", [
    (200, None, (True, 200, "Connected.", ["my-deployment"])),
    (401, None, (False, 401, "HTTP 401: the API key was rejected.", [])),
    (403, None, (False, 403, "HTTP 403: the API key was rejected.", [])),
    (404, 200, (True, 200, "Connected.", [])),
    (404, 404, (False, 404, "HTTP 404", [])),
    (500, 503, (False, 503, "HTTP 503", [])),
    (httpx.ConnectError("no route"), None, (False, None, "Could not reach the provider: no route", [])),
    (httpx.ReadTimeout("slow"), None, (False, None, "The provider request timed out.", [])),
    (404, httpx.ConnectError("no route"), (False, None, "Could not reach the provider: no route", [])),
])
def test_the_azure_connection_test_reports_the_key_the_endpoint_and_the_deployments(monkeypatch, deployments, head,
                                                                                   expected):
    calls = []

    def get(url, **kwargs):
        calls.append(("GET", url, kwargs.get("params"), kwargs["headers"]["api-key"]))
        return _answer(deployments)

    def head_(url, **kwargs):
        calls.append(("HEAD", url, None, kwargs["headers"]["api-key"]))
        return _answer(head)

    monkeypatch.setattr(azure_module.httpx, "get", get)
    monkeypatch.setattr(azure_module.httpx, "head", head_)

    result = azure(Provider(), api_version="2024-06-01").probe()

    assert (result.ok, result.status, result.message, [m["id"] for m in result.models or []]) == expected
    assert calls[0] == ("GET", "https://unit.openai.azure.test/openai/deployments",
                        {"api-version": "2024-06-01"}, "azure-key")
    assert calls[1:] == ([] if head is None else [("HEAD", "https://unit.openai.azure.test", None, "azure-key")])
