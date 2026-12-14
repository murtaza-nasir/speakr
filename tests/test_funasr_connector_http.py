"""Requests and parsed answers of the Alibaba FunASR connector
(src/services/transcription/connectors/alibaba_funasr.py).

The connector runs against an in-process HTTP transport that records each
request and returns a prepared answer. Read here: the submit request (URL,
key, the asynchronous header, model, the file URL and the parameters of the
settings), the polls of the task, the download of the transcript without the
key, the segments in seconds built from the sentences, and the error for a
refused or unreadable submit, a failed task or subtask, a result that cannot
be downloaded, a dropped poll and a task that never ends.

test_funasr.py covers the file URL of a recording, the staging objects, the
diarization and speaker-count parameters, the retries of a refused poll and
the log text.

No network is used and no rows are written.
"""

import io
import json

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import alibaba_funasr as funasr_module
from src.services.transcription.connectors.alibaba_funasr import AlibabaFunASRConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

FILE_URL = "https://bucket.oss.test/funasr/1/talk.wav?X-Amz-Signature=abc"
RESULT_URL = "https://results.oss.test/out/task-1.json?Signature=def"
SUBMITTED = {"output": {"task_id": "task-1", "task_status": "PENDING"}}


def task(status, **output):
    return {"output": {"task_id": "task-1", "task_status": status, **output}}


SUCCEEDED = task("SUCCEEDED", results=[{"file_url": FILE_URL, "subtask_status": "SUCCEEDED",
                                        "transcription_url": RESULT_URL}])
TRANSCRIPT = {"file_url": FILE_URL, "transcripts": [{"channel_id": 0, "text": "Good morning. Hello.", "sentences": [
    {"begin_time": 100, "end_time": 3820, "text": " Good morning. ", "sentence_id": 1, "speaker_id": 1},
    {"begin_time": 3820, "end_time": 3900, "text": "  ", "sentence_id": 2, "speaker_id": 0},
    {"begin_time": 4005, "end_time": 5250, "text": "Hello.", "sentence_id": 3, "speaker_id": 0},
]}]}


class DashScope:
    """The submit, task and result routes. ``polls`` are answered in order and
    the last one repeats; an answer is a body, a (status, body) pair or an
    exception, and a str body is sent as text."""

    def __init__(self, submit=SUBMITTED, polls=(SUCCEEDED,), result=TRANSCRIPT):
        self.submit, self.polls, self.result = submit, list(polls), result
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        assert len(self.requests) < 50, "the connector does not stop polling"
        if request.method == "POST" and request.url.path == "/api/v1/services/audio/asr/transcription":
            answer = self.submit
        elif request.method == "GET" and request.url.path == "/api/v1/tasks/task-1":
            answer = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        elif request.method == "GET" and request.url.host == "results.oss.test":
            answer = self.result
        else:
            return httpx.Response(404, json={"code": "NotFound"})
        status, body = answer if isinstance(answer, tuple) else (200, answer)
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def calls(self):
        return [(r.method, str(r.url)) for r in self.requests]


@pytest.fixture
def sleeps(monkeypatch):
    slept = []
    monkeypatch.setattr(funasr_module.time, "sleep", slept.append)
    return slept


@pytest.fixture
def connect(monkeypatch, sleeps):
    """connect(service, **config): a connector whose HTTP clients talk to ``service``."""
    real_client = httpx.Client
    monkeypatch.setattr(AlibabaFunASRConnector, "timeout", 60)

    def make(service, **config):
        monkeypatch.setattr(funasr_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(service), **kwargs))
        return AlibabaFunASRConnector({"api_key": "dash-secret", "base_url": "https://dashscope.test/api/v1/",
                                       **config})

    return make


def request(urls=(FILE_URL,), **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(b"unused"), filename="talk.wav",
                                extra_options={"funasr_file_urls": list(urls)}, **fields)


# --------------------------------------------------------------------------- #
# Submit, poll, download
# --------------------------------------------------------------------------- #

