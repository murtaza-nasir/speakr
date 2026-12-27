"""The options of the OpenAI Whisper connector for OpenAI-compatible endpoints
such as OpenRouter (#717): speaker labels (`diarize`), hotwords as
`keyterms[]`, the model listing of openrouter.ai, the file size limit and the
request timeout.

Every option is off by default. The first tests read the request of a model
without options from the bytes a provider receives, so a change of the default
request fails here.

The connector runs against an in-process HTTP transport; no network is used.
"""

import io
import json
import os
import re

import httpx
import openai
import pytest

from src.audio_chunking import AudioChunkingService
from src.services.transcription.base import TranscriptionCapability, TranscriptionRequest
from src.services.transcription.connectors import openai_whisper
from src.services.transcription.connectors.openai_whisper import OpenAIWhisperConnector
from src.services.transcription.exceptions import TranscriptionError
from src.services.transcription.registry import ConnectorRegistry
from src.utils.audio_conversion import get_supported_codecs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUDIO = b"RIFF-not-really-audio"
OPENROUTER = "https://openrouter.ai/api/v1"
NEW_OPTIONS = ("diarize", "hotwords_as_keyterms", "max_file_size_mb", "timeout")


class Provider:
    """A provider that records each request and answers with the prepared response."""

    def __init__(self, body=None, status=200, text=None):
        self.status, self.body, self.text = status, body, text
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body)

    @property
    def last(self):
        return self.requests[-1]

    def parts(self):
        """The text parts of the last multipart request, in order, repeats included."""
        return [(name.decode(), value.decode()) for name, value in
                re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', self.last.content, re.S)]

    def body_without_boundary(self):
        """The body of the last request with its random boundary replaced."""
        boundary = re.search(r'boundary=(\S+)', self.last.headers["content-type"]).group(1)
        return self.last.content.replace(boundary.encode(), b"BOUNDARY")


def connector(provider, **config):
    client = httpx.Client(transport=httpx.MockTransport(provider))
    return OpenAIWhisperConnector({"api_key": "sk-test", "base_url": OPENROUTER,
                                   "http_client": client, **config})


def request(**fields):
    audio = io.BytesIO(AUDIO)
    audio.name = "talk.wav"
    return TranscriptionRequest(audio_file=audio, filename="talk.wav", mime_type="audio/wav", **fields)


PLAIN = {"text": "hello there"}

# (a) the speaker is on the segments
SEGMENT_SPEAKERS = {
    "text": "Good morning. Hello. How are you?",
    "language": "en",
    "duration": 6.0,
    "segments": [
        {"start": 0.0, "end": 1.5, "text": " Good morning.", "speaker": 0},
        {"start": 1.5, "end": 2.5, "text": " Hello.", "speaker": 1},
        {"start": 2.5, "end": 2.6, "text": "   "},
        {"start": 2.6, "end": 6.0, "text": " How are you?", "speaker": 0},
    ],
    "words": [{"word": "Good", "start": 0.0, "end": 0.4, "speaker": 1}],
}

# (b) the speaker is on the words only
WORD_SPEAKERS = {
    "text": "Good morning. Hello. How are you?",
    "language": "en",
    "duration": 6.0,
    "segments": [{"start": 0.0, "end": 6.0, "text": " Good morning. Hello. How are you?"}],
    "words": [
        {"word": "Good", "start": 0.1, "end": 0.4, "speaker": 0, "confidence": 0.9},
        {"word": "morning.", "start": 0.5, "end": 1.4, "speaker": 0},
        {"word": "Hello.", "start": 1.6, "end": 2.4, "speaker": 1},
        {"word": "How", "start": 2.7, "end": 3.0, "speaker": 0},
        {"word": "are", "start": 3.1, "end": 3.3},
        {"word": "you?", "start": 3.4, "end": 5.9, "speaker": 0},
    ],
}

# (c) no speaker anywhere
NO_SPEAKERS = {
    "text": "Good morning. Hello.",
    "language": "en",
    "duration": 2.5,
    "segments": [{"start": 0.0, "end": 2.5, "text": " Good morning. Hello."}],
    "words": [{"word": "Good", "start": 0.1, "end": 0.4}, {"word": "morning.", "start": 0.5, "end": 1.4}],
}


# --------------------------------------------------------------------------- #
# Defaults: a model without the options behaves as before
# --------------------------------------------------------------------------- #

def test_the_default_request_has_the_model_and_the_file_and_nothing_else():
    provider = Provider(PLAIN)

    result = connector(provider).transcribe(request())

    assert provider.parts() == [("model", "whisper-1")]
    # The whole body: one model part and the file (its type is the one the
    # HTTP client derives from the file name).
    assert re.fullmatch(
        rb'--BOUNDARY\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'
        rb'--BOUNDARY\r\nContent-Disposition: form-data; name="file"; filename="talk.wav"\r\n'
        rb'Content-Type: audio/(x-)?wav\r\n\r\n' + re.escape(AUDIO) + rb'\r\n--BOUNDARY--\r\n',
        provider.body_without_boundary())
    assert provider.last.url == f"{OPENROUTER}/audio/transcriptions"
    assert (result.text, result.segments, result.speakers) == ("hello there", None, None)


def test_the_default_request_puts_the_hotwords_in_the_prompt():
    provider = Provider(PLAIN)

    connector(provider).transcribe(request(prompt="A budget meeting", hotwords="Speakr, Ambrose",
                                           language="de", temperature=0.2))

    assert sorted(provider.parts()) == [
        ("language", "de"), ("model", "whisper-1"),
        ("prompt", "A budget meeting. Speakr, Ambrose"), ("temperature", "0.2")]


def test_a_default_request_that_asks_for_speakers_is_sent_as_before():
    """The app does not ask a connector without the capability, and a request
    that asks anyway changes nothing."""
    plain, asked = Provider(PLAIN), Provider(PLAIN)

    connector(plain).transcribe(request())
    result = connector(asked).transcribe(request(diarize=True))

    assert asked.body_without_boundary() == plain.body_without_boundary()
    assert result.segments is None


def test_the_defaults_of_the_class_are_those_of_the_whisper_api():
    whisper = connector(Provider(PLAIN), base_url="http://provider.test/v1")

    assert TranscriptionCapability.DIARIZATION not in OpenAIWhisperConnector.CAPABILITIES
    assert whisper.supports_diarization is False and whisper.default_diarize is False
    assert whisper.specifications is OpenAIWhisperConnector.SPECIFICATIONS
    assert whisper.specifications.max_file_size_bytes == 25 * 1024 * 1024
    assert whisper.MODEL_FILTERS == OpenAIWhisperConnector.MODEL_FILTERS == ("whisper",)


def test_without_a_timeout_setting_the_sdk_timeout_applies():
    assert connector(Provider(PLAIN)).client.timeout == openai.DEFAULT_TIMEOUT


@pytest.mark.parametrize("value,read", [(120, 120.0), ("90", 90.0)])
def test_the_timeout_setting_is_the_timeout_of_the_client(value, read):
    timeout = connector(Provider(PLAIN), timeout=value).client.timeout
    assert (timeout.read, timeout.write) == (read, read)


@pytest.mark.parametrize("value", [None, "", 0, -5, "junk", True])
def test_an_unusable_timeout_setting_leaves_the_sdk_timeout(value):
    assert connector(Provider(PLAIN), timeout=value).client.timeout == openai.DEFAULT_TIMEOUT


def test_the_environment_configuration_has_none_of_the_options(monkeypatch):
    """The options are settings of a saved model; no environment variable sets
    them, so ASR_DIARIZE=true of another connector does not reach this one."""
    monkeypatch.setenv("ASR_DIARIZE", "true")
    monkeypatch.setenv("ASR_TIMEOUT", "99")
    config = ConnectorRegistry()._build_config_from_env("openai_whisper")
    assert not set(config) & set(NEW_OPTIONS)
    monkeypatch.setenv("TRANSCRIPTION_API_KEY", "sk-env")
    assert OpenAIWhisperConnector(ConnectorRegistry()._build_config_from_env("openai_whisper")).diarize is False


# --------------------------------------------------------------------------- #
# diarize
# --------------------------------------------------------------------------- #

def test_a_diarized_request_asks_for_speakers_in_the_verbose_format():
    provider = Provider(SEGMENT_SPEAKERS)

    connector(provider, diarize=True, model="openai/whisper-large-v3").transcribe(
        request(diarize=True, language="en"))

    assert sorted(provider.parts()) == [
        ("diarize", "true"), ("language", "en"), ("model", "openai/whisper-large-v3"),
        ("response_format", "verbose_json")]


def test_speakers_on_segments_become_labeled_segments():
    result = connector(Provider(SEGMENT_SPEAKERS), diarize=True).transcribe(request(diarize=True))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_00", "Good morning.", 0.0, 1.5),
        ("SPEAKER_01", "Hello.", 1.5, 2.5),
        ("SPEAKER_00", "How are you?", 2.6, 6.0),
    ]
    assert result.speakers == ["SPEAKER_00", "SPEAKER_01"]
    assert (result.text, result.language, result.duration) == ("Good morning. Hello. How are you?", "en", 6.0)
    assert result.has_diarization()
    assert (result.provider, result.model) == ("openai_whisper", "whisper-1")


