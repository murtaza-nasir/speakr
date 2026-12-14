"""Requests and parsed answers of the Mossland connector
(src/services/transcription/connectors/mossland.py).

The connector runs against an in-process HTTP transport that records each
request and returns a prepared answer. Read here: the streaming request as the
provider would receive it (URL, key, the fields of the streaming contract,
the hotwords, the file part), the segments and text built from the events of
the stream, the model a request may choose, the answer of the standard model,
the refusals that end the attempt without a second submit, the asynchronous
submit after a stream that is not offered, the outcomes of a polled task and
the pace and the end of the polling.

test_mossland_connector.py covers a stalled stream, the recovery of the poll
from a dropped connection, the model list and the settings, with a replaced
client.

No network is used and no rows are written.
"""

import io
import json
import re

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import mossland as mossland_module
from src.services.transcription.connectors.mossland import MosslandTranscriptionConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"
STREAMING_VERSION = "v20260410-streamparam-20260703"
ASYNC_VERSION = "moss-transcribe-diarize-20260325"
TASK_ONLY = ['data: {"type":"task.created","task_id":"task-1"}']
DONE = {"status": "SUCCESS", "text": "One two", "duration": 2.0, "language": "en", "segments": [
    {"speaker": "S01", "text": "One", "start": 0, "end": 1}, {"speaker": "S02", "text": "two", "start": 1, "end": 2}]}


def form_of(request):
    return {name.decode(): value.decode() for name, value in
            re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', request.content, re.S)}


class Mosi:
    """The transcription route in its three modes and the task route.
    ``stream`` is a list of event lines; the other answers are a body, a
    (status, body) pair or an exception, and a str body is sent as text.
    ``polls`` are answered in order and the last one repeats."""

    def __init__(self, stream=None, sync=None, submit=None, polls=(DONE,)):
        self.stream, self.sync, self.submit, self.polls = stream, sync, submit, list(polls)
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        assert len(self.requests) < 50, "the connector does not stop polling"
        if request.method == "POST" and request.url.path == "/v1/audio/transcriptions":
            form = form_of(request)
            answer = self.stream if "stream" in form else self.submit if "async" in form else self.sync
            if isinstance(answer, list):
                return httpx.Response(200, text="".join(line + "\n\n" for line in answer),
                                      headers={"content-type": "text/event-stream"})
        elif request.method == "GET" and request.url.path == "/v1/audio/transcriptions/task-1":
            answer = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        else:
            return httpx.Response(404, json={"error": "not found"})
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
    monkeypatch.setattr(mossland_module.time, "monotonic", c.now)
    monkeypatch.setattr(mossland_module.time, "sleep", c.sleep)
    return c


@pytest.fixture
def connect(monkeypatch, clock):
    """connect(provider, **config): a connector whose HTTP client talks to ``provider``."""
    real_client = httpx.Client

    def make(provider, **config):
        monkeypatch.setattr(mossland_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(provider), **kwargs))
        return MosslandTranscriptionConnector({"api_key": " mosi-secret ", "base_url": "https://mosi.test/", **config})

    return make