def test_a_recording_is_submitted_by_its_url_polled_until_it_ends_and_its_transcript_downloaded(connect, sleeps):
    service = DashScope(polls=[task("PENDING"), task("RUNNING"), SUCCEEDED])
    result = connect(service, poll_interval=7).transcribe(request(urls=[FILE_URL, "https://other.test/second.wav"]))

    assert service.calls() == [
        ("POST", "https://dashscope.test/api/v1/services/audio/asr/transcription"),
        ("GET", "https://dashscope.test/api/v1/tasks/task-1"), ("GET", "https://dashscope.test/api/v1/tasks/task-1"),
        ("GET", "https://dashscope.test/api/v1/tasks/task-1"), ("GET", RESULT_URL)]
    submit, *polls, download = service.requests
    assert (submit.headers["authorization"], submit.headers["x-dashscope-async"]) == ("Bearer dash-secret", "enable")
    assert json.loads(submit.content) == {"model": "fun-asr", "input": {"file_urls": [FILE_URL]},
                                          "parameters": {"language_hints": ["zh", "en"]}}
    assert [r.headers["authorization"] for r in polls] == ["Bearer dash-secret"] * 3
    assert "authorization" not in download.headers
    assert sleeps == [7, 7]

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_1", "Good morning.", 0.1, 3.82), ("SPEAKER_0", "Hello.", 4.005, 5.25)]
    assert result.text == "[SPEAKER_1]: Good morning.\n[SPEAKER_0]: Hello."
    assert result.speakers == ["SPEAKER_0", "SPEAKER_1"]
    assert (result.provider, result.model, result.raw_response) == ("funasr", "fun-asr", TRANSCRIPT)


def test_the_settings_of_the_connector_are_sent_as_parameters(connect):
    service = DashScope()
    connect(service, model="paraformer-v2", disfluency_removal_enabled=True, timestamp_alignment_enabled=True,
            vocabulary_id="vocab-9", language_hints=["de"], channel_id=[0, 1]).transcribe(request(diarize=True))
    assert json.loads(service.requests[0].content) == {
        "model": "paraformer-v2", "input": {"file_urls": [FILE_URL]},
        "parameters": {"diarization_enabled": True, "disfluency_removal_enabled": True,
                       "timestamp_alignment_enabled": True, "vocabulary_id": "vocab-9", "language_hints": ["de"],
                       "channel_id": [0, 1]}}


def test_no_parameters_are_sent_when_none_is_set(connect):
    service = DashScope()
    connect(service, language_hints=[]).transcribe(request())
    assert json.loads(service.requests[0].content) == {"model": "fun-asr", "input": {"file_urls": [FILE_URL]}}


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_sentences_of_every_channel_are_kept_and_missing_fields_get_speaker_0_and_time_0(connect):
    transcript = {"transcripts": [
        {"channel_id": 0, "sentences": [{"text": "Left.", "begin_time": 1500, "end_time": "2500", "speaker_id": 2}]},
        {"channel_id": 1, "sentences": [{"text": "Right."}, {"text": "Again.", "begin_time": "soon", "end_time": None}]},
        {"channel_id": 2, "sentences": [{"text": "Null.", "speaker_id": None}]},
        {"channel_id": 3},
    ]}
    result = connect(DashScope(result=transcript)).transcribe(request())
    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("SPEAKER_2", "Left.", 1.5, 2.5), ("SPEAKER_0", "Right.", 0.0, 0.0), ("SPEAKER_0", "Again.", 0.0, 0.0),
        ("SPEAKER_0", "Null.", 0.0, 0.0)]
    assert result.speakers == ["SPEAKER_0", "SPEAKER_2"]


@pytest.mark.parametrize("transcript", [{"transcripts": []}, {"file_url": FILE_URL},
                                        {"transcripts": [{"sentences": [{"text": " "}]}]}])
def test_a_transcript_without_sentences_is_an_empty_result(connect, transcript):
    result = connect(DashScope(result=transcript)).transcribe(request())
    assert (result.text, result.segments, result.speakers) == ("", [], [])