def test_speakers_on_words_only_become_one_segment_per_turn():
    result = connector(Provider(WORD_SPEAKERS), diarize=True).transcribe(request(diarize=True))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_00", "Good morning.", 0.1, 1.4),
        ("SPEAKER_01", "Hello.", 1.6, 2.4),
        # the word without a speaker stays in the turn it stands in
        ("SPEAKER_00", "How are you?", 2.7, 5.9),
    ]
    assert result.speakers == ["SPEAKER_00", "SPEAKER_01"]
    assert result.text == "Good morning. Hello. How are you?"


def test_words_with_their_own_spacing_and_a_speaker_label_are_read():
    body = {"text": "", "words": [
        {"word": " Bonjour", "start": 0.0, "end": 0.5, "speaker_label": "speaker_1"},
        {"word": " madame.", "start": 0.5, "end": 1.0, "speaker_label": "speaker_1"},
        {"word": " Oui.", "start": 1.2, "end": 1.5, "speaker_label": "speaker_2"},
    ]}

    result = connector(Provider(body), diarize=True).transcribe(request(diarize=True))

    assert [(s.speaker, s.text) for s in result.segments] == [
        ("SPEAKER_01", "Bonjour madame."), ("SPEAKER_02", "Oui.")]
    assert result.text == "Bonjour madame. Oui."