def request(audio=AUDIO, **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename="meeting.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The streaming request and its events
# --------------------------------------------------------------------------- #

def test_the_streaming_request_has_the_key_the_contract_fields_and_the_file_and_its_events_become_segments(connect):
    provider = Mosi(stream=[
        ": keep-alive",
        'data: {"type":"task.created","task_id":"task-1"}',
        'data:{"type":"transcript.text.delta","delta":"Good "}',
        "data: {not json",
        'data: {"type":"transcript.segment.done","speaker":"S02","text":" Good morning. ","start":0,"end":1.5}',
        'data: {"type":"transcript.segment.done","speaker":"S01","text":"  ","start":1.5,"end":1.6}',
        'data: {"type":"transcript.segment.done","text":"Hello.","start":"1.6"}',
        'data: {"type":"transcript.text.done","text":"Good morning. Hello."}',
        "data: [DONE]",
    ])
    result = connect(provider).transcribe(request(hotwords="Speakr, MOSI", language="de", prompt="A stand-up"))

    (sent,) = provider.requests
    assert (sent.method, str(sent.url)) == ("POST", "https://mosi.test/v1/audio/transcriptions")
    assert sent.headers["authorization"] == "Bearer mosi-secret"
    form = form_of(sent)
    assert json.loads(form.pop("sampling_params")) == {"max_new_tokens": 131072, "temperature": 0}
    assert form == {"model": "moss-transcribe-diarize", "response_format": "json", "diarize": "true",
                    "version": STREAMING_VERSION, "stream": "true", "hotwords": "Speakr, MOSI"}
    assert b'name="file"; filename="meeting.wav"\r\nContent-Type: audio/wav\r\n\r\n' + AUDIO in sent.content

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("S02", "Good morning.", 0.0, 1.5), (None, "Hello.", 1.6, 0.0)]
    assert (result.text, result.speakers) == ("Good morning. Hello.", ["S02"])
    assert (result.provider, result.model) == ("mossland", "moss-transcribe-diarize")


@pytest.mark.parametrize("events,text,segments", [
    (['data: {"type":"transcript.text.delta","delta":"Good "}',
      'data: {"type":"transcript.text.delta","delta":"morning."}'], "Good morning.", None),
    (['data: {"type":"transcript.segment.done","speaker":"S01","text":"Good morning.","start":0,"end":1}',
      'data: {"type":"transcript.segment.done","speaker":"S02","text":"Hello.","start":1,"end":2}'],
     "Good morning. Hello.", 2),
])
def test_a_stream_without_a_final_text_is_stored_as_its_deltas_or_its_segments(connect, events, text, segments):
    result = connect(Mosi(stream=events)).transcribe(request())
    assert (result.text, result.segments and len(result.segments)) == (text, segments)


def test_a_stream_that_ends_with_nothing_raises_and_is_not_submitted_again(connect):
    provider = Mosi(stream=['data: {"type":"heartbeat"}', "data: [DONE]"])
    with pytest.raises(TranscriptionError, match="^Mossland streaming returned no transcript or task id$"):
        connect(provider).transcribe(request())
    assert len(provider.requests) == 1


@pytest.mark.parametrize("events,reason", [
    (['data: {"type":"error","error":{"message":"audio is longer than 4 hours"}}'], "audio is longer than 4 hours"),
    (TASK_ONLY + ['data: {"type":"transcript.failed","message":"quota exceeded"}'], "quota exceeded"),
    (['data: {"type":"task.error","error":"decoder crashed"}', "data: [DONE]"], "decoder crashed"),
])
def test_an_error_event_in_the_stream_ends_the_attempt_with_the_reason_of_the_provider(connect, events, reason):
    provider = Mosi(stream=events)
    with pytest.raises(ProviderError, match=f"^Mossland streaming failed: {reason}$"):
        connect(provider).transcribe(request())
    # Not polled and not submitted again: the provider has said that the task failed
    assert len(provider.requests) == 1


def test_an_empty_file_is_refused_before_any_request(connect):
    provider = Mosi()
    with pytest.raises(TranscriptionError, match="^Mossland: empty audio file$"):
        connect(provider).transcribe(request(audio=b""))
    assert provider.requests == []


# --------------------------------------------------------------------------- #
# The model of a request and the standard model
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("configured,asked,sent", [
    ("moss-transcribe-diarize", "large-v3", {"model": "moss-transcribe-diarize", "stream": "true",
                                              "version": STREAMING_VERSION}),
    ("moss-transcribe-diarize", "moss-transcribe", {"model": "moss-transcribe"}),
    ("moss-transcribe", "moss-transcribe-diarize-v2", {"model": "moss-transcribe-diarize-v2", "stream": "true",
                                                       "version": STREAMING_VERSION}),
])
def test_a_model_named_in_the_request_is_used_only_when_it_is_a_transcription_model(connect, configured, asked,
                                                                                    sent):
    provider = Mosi(stream=['data: {"type":"transcript.text.done","text":"streamed"}'], sync={"text": "plain"})
    result = connect(provider, model=configured).transcribe(request(model=asked))
    form = form_of(provider.requests[0])
    assert {name: form.get(name) for name in ("model", "stream", "version") if name in form} == sent
    assert (result.model, result.text) == (sent["model"], "streamed" if "stream" in sent else "plain")


