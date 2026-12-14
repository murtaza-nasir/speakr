"""Requests and parsed answers of the AssemblyAI connector
(src/services/transcription/connectors/assemblyai.py).

The connector runs against an in-process HTTP transport that records each
request and returns a prepared answer. Read here: the three requests of a
recording (upload, submit, poll) with the key and the audio, the saved
transcript id and the retry that polls it, the segments built from the
utterances, the error for each request that is refused, a failed or unreadable
transcript, a poll that runs out of time and an empty file.

Other files cover the fields of the submit payload
(test_cov_assemblyai_connector.py), key terms, disfluencies and the upload
timeout (test_assemblyai_keyterms_and_timeouts.py) and the probe
(test_asr_probes.py).

No network is used and no rows are written.
"""

import io
import json

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import assemblyai as assemblyai_module
from src.services.transcription.connectors.assemblyai import AssemblyAITranscriptionConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"
UPLOAD_URL = "https://cdn.assemblyai.test/upload/abc"
DONE = {"status": "completed", "text": "hello", "language_code": "en", "audio_duration": 3.5}
PROCESSING = {"status": "processing"}


class AssemblyAI:
    """The upload, submit and poll routes. ``polls`` are answered in order and
    the last one repeats; an answer is a body, a (status, body) pair or an
    exception, and a str body is sent as text."""

    def __init__(self, upload=None, submit=None, polls=None):
        self.upload = upload if upload is not None else {"upload_url": UPLOAD_URL}
        self.submit = submit if submit is not None else {"id": "t-1", "status": "queued"}
        self.polls = list(polls if polls is not None else [DONE])
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        assert len(self.requests) < 50, "the connector does not stop polling"
        if request.method == "POST" and request.url.path == "/v2/upload":
            answer = self.upload
        elif request.method == "POST" and request.url.path == "/v2/transcript":
            answer = self.submit
        elif request.method == "GET" and request.url.path.startswith("/v2/transcript/"):
            answer = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        else:
            return httpx.Response(404, json={"error": "Not found"})
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def calls(self):
        return [(r.method, r.url.path) for r in self.requests]


class Clock:
    def __init__(self):
        self.t, self.sleeps = 1000.0, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(assemblyai_module.time, "monotonic", c.now)
    monkeypatch.setattr(assemblyai_module.time, "sleep", c.sleep)
    return c


@pytest.fixture
def connect(monkeypatch, clock):
    """connect(provider, **config): a connector whose HTTP client talks to ``provider``."""
    real_client = httpx.Client

    def make(provider, **config):
        monkeypatch.setattr(assemblyai_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(provider), **kwargs))
        return AssemblyAITranscriptionConnector({"api_key": " aai-secret ", "base_url": "https://aai.test/", **config})

    return make