def test_an_answer_without_speakers_is_plain_text_as_before():
    result = connector(Provider(NO_SPEAKERS), diarize=True).transcribe(request(diarize=True))

    assert (result.text, result.segments, result.speakers) == ("Good morning. Hello.", None, None)
    assert not result.has_diarization()
    assert result.to_storage_format() == "Good morning. Hello."


def test_the_stored_transcript_of_a_diarized_answer_has_the_labels_of_the_app():
    result = connector(Provider(WORD_SPEAKERS), diarize=True).transcribe(request(diarize=True))

    assert json.loads(result.to_storage_format()) == [
        {"speaker": "SPEAKER_00", "sentence": "Good morning.", "start_time": 0.1, "end_time": 1.4},
        {"speaker": "SPEAKER_01", "sentence": "Hello.", "start_time": 1.6, "end_time": 2.4},
        {"speaker": "SPEAKER_00", "sentence": "How are you?", "start_time": 2.7, "end_time": 5.9},
    ]


def test_a_request_that_does_not_ask_for_speakers_is_the_default_request():
    plain, off = Provider(PLAIN), Provider(PLAIN)

    connector(plain).transcribe(request())
    result = connector(off, diarize=True).transcribe(request(diarize=False))

    assert off.body_without_boundary() == plain.body_without_boundary()
    assert (result.text, result.segments) == ("hello there", None)


