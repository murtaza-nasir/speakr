"""Requests and parsed answers of the VibeVoice connector
(src/services/transcription/connectors/vibevoice.py).

The connector runs against an in-process HTTP transport that records the
request and returns a prepared answer. Read here: the chat request the vLLM
server would receive (URL, key, model, the audio as a data URL, the prompt
with the length of the audio and the hotwords), the segments, speakers and
text built from the answer, an answer cut off in the middle, and the error
raised for a refused request, an empty or unreadable answer and a timeout;
also the model list and the health check.

Other files cover the temporary copy of the audio (test_connector_temp_files.py)
and the upload timeout (test_connector_upload_timeouts.py).

No network is used and no rows are written. ffprobe reads the length of a
generated WAV file.
"""

import base64
import io
import json
import subprocess

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import vibevoice as vibevoice_module
from src.services.transcription.connectors.vibevoice import VibeVoiceTranscriptionConnector
from src.services.transcription.exceptions import ConfigurationError, ProviderError, TranscriptionError

NOT_AUDIO = b"not audio at all"
PLAIN_PROMPT = "Please transcribe it with these keys: Start time, End time, Speaker ID, Content"
SEGMENTS = [
    {"Start": 0.0, "End": 0.4, "Content": "[Silence]"},
    {"Start": 0.4, "End": 2.0, "Speaker": 0, "Content": "Good morning."},
    {"Start": 2.0, "End": 2.5, "Content": "[Human Sounds]"},
    {"Start": 2.5, "End": 4.0, "Speaker": 1, "Content": "Hello."},
    {"Start": 4.0, "End": 5.0, "Speaker": "Guest", "Content": "Thanks for having me."},
]


def answer(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


class Server:
    """A vLLM server that records each request and answers as prepared."""

    def __init__(self, status=200, body=None, text=None, error=None):
        self.status, self.text, self.error = status, text, error
        self.body = body if body is not None else answer(json.dumps(SEGMENTS))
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

    def payload(self):
        return json.loads(self.last.content)


@pytest.fixture
def connect(monkeypatch):
    """connect(server, **config): a connector whose HTTP client talks to ``server``."""
    real_client = httpx.Client

    def make(server, **config):
        monkeypatch.setattr(vibevoice_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(server), **kwargs))
        return VibeVoiceTranscriptionConnector({"base_url": "http://vllm.test:8000/", **config})

    return make


@pytest.fixture(scope="module")
def wav(tmp_path_factory):
    path = tmp_path_factory.mktemp("vibevoice") / "two_seconds.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-ar", "16000", "-ac", "1", str(path)], check=True)
    return path.read_bytes()


def request(audio=NOT_AUDIO, filename="talk.wav", mime_type="audio/wav", **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename=filename, mime_type=mime_type, **fields)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

def test_the_chat_request_has_the_model_the_audio_as_a_data_url_and_the_key(connect):
    server = Server()
    connect(server, api_key="vk-test").transcribe(request())

    assert server.last.url == "http://vllm.test:8000/v1/chat/completions"
    assert server.last.headers["authorization"] == "Bearer vk-test"
    payload = server.payload()
    assert (payload["model"], payload["temperature"]) == ("microsoft/VibeVoice-ASR", 0.0)
    system, user = payload["messages"]
    assert (system["role"], user["role"]) == ("system", "user")
    assert user["content"] == [
        {"type": "audio_url", "audio_url": {"url": "data:audio/wav;base64," + base64.b64encode(NOT_AUDIO).decode()}},
        {"type": "text", "text": PLAIN_PROMPT}]


def test_a_server_without_a_key_gets_no_authorization_header(connect):
    server = Server()
    connect(server).transcribe(request())
    assert "authorization" not in server.last.headers


@pytest.mark.parametrize("real_audio,hotwords,prompt", [
    (True, "Speakr, Kubernetes", "This is a 2.00 seconds audio, with extra info: Speakr, Kubernetes\n\n" + PLAIN_PROMPT),
    (True, None, "This is a 2.00 seconds audio, p" + PLAIN_PROMPT[1:]),
    (False, "Speakr, Kubernetes", "Extra info: Speakr, Kubernetes\n\n" + PLAIN_PROMPT),
])
def test_the_prompt_tells_the_length_of_the_audio_and_the_hotwords_when_known(connect, wav, real_audio, hotwords,
                                                                               prompt):
    server = Server()
    connect(server).transcribe(request(audio=wav if real_audio else NOT_AUDIO, hotwords=hotwords))
    assert server.payload()["messages"][1]["content"][1]["text"] == prompt


@pytest.mark.parametrize("filename,mime_type,sent", [
    ("talk.mp3", "audio/x-custom", "audio/x-custom"),
    ("talk.mp3", None, "audio/mpeg"),
    (None, None, "audio/wav"),
])
def test_the_type_of_the_audio_is_the_one_given_else_guessed_from_the_name(connect, filename, mime_type, sent):
    server = Server()
    connect(server).transcribe(request(filename=filename, mime_type=mime_type))
    url = server.payload()["messages"][1]["content"][0]["audio_url"]["url"]
    assert url.split(";")[0] == f"data:{sent}"


