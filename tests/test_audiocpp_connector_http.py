"""Requests and parsed answers of the audio.cpp connector
(src/services/transcription/connectors/audiocpp.py) that
test_audiocpp_connector.py does not read.

The connector runs against an in-process HTTP transport that records the
request and returns a prepared answer. Read here: the multipart request as the
server would receive it for a file that was read before, an empty recording,
a recording FFmpeg cannot convert or with FFmpeg missing, an answer that is
JSON and no object, a server that cannot be reached, speaker turns that arrive
out of order or without a speaker, word tokens with their own spacing, and the
health check.

No network is used and no rows are written.
"""

import io
import re
import shutil
import subprocess
import wave

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import audiocpp as audiocpp_module
from src.services.transcription.connectors.audiocpp import AudioCppResponseError, AudioCppTranscriptionConnector
from src.services.transcription.exceptions import AudioFormatError, ProviderError, TranscriptionError

RATE = 16000


def wav_bytes(seconds=0.25):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(b"\x01\x00" * int(RATE * seconds))
    return buffer.getvalue()


class Server:
    """An audio.cpp server that records each request and answers as prepared:
    a body (a str is sent as text) with ``status``, or an exception that is raised."""

    def __init__(self, status=200, body=None):
        self.status, self.body = status, body if body is not None else {"text": "hello"}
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
        return {name.decode(): value.decode() for name, value in
                re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', self.requests[-1].content, re.S)}


@pytest.fixture
def connect(monkeypatch):
    """connect(server, **config): a connector whose HTTP client talks to ``server``."""
    real_client = httpx.Client

    def make(server, **config):
        monkeypatch.setattr(audiocpp_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(server), **kwargs))
        return AudioCppTranscriptionConnector({"base_url": "http://audiocpp.test:8080/v1/", "model": "parakeet-tdt",
                                               **config})

    return make


def request(audio, filename="meeting.wav", **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename=filename, **fields)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

def test_a_file_that_was_read_before_is_sent_whole_with_the_model_and_the_language(connect):
    server, audio = Server(), wav_bytes()
    req = request(audio, filename="uploads/Team meeting.wav", language="de")
    req.audio_file.read()
    result = connect(server, api_key="proxy-secret").transcribe(req)

    (sent,) = server.requests
    assert (sent.method, str(sent.url)) == ("POST", "http://audiocpp.test:8080/v1/audio/transcriptions/details")
    assert sent.headers["authorization"] == "Bearer proxy-secret"
    assert server.form() == {"model": "parakeet-tdt", "language": "de"}
    assert b'name="file"; filename="Team meeting.wav"\r\nContent-Type: audio/wav\r\n\r\n' + audio in sent.content
    assert (result.text, result.segments, result.model, result.provider) == ("hello", None, "parakeet-tdt",
                                                                             "audiocpp")


def test_an_empty_recording_is_refused_before_any_request(connect):
    server = Server()
    with pytest.raises(AudioFormatError, match="^The recording is empty.$"):
        connect(server).transcribe(request(b""))
    assert server.requests == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_a_recording_ffmpeg_cannot_read_is_refused_before_any_request(connect):
    server = Server()
    with pytest.raises(AudioFormatError, match="^Could not convert the recording to WAV for audio.cpp: "):
        connect(server).transcribe(request(b"this is no audio at all", filename="notes.mp3"))
    assert server.requests == []


def test_a_recording_that_needs_ffmpeg_is_refused_when_ffmpeg_is_missing(connect, monkeypatch):
    def no_ffmpeg(command, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", command[0])

    monkeypatch.setattr(subprocess, "run", no_ffmpeg)
    server = Server()
    with pytest.raises(AudioFormatError, match="^FFmpeg is needed to send audio to audio.cpp and was not found.$"):
        connect(server).transcribe(request(b"ID3-an-mp3-file", filename="talk.mp3"))
    assert server.requests == []


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("body", [[{"text": "hello"}], "\"hello\"", "null"])
def test_an_answer_that_is_json_and_no_object_is_refused(connect, body):
    with pytest.raises(AudioCppResponseError, match="^audio.cpp answered with JSON that is not an object.$"):
        connect(Server(body=body)).transcribe(request(wav_bytes()))


def test_a_server_that_cannot_be_reached_raises_a_transcription_error_with_the_reason(connect):
    server = Server(body=httpx.ConnectError("connection refused"))
    with pytest.raises(TranscriptionError, match="^audio.cpp request failed: connection refused$") as error:
        connect(server).transcribe(request(wav_bytes()))
    assert not isinstance(error.value, ProviderError)


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_turns_are_stored_in_time_order_and_a_turn_without_a_speaker_has_no_label(connect):
    server = Server(body={"text": "", "language": 7, "sample_rate": RATE, "speaker_turns": [
        {"start_sample": 3 * RATE, "end_sample": 4 * RATE, "speaker_id": "speaker_1", "text": "Third."},
        "not a turn",
        {"start_sample": 0, "end_sample": RATE, "speaker_id": "speaker_0", "text": " First. "},
        {"start_sample": RATE, "end_sample": 3 * RATE, "text": "Second."},
        {"start_sample": 4 * RATE, "end_sample": 5 * RATE, "speaker_id": "", "text": "Fourth."},
    ]})
    result = connect(server).transcribe(request(wav_bytes()))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_00", "First.", 0.0, 1.0), (None, "Second.", 1.0, 3.0), ("SPEAKER_01", "Third.", 3.0, 4.0),
        (None, "Fourth.", 4.0, 5.0)]
    assert result.speakers == ["SPEAKER_00", "SPEAKER_01"]
    assert (result.text, result.language) == ("First. Second. Third. Fourth.", None)


def test_word_tokens_with_their_own_spacing_are_joined_as_they_are(connect):
    words = [{"word": " Guten", "start_sample": 0, "end_sample": 4000},
             {"word": " Mor", "start_sample": 4000, "end_sample": 6000},
             {"word": "gen.", "start_sample": 6000, "end_sample": 8000},
             {"word": " Hallo.", "start_sample": 16000, "end_sample": 20000},
             {"word": None, "start_sample": 20000, "end_sample": 21000},
             {"word": " late", "start_sample": "x", "end_sample": 22000}]
    server = Server(body={"sample_rate": RATE, "words": words, "segments": [
        {"start_sample": 16000, "end_sample": 32000}, {"start_sample": 0, "end_sample": 16000},
        {"start_sample": 32000, "end_sample": 48000}]})
    result = connect(server).transcribe(request(wav_bytes()))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        (None, "Guten Morgen.", 0.0, 1.0), (None, "Hallo.", 1.0, 2.0)]
    assert (result.text, result.speakers) == ("Guten Morgen. Hallo.", None)


# --------------------------------------------------------------------------- #
# The health check
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("answer,healthy", [(200, True), (204, True), (401, False), (503, False),
                                            (httpx.ConnectError("refused"), False)])
def test_the_server_is_healthy_when_health_answers_below_400(monkeypatch, answer, healthy):
    seen = []

    def fake_get(url, **kwargs):
        seen.append((url, kwargs.get("headers")))
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"status": "ok"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    connector = AudioCppTranscriptionConnector({"base_url": "http://audiocpp.test:8080/v1", "api_key": "proxy-secret"})
    assert connector.health_check() is healthy
    assert seen == [("http://audiocpp.test:8080/health", {"Authorization": "Bearer proxy-secret"})]