@pytest.mark.parametrize("provider,fragment", [
    (Provider(text="<html>docs page</html>"), "did not return JSON"),
    (Provider(["not", "an", "object"]), "not an object"),
    (Provider({"error": {"message": "This model does not support diarization"}}, status=400),
     "does not support diarization"),
])
def test_an_unusable_answer_to_a_diarized_request_is_a_transcription_error(provider, fragment):
    with pytest.raises(TranscriptionError) as raised:
        connector(provider, diarize=True).transcribe(request(diarize=True))
    assert str(raised.value).startswith("Whisper transcription failed: ")
    assert fragment in str(raised.value)


# A model that cannot label speakers: OpenRouter's answer to `diarize`.
REFUSAL = {"error": {"message": "The selected model does not support diarize. Remove the field "
                                "or choose a model whose provider supports it.", "code": 400}}


class Refusing(Provider):
    """Answers a request with `diarize` with the refusal, any other with plain text."""

    def __init__(self, status=400, body=None):
        super().__init__()
        self.refusal = (status, body or REFUSAL)

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        if b'name="diarize"' in request.content:
            return httpx.Response(self.refusal[0], json=self.refusal[1])
        return httpx.Response(200, json=PLAIN)


@pytest.fixture(autouse=True)
def _no_remembered_refusals():
    openai_whisper._DIARIZE_REFUSED.clear()
    yield
    openai_whisper._DIARIZE_REFUSED.clear()


@pytest.mark.parametrize("status", [400, 422])
def test_a_model_that_refuses_diarize_is_transcribed_without_speaker_labels(status, caplog):
    provider = Refusing(status=status)
    whisper = connector(provider, diarize=True, model="openai/whisper-large-v3", hotwords_as_keyterms=True)
    with caplog.at_level("WARNING"):
        result = whisper.transcribe(request(diarize=True, hotwords="Speakr, Ambrose", language="en"))
    assert result.text == "hello there" and not result.segments and not result.speakers
    assert len(provider.requests) == 2
    # The repeat is the request of the model without the speaker option:
    # no diarize, no response_format, and the other fields as they were.
    names = [name for name, _ in provider.parts()]
    assert "diarize" not in names and "response_format" not in names
    assert names.count("keyterms[]") == 2 and ("language", "en") in provider.parts()
    assert b"RIFF-not-really-audio" in provider.last.content, "the audio was not sent again from its start"
    assert "does not accept diarize" in caplog.text and "openai/whisper-large-v3" in caplog.text


def test_the_refusal_is_remembered_for_that_model_only():
    provider = Refusing()
    whisper = connector(provider, diarize=True, model="openai/whisper-large-v3")
    whisper.transcribe(request(diarize=True))
    assert len(provider.requests) == 2
    # The next recording of the same model, also from a new instance, is one request.
    connector(provider, diarize=True, model="openai/whisper-large-v3").transcribe(request(diarize=True))
    assert len(provider.requests) == 3
    assert b'name="diarize"' not in provider.last.content
    # Another model, and the same model at another address, still ask for speakers.
    other = Provider(SEGMENT_SPEAKERS)
    assert connector(other, diarize=True, model="microsoft/mai-transcribe-2").transcribe(
        request(diarize=True)).speakers == ["SPEAKER_00", "SPEAKER_01"]
    elsewhere = Provider(SEGMENT_SPEAKERS)
    connector(elsewhere, diarize=True, model="openai/whisper-large-v3",
              base_url="https://example.test/v1").transcribe(request(diarize=True))
    assert b'name="diarize"' in elsewhere.last.content


@pytest.mark.parametrize("status,body", [
    (400, {"error": {"message": "Audio file is too short", "code": 400}}),   # a 400 that does not name the field
    (401, {"error": {"message": "No auth for diarize requests", "code": 401}}),
    (500, {"error": {"message": "diarize backend failed", "code": 500}}),
])
def test_any_other_error_of_a_diarized_request_is_not_repeated(status, body):
    provider = Refusing(status=status, body=body)
    whisper = connector(provider, diarize=True, model="some/model", max_retries=0)
    with pytest.raises(TranscriptionError):
        whisper.transcribe(request(diarize=True))
    assert all(b'name="diarize"' in sent.content for sent in provider.requests)
    assert not openai_whisper._DIARIZE_REFUSED