def test_the_standard_model_gets_one_plain_request_and_its_answer_is_stored_with_its_segments(connect):
    answer = {"text": "", "language": "en", "duration": 2.5, "segments": [
        {"text": "Good morning.", "start": 0.2, "end": 1.0}, {"text": None}, {"text": "Hello.", "end": 2.5}]}
    provider = Mosi(sync=answer)
    result = connect(provider, model="moss-transcribe").transcribe(request(hotwords="Speakr"))

    assert form_of(provider.requests[0]) == {"model": "moss-transcribe", "response_format": "json",
                                             "hotwords": "Speakr"}
    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        (None, "Good morning.", 0.2, 1.0), (None, "Hello.", 0.0, 2.5)]
    assert (result.text, result.speakers, result.language, result.duration) == ("Good morning. Hello.", None, "en", 2.5)
    assert result.raw_response == answer


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("model,answers,status,message", [
    ("moss-transcribe-diarize", {"stream": (401, {"error": "the account is not valid"})}, 401,
     r"^Mossland streaming failed \(401\): .*the account is not valid"),
    ("moss-transcribe-diarize", {"stream": (500, "worker crashed")}, 500,
     r"^Mossland streaming failed \(500\): worker crashed$"),
    ("moss-transcribe", {"sync": (400, {"error": "unsupported format"})}, 400,
     r"^Mossland transcription failed \(400\): .*unsupported format"),
])
def test_a_refusal_that_is_not_about_the_stream_ends_the_attempt_after_one_request(connect, model, answers, status,
                                                                                  message):
    provider = Mosi(submit={"task_id": "task-1"}, **answers)
    with pytest.raises(ProviderError, match=message) as error:
        connect(provider, model=model).transcribe(request())
    assert (error.value.provider, error.value.status_code) == ("mossland", status)
    assert len(provider.requests) == 1


def test_an_unreadable_answer_of_the_standard_model_raises_a_transcription_error(connect):
    provider = Mosi(sync="not json at all")
    with pytest.raises(TranscriptionError, match="^Mossland transcription failed: "):
        connect(provider, model="moss-transcribe").transcribe(request())
    assert len(provider.requests) == 1


# --------------------------------------------------------------------------- #
# The asynchronous submit after a stream that is not offered
# --------------------------------------------------------------------------- #

def test_a_stream_that_is_not_offered_is_followed_by_one_asynchronous_submit_and_its_polls(connect, clock):
    provider = Mosi(stream=(404, "no such route"), submit={"task_id": "task-1", "status": "PENDING"},
                    polls=[{"status": "processing"}, DONE])
    result = connect(provider).transcribe(request(hotwords="Speakr"))

    assert provider.calls() == [("POST", "/v1/audio/transcriptions")] * 2 + [("GET", "/v1/audio/transcriptions/task-1")] * 2
    form = form_of(provider.requests[1])
    assert json.loads(form.pop("sampling_params")) == {"max_new_tokens": 131072, "temperature": 0}
    assert form == {"model": "moss-transcribe-diarize", "response_format": "json", "diarize": "true",
                    "version": ASYNC_VERSION, "async": "true", "hotwords": "Speakr"}
    assert AUDIO in provider.requests[1].content
    assert provider.requests[2].headers["authorization"] == "Bearer mosi-secret"
    assert clock.sleeps == [5.0]
    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("S01", "One", 0.0, 1.0), ("S02", "two", 1.0, 2.0)]
    assert (result.text, result.speakers, result.language, result.duration) == ("One two", ["S01", "S02"], "en", 2.0)


