"""Requests and parsed answers of the OpenAI Transcribe connector
(src/services/transcription/connectors/openai_transcribe.py).

The connector runs against an in-process HTTP transport that records the
request and returns a prepared answer, as in
test_transcription_connectors_http.py. Read here: the form fields each model
family sends (language or languages, prompt with hotwords, the keywords list
of gpt-transcribe, chunking and known speakers of the diarize model), the
model a request may override, the parsing of a diarized answer, the error for
a refused request, and the model list.

No network is used and no rows are written.
"""

import io
import re

import httpx
import pytest

from src.services.transcription.base import TranscriptionCapability, TranscriptionRequest
from src.services.transcription.connectors.openai_transcribe import OpenAITranscribeConnector
from src.services.transcription.exceptions import ConfigurationError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"


class Provider:
    """A provider that records each request and answers with the prepared response."""

    def __init__(self, status=200, body=None):
        self.status, self.body = status, body if body is not None else {"text": "hello"}
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)

    def form(self):
        """The text fields of the last multipart request; a field sent more
        than once (name[] of a list) is a list under the bare name."""
        fields = {}
        for name, value in re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', self.requests[-1].content, re.S):
            name, value = name.decode(), value.decode()
            if name.endswith("[]"):
                fields.setdefault(name[:-2], []).append(value)
            else:
                fields[name] = value
        return fields


def connector(provider, **config):
    client = httpx.Client(transport=httpx.MockTransport(provider))
    return OpenAITranscribeConnector({"api_key": "sk-test", "base_url": "http://provider.test/v1",
                                      "http_client": client, **config})


def request(**fields):
    audio = io.BytesIO(AUDIO)
    audio.name = "talk.wav"
    return TranscriptionRequest(audio_file=audio, filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The request of each model family
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,fields,expected", [
    ({}, {}, {"model": "gpt-4o-transcribe"}),
    ({}, {"language": "de", "prompt": "A stand-up", "hotwords": "Speakr, Kubernetes"},
     {"model": "gpt-4o-transcribe", "language": "de", "prompt": "A stand-up. Speakr, Kubernetes"}),
    ({"model": "whisper-1"}, {"hotwords": "Speakr"}, {"model": "whisper-1", "prompt": "Speakr"}),
    ({"model": " GPT-Transcribe "}, {"language": "de", "prompt": "A stand-up",
                                     "hotwords": "Speakr, <b>bold</b>, Kubernetes,, Speakr , two\nlines"},
     {"model": "gpt-transcribe", "languages": ["de"], "prompt": "A stand-up", "keywords": ["Speakr", "Kubernetes"]}),
    ({"model": "gpt-transcribe"}, {"hotwords": "<only>"}, {"model": "gpt-transcribe"}),
    ({"model": "gpt-4o-transcribe-diarize"}, {"language": "en", "prompt": "ignored", "hotwords": "ignored"},
     {"model": "gpt-4o-transcribe-diarize", "language": "en", "chunking_strategy": "auto"}),
])
def test_the_request_has_the_fields_of_its_model_and_no_others(config, fields, expected):
    provider = Provider()
    result = connector(provider, **config).transcribe(request(**fields))

    assert provider.requests[-1].url == "http://provider.test/v1/audio/transcriptions"
    assert provider.requests[-1].headers["authorization"] == "Bearer sk-test"
    assert provider.form() == expected
    assert AUDIO in provider.requests[-1].content
    assert (result.text, result.model, result.segments) == ("hello", expected["model"], None)


@pytest.mark.parametrize("fields,expected", [
    ({}, {"model": "gpt-transcribe", "languages": ["zh", "en"]}),
    ({"language": "fr"}, {"model": "gpt-transcribe", "languages": ["fr"]}),
    ({"model": "gpt-4o-transcribe"}, {"model": "gpt-4o-transcribe"}),
    ({"model": "whisper-1", "language": "fr"}, {"model": "whisper-1", "language": "fr"}),
])
def test_language_hints_apply_only_to_gpt_transcribe_on_auto(fields, expected):
    provider = Provider()
    client = connector(provider, model="gpt-transcribe", language_hints=[" ZH ", "en", "zh"])
    client.transcribe(request(**fields))
    assert provider.form() == expected


def test_a_request_can_select_gpt_transcribe_without_leaking_its_hints_to_the_next_request():
    provider = Provider()
    client = connector(provider, model="gpt-4o-transcribe", language_hints=["de", "en"])
    client.transcribe(request(model="gpt-transcribe"))
    assert provider.form() == {"model": "gpt-transcribe", "languages": ["de", "en"]}
    client.transcribe(request())
    assert provider.form() == {"model": "gpt-4o-transcribe"}


@pytest.mark.parametrize("hints", ["en,fr", ["en", 3], ["en-US"], ["English"], [""], None])
def test_reject_invalid_language_hints_before_sending_audio(hints):
    provider = Provider()
    with pytest.raises(ConfigurationError, match="language_hints"):
        connector(provider, model="gpt-transcribe", language_hints=hints)
    assert not provider.requests


def test_the_diarize_model_asks_for_speakers_and_names_only_those_with_a_reference():
    provider = Provider(body={"text": "plain", "segments": []})
    connector(provider, model="gpt-4o-transcribe-diarize").transcribe(request(
        diarize=True, known_speaker_names=["Ana", "Ben", "Cy"],
        known_speaker_references={"Ana": "data:audio/wav;base64,QQ==", "Cy": "data:audio/wav;base64,Qw=="}))

    assert provider.form() == {
        "model": "gpt-4o-transcribe-diarize", "chunking_strategy": "auto", "response_format": "diarized_json",
        "known_speaker_names": ["Ana", "Cy"],
        "known_speaker_references": ["data:audio/wav;base64,QQ==", "data:audio/wav;base64,Qw=="]}