def test_the_capability_belongs_to_the_instance():
    first = connector(Provider(PLAIN), diarize=True)
    second = connector(Provider(PLAIN))

    assert first.supports_diarization is True and first.default_diarize is True
    assert TranscriptionCapability.DIARIZATION in first.get_capabilities()
    assert second.supports_diarization is False
    assert TranscriptionCapability.DIARIZATION not in second.get_capabilities()
    assert TranscriptionCapability.DIARIZATION not in OpenAIWhisperConnector.CAPABILITIES
    assert first.get_capabilities() - {TranscriptionCapability.DIARIZATION} == second.get_capabilities()


def test_a_saved_model_with_the_option_shows_the_capability():
    from src.services import asr_config

    config = {"api_key": "sk-test", "base_url": OPENROUTER, "model": "openai/whisper-large-v3"}
    assert asr_config.capabilities_for_connector("openai_whisper", config)["diarization"] is False
    assert asr_config.capabilities_for_connector("openai_whisper", {**config, "diarize": True})["diarization"] is True
    assert asr_config._validate_config_for_connector(
        "openai_whisper", {**config, "diarize": True, "hotwords_as_keyterms": True,
                           "max_file_size_mb": 20, "timeout": 900}) is None


# --------------------------------------------------------------------------- #
# hotwords_as_keyterms
# --------------------------------------------------------------------------- #

def test_keyterms_are_repeated_form_parts_and_stay_out_of_the_prompt():
    provider = Provider(PLAIN)

    connector(provider, hotwords_as_keyterms=True).transcribe(
        request(prompt="A budget meeting", hotwords="Speakr,  Ambrose, Speakr, "))

    parts = provider.parts()
    assert [value for name, value in parts if name == "keyterms[]"] == ["Speakr", "Ambrose"]
    assert sorted(part for part in parts if part[0] != "keyterms[]") == [
        ("model", "whisper-1"), ("prompt", "A budget meeting")]


def test_keyterms_without_hotwords_send_the_default_request():
    plain, keyterms = Provider(PLAIN), Provider(PLAIN)

    connector(plain).transcribe(request())
    connector(keyterms, hotwords_as_keyterms=True).transcribe(request(hotwords=" , "))

    assert keyterms.body_without_boundary() == plain.body_without_boundary()


def test_keyterms_and_speakers_go_out_together():
    provider = Provider(SEGMENT_SPEAKERS)

    connector(provider, diarize=True, hotwords_as_keyterms=True).transcribe(
        request(diarize=True, hotwords="Speakr"))

    assert sorted(provider.parts()) == [
        ("diarize", "true"), ("keyterms[]", "Speakr"), ("model", "whisper-1"),
        ("response_format", "verbose_json")]


# --------------------------------------------------------------------------- #
# Model listing
# --------------------------------------------------------------------------- #

CATALOG = {"object": "list", "data": [
    {"id": "openai/gpt-4o-transcribe", "object": "model", "created": 1, "owned_by": "openai"},
    {"id": "openai/whisper-large-v3", "object": "model", "created": 1, "owned_by": "openai"},
]}

HOSTS = [
    ("https://openrouter.ai/api/v1", True),
    ("https://api.trustedrouter.com/v1", True),
    ("https://OpenRouter.ai/api/v1/", True),
    ("https://eu.openrouter.ai/api/v1", True),
    ("https://notopenrouter.ai/api/v1", False),
    ("https://openrouter.ai.example.test/api/v1", False),
    ("https://nottrustedrouter.com/v1", False),
    ("https://api.groq.com/openai/v1", False),
    ("http://localhost:8000/openrouter.ai/v1", False),
]


@pytest.mark.parametrize("base_url,is_gateway", HOSTS)
def test_only_the_gateways_are_asked_for_their_transcription_models(base_url, is_gateway):
    provider = Provider(CATALOG)

    whisper = connector(provider, base_url=base_url)
    models = whisper.list_models()

    query = dict(provider.last.url.params)
    assert provider.last.url.path.endswith("/models")
    if is_gateway:
        assert query == {"output_modalities": "transcription"}
        assert [m["id"] for m in models] == ["openai/gpt-4o-transcribe", "openai/whisper-large-v3"]
        assert whisper.MODEL_FILTERS == ()
    else:
        assert query == {}
        assert [m["id"] for m in models] == ["openai/whisper-large-v3"]
        assert whisper.MODEL_FILTERS == ("whisper",)