def test_an_asynchronous_submit_that_is_already_finished_is_stored_without_a_poll(connect):
    provider = Mosi(stream=(405, ""), submit={"id": "task-1", "status": "completed", "text": "Done already"})
    result = connect(provider).transcribe(request())
    assert (result.text, result.segments) == ("Done already", None)
    assert provider.calls() == [("POST", "/v1/audio/transcriptions")] * 2


@pytest.mark.parametrize("submit,status,message", [
    ((403, {"error": "plan does not include this model"}), 403,
     r"^Mossland async submit failed \(403\): .*plan does not include this model"),
    ({"status": "PENDING"}, None, "^Mossland async submit returned no task id$"),
])
def test_a_refused_asynchronous_submit_or_one_without_a_task_raises_a_provider_error(connect, submit, status,
                                                                                    message):
    provider = Mosi(stream=(400, "stream is not supported"), submit=submit)
    with pytest.raises(ProviderError, match=message) as error:
        connect(provider).transcribe(request())
    assert error.value.status_code == status
    assert provider.calls() == [("POST", "/v1/audio/transcriptions")] * 2


# --------------------------------------------------------------------------- #
# The polled task
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("polls,kind,message", [
    ([{"status": "PROCESSING"}, {"status": "FAILED", "error": {"error_msg": "audio too long"}}], TranscriptionError,
     "^Mossland task failed: audio too long$"),
    ([{"status": "error", "message": "decoder crashed"}], TranscriptionError, "^Mossland task failed: decoder crashed$"),
    ([{"status": "FAILED", "error": {"message": "no credit"}}], TranscriptionError, "^Mossland task failed: no credit$"),
    ([{"status": "FAILED"}], TranscriptionError, "^Mossland task failed: FAILED$"),
    ([{"status": "SUCCESS", "text": "  ", "segments": [{"text": ""}]}], TranscriptionError,
     "^Mossland task task-1 finished without any transcript text$"),
    ([(403, {"error": "task of another account"})], ProviderError,
     r"^Mossland poll failed \(403\): .*task of another account"),
])
def test_a_task_that_fails_is_refused_or_ends_empty_raises_with_the_reason(connect, polls, kind, message):
    provider = Mosi(stream=TASK_ONLY, polls=polls)
    with pytest.raises(kind, match=message):
        connect(provider).transcribe(request())
    assert provider.calls() == [("POST", "/v1/audio/transcriptions")] + [("GET", "/v1/audio/transcriptions/task-1")] * len(polls)


def test_the_task_asks_for_its_own_pace_and_a_task_still_in_work_at_the_poll_timeout_ends_the_attempt(connect, clock):
    provider = Mosi(stream=TASK_ONLY, polls=[{"status": "PROCESSING", "retry_after": 25}])
    with pytest.raises(TranscriptionError,
                       match=r"^Mossland transcription timed out after 60s \(task task-1 still PROCESSING\)$"):
        connect(provider, poll_timeout=60).transcribe(request())
    assert clock.sleeps == [25.0, 25.0, 10.0]
    assert len(provider.requests) == 1 + 4


@pytest.mark.parametrize("poll,message", [
    ((503, "restarting"), "^Mossland task task-1 did not recover$"),
    ((429, "slow down"), "^Mossland task task-1 did not recover$"),
    (httpx.ConnectError("connection refused"), "^Mossland task task-1 unreachable$"),
])
def test_a_task_that_cannot_be_polled_until_the_poll_timeout_ends_the_attempt(connect, clock, poll, message):
    provider = Mosi(stream=TASK_ONLY, polls=[poll])
    with pytest.raises(TranscriptionError, match=message):
        connect(provider, poll_timeout=12).transcribe(request())
    assert clock.sleeps == [5.0, 5.0, 2.0]
    assert len(provider.requests) == 1 + 4
