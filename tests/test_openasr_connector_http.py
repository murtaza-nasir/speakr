"""Requests and parsed answers of the OpenASR connector
(src/services/transcription/connectors/openasr.py) that
test_openasr_connector.py does not read.

The connector runs against an in-process HTTP transport that records the
request and returns a prepared answer. Read here: the multipart request as the
server would receive it (URL for each form of the base URL, key, the fields
and the file part, the model used when none is set), segments without a
speaker or without times, an answer without segments, speaker names that are
not numbered, and the error for an unreadable answer and a server that cannot
be reached.

No network is used and no rows are written.
"""

import io
import re

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import openasr as openasr_module
from src.services.transcription.connectors.openasr import OpenASRTranscriptionConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"


class Server:
    """An OpenASR server that records each request and answers as prepared: a
    body (a str is sent as text) with ``status``, or an exception that is raised."""

    def __init__(self, status=200, body=None, health=None):
        self.status, self.body = status, body if body is not None else {"text": "hello"}
        self.health = health
        self.requests = []

    def __call__(self, request):
        if request.url.path == "/health":
            if isinstance(self.health, Exception):
                raise self.health
            return httpx.Response(404) if self.health is None else httpx.Response(200, json=self.health)
        request.read()
        self.requests.append(request)
        if isinstance(self.body, Exception):
            raise self.body
        if isinstance(self.body, str):
            return httpx.Response(self.status, text=self.body)
        return httpx.Response(self.status, json=self.body)

    def form(self):
        return {name.decode(): value.decode() for name, value in
                re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', self.requests[-1].content, re.S)}


@pytest.fixture
def connect(monkeypatch):
    """connect(server, **config): a connector whose HTTP client talks to ``server``."""
    real_client = httpx.Client

    def make(server, **config):
        monkeypatch.setattr(openasr_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(server), **kwargs))
        return OpenASRTranscriptionConnector({"base_url": "http://openasr.test:8080", **config})

    return make


def request(**fields):
    return TranscriptionRequest(audio_file=io.BytesIO(AUDIO), filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,fields,expected", [
    ({}, {}, {"model": "qwen3-asr-0.6b"}),
    ({"base_url": "http://openasr.test:8080/v1/", "model": "parakeet-1.1b", "api_key": "asr-secret"},
     {"language": "de", "diarize": True, "min_speakers": 2, "max_speakers": 4, "prompt": "A stand-up",
      "hotwords": "Speakr, Kubernetes"},
     {"model": "parakeet-1.1b", "language": "de", "diarize": "true", "speakers": "4",
      "prompt": "A stand-up. Speakr, Kubernetes"}),
    ({"return_speaker_embeddings": True, "diarize": True}, {"diarize": None, "hotwords": "Speakr"},
     {"model": "qwen3-asr-0.6b", "diarize": "true", "return_speaker_embeddings": "true", "prompt": "Speakr"}),
])
def test_the_request_has_the_fields_that_were_set_the_file_and_the_key_when_there_is_one(connect, config, fields,
                                                                                         expected):
    server = Server()
    result = connect(server, **config).transcribe(request(**fields))

    (sent,) = server.requests
    assert (sent.method, str(sent.url)) == ("POST", "http://openasr.test:8080/v1/audio/transcriptions")
    assert sent.headers.get("authorization") == ("Bearer asr-secret" if "api_key" in config else None)
    assert server.form() == {**expected, "response_format": "verbose_json"}
    assert b'name="file"; filename="talk.wav"\r\nContent-Type: audio/wav\r\n\r\n' + AUDIO in sent.content
    assert (result.text, result.model, result.provider) == ("hello", expected["model"], "openasr")