@pytest.mark.parametrize("base_url,is_gateway", HOSTS + [(None, False)])
def test_the_connection_test_uses_the_same_query(monkeypatch, base_url, is_gateway):
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json=CATALOG, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    result = OpenAIWhisperConnector({"api_key": "sk-test", "base_url": base_url}).probe()

    url, kwargs = calls[0]
    assert result.ok and len(result.models) == 2
    assert url == (base_url or "https://api.openai.com/v1").rstrip("/") + "/models"
    if is_gateway:
        assert kwargs["params"] == {"output_modalities": "transcription"}
    else:
        assert "params" not in kwargs


# --------------------------------------------------------------------------- #
# max_file_size_mb
# --------------------------------------------------------------------------- #

def test_the_file_size_setting_reaches_the_specifications():
    large = connector(Provider(PLAIN), max_file_size_mb=80)
    default = connector(Provider(PLAIN))

    assert large.specifications.max_file_size_bytes == 80 * 1024 * 1024
    assert default.specifications.max_file_size_bytes == 25 * 1024 * 1024
    assert OpenAIWhisperConnector.SPECIFICATIONS.max_file_size_bytes == 25 * 1024 * 1024
    # everything else of the specifications is kept
    assert large.specifications.unsupported_codecs == frozenset({"opus"})
    assert large.specifications.handles_chunking_internally is False
    assert large.specifications.recommended_chunk_seconds == 600


@pytest.mark.parametrize("value", [None, "", 0, -1, "junk", True])
def test_an_unusable_file_size_setting_keeps_25_mb(value):
    assert connector(Provider(PLAIN), max_file_size_mb=value).specifications.max_file_size_bytes == 25 * 1024 * 1024


# --------------------------------------------------------------------------- #
# The limits of TrustedRouter
# --------------------------------------------------------------------------- #

TRUSTEDROUTER = "https://api.trustedrouter.com/v1"


def test_the_limits_of_trustedrouter_reach_the_specifications():
    specs = connector(Provider(PLAIN), base_url=TRUSTEDROUTER).specifications

    assert (specs.max_file_size_bytes, specs.max_duration_seconds) == (7 * 1024 * 1024, 600)
    assert specs.handles_chunking_internally is False
    # what is left of the codecs Speakr sends unconverted
    assert get_supported_codecs(connector_specs=specs) == {"mp3", "pcm_s16le"}
    # the class, and with it every other endpoint, keeps the limits of the Whisper API
    assert OpenAIWhisperConnector.SPECIFICATIONS.max_file_size_bytes == 25 * 1024 * 1024
    assert OpenAIWhisperConnector.SPECIFICATIONS.max_duration_seconds is None


@pytest.mark.parametrize("setting,megabytes", [(25, 7), (80, 7), (4, 4), (None, 7)])
def test_the_file_size_setting_only_lowers_the_limit_of_trustedrouter(setting, megabytes):
    whisper = connector(Provider(PLAIN), base_url=TRUSTEDROUTER, max_file_size_mb=setting)
    assert whisper.specifications.max_file_size_bytes == megabytes * 1024 * 1024


@pytest.mark.parametrize("minutes,kilobits", [(9, 64), (61, 64), (61, 320)])
def test_no_chunk_for_trustedrouter_is_above_its_limits(monkeypatch, minutes, kilobits):
    for name in ("CHUNK_LIMIT", "CHUNK_SIZE_MB", "ENABLE_CHUNKING"):
        monkeypatch.delenv(name, raising=False)
    specs = connector(Provider(PLAIN), base_url=TRUSTEDROUTER).specifications
    seconds = minutes * 60

    chunks, chunk_seconds = AudioChunkingService().calculate_optimal_chunking(
        seconds * kilobits * 125, seconds, specs)

    sent = chunk_seconds + 3  # the overlap with the next chunk
    assert chunks * chunk_seconds == pytest.approx(seconds)
    assert sent * kilobits * 125 < 7 * 1024 * 1024
    assert sent * 48000 * 2 < 24_000_000, "too long for an MP3 with 48 kHz"