def request(audio=AUDIO, **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# Upload, submit, poll
# --------------------------------------------------------------------------- #

def test_a_recording_is_uploaded_submitted_with_the_upload_url_and_polled_with_the_raw_key(connect, clock):
    provider = AssemblyAI(polls=[{"status": "queued"}, PROCESSING, DONE])
    result = connect(provider).transcribe(request())

    assert [(r.method, str(r.url)) for r in provider.requests] == [
        ("POST", "https://aai.test/v2/upload"), ("POST", "https://aai.test/v2/transcript"),
        ("GET", "https://aai.test/v2/transcript/t-1"), ("GET", "https://aai.test/v2/transcript/t-1"),
        ("GET", "https://aai.test/v2/transcript/t-1")]
    assert [r.headers["authorization"] for r in provider.requests] == ["aai-secret"] * 5
    upload, submit = provider.requests[:2]
    assert (upload.content, upload.headers["content-type"]) == (AUDIO, "application/octet-stream")
    assert json.loads(submit.content) == {"audio_url": UPLOAD_URL, "punctuate": True, "format_text": True,
                                          "language_detection": True, "disfluencies": False}
    assert clock.sleeps == [3.0, 3.0]
    assert (result.text, result.segments, result.language, result.duration) == ("hello", None, "en", 3.5)


def test_a_file_that_was_read_before_is_uploaded_from_its_start(connect):
    provider = AssemblyAI()
    req = request()
    req.audio_file.read()
    connect(provider).transcribe(req)
    assert provider.requests[0].content == AUDIO


def test_an_empty_file_is_refused_before_any_request(connect):
    provider = AssemblyAI()
    with pytest.raises(TranscriptionError, match="AssemblyAI: empty audio file"):
        connect(provider).transcribe(request(audio=b""))
    assert provider.requests == []


def test_the_transcript_id_is_saved_and_a_retry_polls_it_without_a_second_upload(connect):
    saved = []
    first = AssemblyAI(polls=[(500, "worker restarting")])
    with pytest.raises(ProviderError):
        connect(first).transcribe(request(save_provider_task=saved.append))
    assert saved == [{"transcript_id": "t-1"}]

    retry = AssemblyAI(polls=[PROCESSING, DONE])
    result = connect(retry).transcribe(request(provider_task=saved[0], save_provider_task=saved.append))
    assert retry.calls() == [("GET", "/v2/transcript/t-1")] * 2
    assert result.text == "hello"


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_utterances_become_segments_in_seconds_and_blank_ones_are_left_out(connect):
    provider = AssemblyAI(polls=[{**DONE, "text": "Good morning. Hello. Who is this?", "utterances": [
        {"speaker": "B", "text": " Good morning. ", "start": 1234, "end": 2950, "confidence": 0.93},
        {"speaker": "A", "text": "   ", "start": 2950, "end": 3000},
        {"speaker": "A", "text": "Hello.", "start": 3000, "end": 4100, "confidence": 0.5},
        {"speaker": None, "text": "Who is this?", "start": 4100},
        {"speaker": "A", "text": None, "start": 5000, "end": 5100},
    ]}])
    result = connect(provider, model="universal-2").transcribe(request(diarize=True))

    assert [(s.speaker, s.text, s.start_time, s.end_time, s.confidence) for s in result.segments] == [
        ("B", "Good morning.", 1.234, 2.95, 0.93), ("A", "Hello.", 3.0, 4.1, 0.5),
        ("Unknown", "Who is this?", 4.1, None, None)]
    assert result.text == "[B]: Good morning.\n[A]: Hello.\n[Unknown]: Who is this?"
    assert result.speakers == ["A", "B", "Unknown"]
    assert (result.provider, result.model) == ("assemblyai", "universal-2")


@pytest.mark.parametrize("utterances,segments", [([], None), (None, None),
                                                 ([{"speaker": "A", "text": "  ", "start": 0, "end": 10}], [])])
def test_an_answer_without_spoken_utterances_is_stored_as_its_text(connect, utterances, segments):
    provider = AssemblyAI(polls=[{**DONE, "text": "Just text", "utterances": utterances}])
    result = connect(provider).transcribe(request(diarize=True))
    assert (result.text, result.segments, result.model) == ("Just text", segments, "default")


@pytest.mark.xfail(strict=True, reason="the result names the configured model, not the model the request asked for")
def test_the_result_names_the_model_that_was_requested(connect):
    provider = AssemblyAI()
    result = connect(provider, model="universal-3-pro").transcribe(request(model="universal-2"))
    assert json.loads(provider.requests[1].content)["speech_models"] == ["universal-2"]
    assert result.model == "universal-2"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("provider,status,message,calls", [
    (AssemblyAI(upload=(401, {"error": "Authentication error, the account is not valid"})), 401,
     r"AssemblyAI upload failed \(401\): .*Authentication error", 1),
    (AssemblyAI(upload={"upload_url": ""}), None, "AssemblyAI upload returned no upload_url", 1),
    (AssemblyAI(submit=(400, {"error": "language_code xx is not supported"})), 400,
     r"AssemblyAI submit failed \(400\): .*language_code xx is not supported", 2),
    (AssemblyAI(submit={"status": "queued"}), None, "AssemblyAI submit returned no transcript id", 2),
    (AssemblyAI(polls=[PROCESSING, (502, "<html><body><h1>502 Bad Gateway</h1></body></html>")]), 502,
     r"AssemblyAI poll failed \(502\): HTML error page", 4),
])
def test_a_refused_upload_submit_or_poll_raises_with_the_status_and_ends_the_attempt(connect, provider, status,
                                                                                     message, calls):
    saved = []
    with pytest.raises(ProviderError, match=message) as error:
        connect(provider).transcribe(request(save_provider_task=saved.append))
    assert (error.value.provider, error.value.status_code) == ("assemblyai", status)
    assert len(provider.requests) == calls
    assert saved == ([{"transcript_id": "t-1"}] if calls > 2 else [])


@pytest.mark.parametrize("provider,message,calls", [
    (AssemblyAI(polls=[PROCESSING, {"status": "error", "error": "Audio duration is too short."}]),
     "^AssemblyAI transcription failed: Audio duration is too short.$", 4),
    (AssemblyAI(polls=[{"status": "error"}]), "^AssemblyAI transcription failed: unknown error$", 3),
    (AssemblyAI(polls=["not json at all"]), "^AssemblyAI transcription failed: ", 3),
    (AssemblyAI(upload=httpx.WriteTimeout("the upload timed out")),
     "^AssemblyAI transcription failed: the upload timed out$", 1),
    (AssemblyAI(submit=httpx.ConnectError("connection refused")),
     "^AssemblyAI transcription failed: connection refused$", 2),
])
def test_a_failed_transcript_an_unreadable_answer_and_a_dropped_connection_raise_a_transcription_error(
        connect, provider, message, calls):
    with pytest.raises(TranscriptionError, match=message):
        connect(provider).transcribe(request())
    assert len(provider.requests) == calls


def test_a_transcript_still_in_work_after_the_poll_timeout_ends_the_attempt(connect, clock):
    provider = AssemblyAI(polls=[PROCESSING])
    with pytest.raises(TranscriptionError,
                       match=r"AssemblyAI transcription timed out after 10s \(transcript t-1 still 'processing'\)"):
        connect(provider, poll_timeout=10, poll_interval=4).transcribe(request())
    assert clock.sleeps == [4.0, 4.0, 4.0]
    assert provider.calls()[2:] == [("GET", "/v2/transcript/t-1")] * 4