def test_names_without_any_reference_are_not_sent():
    provider = Provider(body={"text": "plain", "segments": []})
    connector(provider, model="gpt-4o-transcribe-diarize").transcribe(request(
        diarize=True, known_speaker_names=["Ana"], known_speaker_references={"Ben": "data:audio/wav;base64,Qg=="}))
    assert provider.form() == {"model": "gpt-4o-transcribe-diarize", "chunking_strategy": "auto",
                               "response_format": "diarized_json"}


@pytest.mark.parametrize("override,sent", [("gpt-4o-mini-transcribe", "gpt-4o-mini-transcribe"),
                                           ("some-other-model", "gpt-4o-transcribe")])
def test_a_model_named_in_the_request_is_used_only_when_the_connector_knows_it(override, sent):
    provider = Provider()
    result = connector(provider).transcribe(request(model=override))
    assert provider.form()["model"] == sent
    assert result.model == sent


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_a_diarized_answer_is_stored_as_labelled_text_and_timed_segments_without_blank_ones():
    provider = Provider(body={"text": "Good morning. Hello.", "segments": [
        {"speaker": "A", "text": "Good morning.", "start": 0.0, "end": 1.5},
        {"speaker": "B", "text": "   ", "start": 1.5, "end": 1.6},
        {"speaker": "B", "text": "Hello.", "start": 1.6, "end": 2.4},
        {"speaker": "A", "text": "Shall we start?", "start": 2.4, "end": 3.0},
    ]})
    result = connector(provider, model="gpt-4o-transcribe-diarize").transcribe(request(diarize=True))

    assert result.text == "[A]: Good morning.\n[B]: Hello.\n[A]: Shall we start?"
    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("A", "Good morning.", 0.0, 1.5), ("B", "Hello.", 1.6, 2.4), ("A", "Shall we start?", 2.4, 3.0)]
    assert result.speakers == ["A", "B"]
    assert (result.provider, result.model) == ("openai_transcribe", "gpt-4o-transcribe-diarize")


def test_a_diarized_segment_without_a_speaker_is_kept_as_unknown():
    provider = Provider(body={"text": "Good morning. Who is this?", "segments": [
        {"speaker": "A", "text": "Good morning.", "start": 0.0, "end": 1.5},
        {"text": "Who is this?", "start": 1.5, "end": 3.0},
    ]})
    result = connector(provider, model="gpt-4o-transcribe-diarize").transcribe(request(diarize=True))
    assert [(s.speaker, s.text) for s in result.segments] == [("A", "Good morning."), ("Unknown", "Who is this?")]


def test_the_diarize_model_without_a_diarization_request_answers_with_plain_text():
    provider = Provider(body={"text": "Good morning. Hello.", "segments": [{"speaker": "A", "text": "x"}]})
    result = connector(provider, model="gpt-4o-transcribe-diarize").transcribe(request(diarize=False))
    assert "response_format" not in provider.form()
    assert (result.text, result.segments, result.speakers) == ("Good morning. Hello.", None, None)


def test_a_refused_request_raises_with_the_reason_of_the_provider():
    provider = Provider(status=400, body={"error": {"message": "Audio file is too long", "type": "invalid_request_error"}})
    with pytest.raises(TranscriptionError, match="GPT-4o transcription failed: .*Audio file is too long"):
        connector(provider).transcribe(request())
    assert len(provider.requests) == 1


# --------------------------------------------------------------------------- #
# Settings, limits and the model list
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,message", [({"api_key": ""}, "api_key is required"),
                                            ({"model": "gpt-5-voice"}, "Unknown model: gpt-5-voice")])
def test_a_connector_without_a_key_or_with_an_unknown_model_is_refused(config, message):
    with pytest.raises(ConfigurationError, match=message):
        connector(Provider(), **config)


@pytest.mark.parametrize("model,limit,diarizes", [("gpt-4o-transcribe", 1500, False), ("whisper-1", 1500, False),
                                                  ("gpt-4o-transcribe-diarize", 1400, True)])
def test_the_length_limit_and_diarization_follow_the_model(model, limit, diarizes):
    c = connector(Provider(), model=model)
    assert (c.specifications.max_duration_seconds, c.specifications.recommended_chunk_seconds) == (limit, 1200)
    assert (TranscriptionCapability.DIARIZATION in c.CAPABILITIES) == diarizes
    assert (TranscriptionCapability.KNOWN_SPEAKERS in c.CAPABILITIES) == diarizes
    assert TranscriptionCapability.DIARIZATION not in OpenAITranscribeConnector.CAPABILITIES


def test_the_model_list_keeps_the_transcription_models_of_the_catalog():
    provider = Provider(body={"object": "list", "data": [
        {"id": "gpt-4o", "object": "model", "created": 1, "owned_by": "openai"},
        {"id": "GPT-4o-Transcribe", "object": "model", "created": 1, "owned_by": "system"},
        {"id": "whisper-1", "object": "model", "created": 1, "owned_by": "openai-internal"},
        {"id": "tts-1", "object": "model", "created": 1, "owned_by": "openai"},
    ]})
    models = connector(provider).list_models()
    assert provider.requests[-1].url == "http://provider.test/v1/models"
    assert models == [{"id": "GPT-4o-Transcribe", "label": "GPT-4o-Transcribe", "owned_by": "system"},
                      {"id": "whisper-1", "label": "whisper-1", "owned_by": "openai-internal"}]


def test_the_model_list_is_empty_when_the_catalog_is_refused():
    provider = Provider(status=401, body={"error": {"message": "bad key"}})
    assert connector(provider).list_models() == []