def test_a_model_at_trustedrouter_labels_speakers_with_the_same_options():
    provider = Provider(SEGMENT_SPEAKERS)

    result = connector(provider, base_url=TRUSTEDROUTER, diarize=True, hotwords_as_keyterms=True,
                       model="mistralai/voxtral-mini-transcribe-3").transcribe(
        request(diarize=True, hotwords="Speakr"))

    assert provider.last.url == f"{TRUSTEDROUTER}/audio/transcriptions"
    assert sorted(provider.parts()) == [
        ("diarize", "true"), ("keyterms[]", "Speakr"),
        ("model", "mistralai/voxtral-mini-transcribe-3"), ("response_format", "verbose_json")]
    assert result.speakers == ["SPEAKER_00", "SPEAKER_01"]


def test_trustedrouter_is_told_the_name_of_the_app():
    client = OpenAIWhisperConnector({"api_key": "sk-test", "base_url": TRUSTEDROUTER}).client
    assert client._client.headers["X-Title"] == "Speakr - AI Audio Transcription"


# --------------------------------------------------------------------------- #
# Schema, labels and the one-connector decision
# --------------------------------------------------------------------------- #

def test_the_schema_has_the_options_and_they_are_off_by_default():
    properties = OpenAIWhisperConnector.get_config_schema()["properties"]

    assert (properties["diarize"]["type"], properties["diarize"]["default"]) == ("boolean", False)
    assert (properties["hotwords_as_keyterms"]["type"],
            properties["hotwords_as_keyterms"]["default"]) == ("boolean", False)
    assert (properties["max_file_size_mb"]["type"], properties["max_file_size_mb"]["default"]) == ("integer", 25)
    # no default: an empty field keeps the timeout of the SDK
    assert properties["timeout"]["type"] == "integer" and "default" not in properties["timeout"]
    assert OpenAIWhisperConnector.get_config_schema()["required"] == ["api_key"]


@pytest.mark.parametrize("locale", ["en", "de", "es", "fr", "lv", "pt-BR", "ru", "zh"])
def test_every_option_has_a_label_in_every_language(locale):
    with open(os.path.join(ROOT, "static", "locales", f"{locale}.json"), encoding="utf-8") as handle:
        labels = json.load(handle)["adminDashboard"]["asrFields"]
    for name in OpenAIWhisperConnector.get_config_schema()["properties"]:
        assert labels.get(name, "").strip(), f"{locale}: no label for {name}"


def test_the_form_has_an_english_label_for_every_option():
    with open(os.path.join(ROOT, "static", "js", "modules", "admin", "asr-models.js"), encoding="utf-8") as handle:
        source = handle.read()
    block = source[source.index("export const FIELD_LABELS"):]
    block = block[:block.index("});")]
    for name in OpenAIWhisperConnector.get_config_schema()["properties"]:
        assert re.search(rf"^\s*{name}: '", block, re.M), f"FIELD_LABELS has no {name}"


def test_there_is_one_connector_for_openai_compatible_endpoints():
    """Decision of #717: endpoints with an OpenAI-style /audio/transcriptions
    (OpenRouter, TrustedRouter, Groq, LiteLLM) are served by the openai_whisper connector and
    its options. A second generic connector would repeat it, so none is
    registered. Extend openai_whisper instead of adding one."""
    names = {item["name"] for item in ConnectorRegistry().list_connectors()}
    assert "openai_whisper" in names
    generic = {name for name in names if "compatible" in name or name in ("openai", "openrouter", "trustedrouter")}
    assert not generic, f"second generic OpenAI-compatible connector registered: {sorted(generic)}"
    assert not os.path.exists(os.path.join(
        ROOT, "src", "services", "transcription", "connectors", "openai_compatible.py"))