@pytest.mark.parametrize("health,sent", [
    ({"server_version": "0.2.10"}, True),
    ({"server_version": "0.3.0-rc1"}, True),
    ({"server_version": "1.0.0"}, True),
    ({"server_version": "0.2.9"}, False),
    ({"server_version": "dev"}, False),
    ({"status": "ok"}, False),
    (["ok"], False),
    (None, False),
    (httpx.ConnectError("refused"), False),
])
def test_a_server_that_knows_the_policy_keeps_the_transcript_without_some_embeddings(connect, health, sent):
    """#920: an older server refuses the field, so the version decides."""
    server = Server(health=health, body={
        "text": "Hi.", "segments": [{"text": "Hi.", "speaker": "SPEAKER_00"}],
        "speaker_embeddings": {"SPEAKER_00": [0.1]},
        "speaker_embeddings_omitted": {"SPEAKER_01": "insufficient_clean_speech"}})
    result = connect(server, return_speaker_embeddings=True).transcribe(request(diarize=True))

    assert server.form().get("speaker_embedding_policy") == ("best_effort" if sent else None)
    assert (result.text, result.speaker_embeddings) == ("Hi.", {"SPEAKER_00": [0.1]})


@pytest.mark.parametrize("config,fields", [({}, {"diarize": True}),
                                           ({"return_speaker_embeddings": True}, {"diarize": False})])
def test_the_version_is_not_asked_when_no_embeddings_are_requested(connect, config, fields):
    server = Server(health=AssertionError("not asked"))
    connect(server, **config).transcribe(request(**fields))
    assert "speaker_embedding_policy" not in server.form()


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_a_segment_without_a_speaker_or_times_is_kept_and_named_speakers_are_listed_after_numbered_order(connect):
    server = Server(body={"text": "Hi. Hello. Yes. Well.", "language": "en", "segments": [
        {"text": " Hi. ", "start": 0.0, "end": 0.5, "speaker": "SPEAKER_10"},
        {"text": "Hello.", "start": 0.5, "end": 1.0, "speaker": "Moderator"},
        {"text": "Yes.", "start": 1.0, "speaker": "SPEAKER_2"},
        {"text": "Well.", "speaker": None},
        {"text": "Okay."},
    ], "speaker_embeddings": {"SPEAKER_2": [0.1], "SPEAKER_10": [0.2]}})
    result = connect(server).transcribe(request(diarize=True))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_10", "Hi.", 0.0, 0.5), ("Moderator", "Hello.", 0.5, 1.0), ("SPEAKER_2", "Yes.", 1.0, None),
        (None, "Well.", None, None), (None, "Okay.", None, None)]
    assert result.speakers == ["Moderator", "SPEAKER_2", "SPEAKER_10"]
    assert (result.text, result.language) == ("Hi. Hello. Yes. Well.", "en")
    assert result.speaker_embeddings == {"SPEAKER_2": [0.1], "SPEAKER_10": [0.2]}


@pytest.mark.parametrize("body", [{"text": "Only text"}, {"text": "Only text", "segments": []}])
def test_an_answer_without_segments_is_stored_as_its_text(connect, body):
    result = connect(Server(body=body)).transcribe(request(diarize=True))
    assert (result.text, result.segments, result.speakers, result.speaker_embeddings) == ("Only text", None, None, None)


def test_an_answer_with_null_segments_is_stored_as_its_text(connect):
    result = connect(Server(body={"text": "Only text", "segments": None})).transcribe(request())
    assert (result.text, result.segments) == ("Only text", None)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("status,body,message", [
    (200, "not json at all", "^OpenASR transcription failed: "),
    (200, httpx.ConnectError("connection refused"), "^OpenASR transcription failed: connection refused$"),
    (400, {"error": {"message": "model 'x' is not loaded"}},
     r"^OpenASR request failed \(status 400\): .*model 'x' is not loaded"),
    (503, "", r"^OpenASR request failed \(status 503\): $"),
])
def test_an_unreadable_answer_an_unreachable_server_and_a_refusal_raise_a_transcription_error(connect, status, body,
                                                                                             message):
    server = Server(status=status, body=body)
    with pytest.raises(TranscriptionError, match=message):
        connect(server).transcribe(request())
    assert len(server.requests) == 1


@pytest.mark.parametrize("status", [400, 503])
def test_a_refused_request_has_the_status_code_of_the_answer(connect, status):
    with pytest.raises(ProviderError) as error:
        connect(Server(status=status, body={"error": {"message": "refused"}})).transcribe(request())
    assert (error.value.status_code, error.value.provider) == (status, "openasr")