def test_a_task_that_found_no_speech_is_an_empty_result_and_nothing_is_downloaded(connect):
    service = DashScope(polls=[task("FAILED", code="SUCCESS_WITH_NO_VALID_FRAGMENT", message="no valid fragment")])
    result = connect(service).transcribe(request())
    assert (result.text, result.segments, result.speakers) == ("", [], [])
    assert [r for r in service.requests if r.url.host == "results.oss.test"] == []


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("submit,status,message", [
    ((429, {"code": "Throttling", "message": "Requests throttling triggered."}), 429,
     r"^FunASR request failed, status 429: .*Throttling.*Requests throttling triggered"),
    ((500, ""), 500, "^FunASR request failed, status 500$"),
    ((200, "<html><body>proxy sign-in</body></html>"), 200, "^FunASR service returned an HTML error page$"),
    ((200, "accepted"), 200, "^FunASR service returned invalid response: "),
    ((200, {"output": {"task_status": "PENDING"}}), 200, "^FunASR did not return a task_id$"),
    ((200, {"request_id": "r-1"}), 200, "^FunASR did not return a task_id$"),
])
def test_a_refused_or_unreadable_submit_raises_a_provider_error_and_nothing_is_polled(connect, submit, status,
                                                                                    message):
    service = DashScope(submit=submit)
    with pytest.raises(ProviderError, match=message) as error:
        connect(service).transcribe(request())
    assert (error.value.provider, error.value.status_code) == ("funasr", status)
    assert len(service.requests) == 1


@pytest.mark.parametrize("submit,message", [
    (httpx.ReadTimeout("no answer"), r"^FunASR request timed out \(60s\)$"),
    (httpx.ConnectError("connection refused"), "^FunASR transcription failed: connection refused$"),
])
def test_a_submit_that_times_out_or_cannot_connect_raises_a_transcription_error(connect, submit, message):
    service = DashScope(submit=submit)
    with pytest.raises(TranscriptionError, match=message):
        connect(service).transcribe(request())
    assert len(service.requests) == 1


@pytest.mark.parametrize("polls,kind,message", [
    ([task("RUNNING"), task("FAILED", code="InvalidFile.DecodeFailed", message="The audio cannot be decoded.")],
     ProviderError, r"^FunASR task failed: The audio cannot be decoded\. \(code: InvalidFile\.DecodeFailed\)$"),
    ([task("FAILED")], ProviderError, r"^FunASR task failed: Task failed \(code: UNKNOWN_ERROR\)$"),
    ([task("FAILED", code="ASR_RESPONSE_HAVE_NO_WORDS", message="no words")], TranscriptionError,
     "^No speech detected in audio file"),
    ([task("SUCCEEDED", results=[])], TranscriptionError, "^FunASR returned empty results$"),
    ([task("SUCCEEDED", results=[{"subtask_status": "FAILED", "code": "InvalidFile.DownloadFailed",
                                  "message": "The file cannot be downloaded."}])], TranscriptionError,
     r"^FunASR subtask failed: The file cannot be downloaded\. \(code: InvalidFile\.DownloadFailed\)$"),
    ([task("SUCCEEDED", results=[{"subtask_status": "SUCCEEDED"}])], TranscriptionError,
     "^FunASR response missing transcription_url$"),
])
def test_a_failed_task_or_subtask_raises_with_the_reason_and_nothing_is_downloaded(connect, sleeps, polls, kind,
                                                                                  message):
    service = DashScope(polls=polls)
    with pytest.raises(kind, match=message):
        connect(service).transcribe(request())
    assert [r for r in service.requests if r.url.host == "results.oss.test"] == []
    assert len(service.requests) == 1 + len(polls)


@pytest.mark.parametrize("result,kind,status,message", [
    ((403, "<Error><Code>AccessDenied</Code></Error>"), ProviderError, 403,
     "^Transcription result download failed, status: 403$"),
    ((200, "not json at all"), TranscriptionError, None, "^Transcription result download failed: "),
    (httpx.ConnectError("connection refused"), TranscriptionError, None,
     "^Transcription result download failed: connection refused$"),
])
def test_a_transcript_that_cannot_be_downloaded_raises_with_the_status(connect, result, kind, status, message):
    with pytest.raises(kind, match=message) as error:
        connect(DashScope(result=result)).transcribe(request())
    assert getattr(error.value, "status_code", None) == status


def test_a_dropped_or_unreadable_poll_is_asked_again(connect, sleeps):
    service = DashScope(polls=[httpx.ConnectError("reset"), (200, "not json"), (503, "busy"), SUCCEEDED])
    result = connect(service, poll_interval=5).transcribe(request())
    assert len(result.segments) == 2
    assert sleeps == [5, 5, 5]


def test_a_task_that_never_ends_raises_after_timeout_divided_by_interval_polls(connect, sleeps):
    service = DashScope(polls=[task("RUNNING")])
    with pytest.raises(TranscriptionError, match="^Task polling timed out, task_id: task-1$"):
        connect(service, poll_interval=20).transcribe(request())
    assert len(service.requests) == 1 + 3
    assert sleeps == [20, 20, 20]