def test_a_model_named_in_the_request_replaces_the_configured_one(connect):
    server = Server()
    result = connect(server, model="vibevoice-large").transcribe(request(model="vibevoice-small"))
    assert server.payload()["model"] == "vibevoice-small"
    assert result.model == "vibevoice-small"


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_segments_get_speaker_labels_and_sounds_without_a_speaker_join_the_one_before(connect):
    result = connect(Server()).transcribe(request())

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_00", "Good morning.", 0.4, 2.0),
        ("SPEAKER_00", "[Human Sounds]", 2.0, 2.5),
        ("SPEAKER_01", "Hello.", 2.5, 4.0),
        ("Guest", "Thanks for having me.", 4.0, 5.0),
    ]
    assert result.text == "Good morning. [Human Sounds] Hello. Thanks for having me."
    assert sorted(result.speakers) == ["Guest", "SPEAKER_00", "SPEAKER_01"]
    assert (result.provider, result.model) == ("vibevoice", "microsoft/VibeVoice-ASR")


def test_an_answer_cut_off_in_the_middle_keeps_the_segments_that_are_whole(connect):
    whole = json.dumps(SEGMENTS[1:4])
    cut = whole[:-1] + ', {"Start": 4.0, "End": 5.0, "Speaker": 1, "Content": "And then we wen'
    result = connect(Server(body=answer(cut))).transcribe(request())
    assert [s.text for s in result.segments] == ["Good morning.", "[Human Sounds]", "Hello."]


def test_an_answer_with_a_line_break_inside_a_text_is_read(connect):
    content = '[{"Start": 0.0, "End": 1.0, "Speaker": 0, "Content": "first line\nsecond line"}]'
    result = connect(Server(body=answer(content))).transcribe(request())
    assert [s.text for s in result.segments] == ["first line\nsecond line"]


@pytest.mark.parametrize("server,error,message,status", [
    (Server(status=500, body={"error": {"message": "CUDA out of memory"}}), ProviderError,
     "VibeVoice API error: CUDA out of memory", 500),
    (Server(status=502, text="Bad Gateway"), ProviderError, "VibeVoice API error: Bad Gateway", 502),
    (Server(body=answer("")), TranscriptionError, "VibeVoice returned empty content", None),
    (Server(body={"choices": []}), TranscriptionError, "VibeVoice returned empty content", None),
    (Server(body={"choices": None}), TranscriptionError, "VibeVoice returned empty content", None),
    (Server(body={"choices": [{"message": None}]}), TranscriptionError, "VibeVoice returned empty content", None),
    (Server(body=answer("I could not hear anything.")), TranscriptionError,
     "VibeVoice returned unparseable JSON response", None),
    (Server(body=answer('{"Start": 0, "Content": "one object, no list"}')), TranscriptionError,
     "VibeVoice returned unparseable JSON response", None),
    (Server(error=httpx.ReadTimeout("read timed out")), TranscriptionError,
     "VibeVoice API request timed out: read timed out", None),
    (Server(error=httpx.ConnectError("connection refused")), TranscriptionError,
     "VibeVoice transcription failed: connection refused", None),
])
def test_a_failed_transcription_raises_with_the_reason(connect, server, error, message, status):
    with pytest.raises(error) as raised:
        connect(server).transcribe(request())
    assert str(raised.value) == message
    assert type(raised.value) is error
    assert getattr(raised.value, "status_code", None) == status
    assert len(server.requests) == 1


# --------------------------------------------------------------------------- #
# Settings, model list, health
# --------------------------------------------------------------------------- #

def test_the_server_url_is_required():
    with pytest.raises(ConfigurationError, match="base_url is required"):
        VibeVoiceTranscriptionConnector({"model": "microsoft/VibeVoice-ASR"})


def test_the_model_list_names_the_models_the_server_has_loaded(connect):
    server = Server(body={"object": "list", "data": [
        {"id": "microsoft/VibeVoice-ASR", "owned_by": "local"}, {"id": "vibevoice-small"}, {"object": "model"}]})
    models = connect(server).list_models()
    assert server.last.url == "http://vllm.test:8000/v1/models"
    assert models == [{"id": "microsoft/VibeVoice-ASR", "label": "microsoft/VibeVoice-ASR", "owned_by": "local"},
                      {"id": "vibevoice-small", "label": "vibevoice-small", "owned_by": "vllm"}]


@pytest.mark.parametrize("server,healthy", [
    (Server(body={"data": [{"id": "m"}]}), True),
    (Server(status=503, body={"data": [{"id": "m"}]}), False),
    (Server(error=httpx.ConnectError("connection refused")), False),
])
def test_the_server_is_healthy_and_lists_models_only_when_it_answers_200(connect, server, healthy):
    connector = connect(server)
    assert connector.health_check() is healthy
    assert connector.list_models() == ([{"id": "m", "label": "m", "owned_by": "vllm"}] if healthy else [])
