"""Requests and parsed answers of the Tencent ASR connector
(src/services/transcription/connectors/tencent_asr.py) that test_tencent_asr.py
and test_provider_task_resume.py do not read.

The connector runs against an in-process HTTP transport that records each
request and returns a prepared answer. Read here: the signed submit request
(URL, the TC3 signature over the body that was sent, the action and version
headers, the audio and its options in the body) and the poll request, the
answer of a refused submit with the saved state a retry would find, a submit
without a usable task ID, a poll that is refused, the pace and the end of the
polling, and the sentences of a result.

No network is used and no rows are written.
"""

import base64
import hashlib
import hmac
import io
import json
import time

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import tencent_asr as tencent_module
from src.services.transcription.connectors.tencent_asr import TencentASRConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"
NOW = 1700000000
SUBMITTED = {"Data": {"TaskId": 42}}
SUBMITTING = {"submitting": True, "staging_locator": None}


def done(**data):
    return {"Data": {"TaskId": 42, "Status": 2, "StatusStr": "success", **data}}


def tc3_authorization(secret_id, secret_key, body, timestamp):
    """The Authorization header of Tencent Cloud API 3.0 for the ASR service,
    written from the signature method of the Tencent documentation."""
    def digest(key, text):
        return hmac.new(key, text.encode(), hashlib.sha256).digest()

    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    canonical_request = "\n".join([
        "POST", "/", "", "content-type:application/json; charset=utf-8\nhost:asr.tencentcloudapi.com\n",
        "content-type;host", hashlib.sha256(body).hexdigest()])
    scope = f"{date}/asr/tc3_request"
    string_to_sign = "\n".join(["TC3-HMAC-SHA256", str(timestamp), scope,
                                hashlib.sha256(canonical_request.encode()).hexdigest()])
    signing_key = digest(digest(digest(("TC3" + secret_key).encode(), date), "asr"), "tc3_request")
    signature = hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, SignedHeaders=content-type;host, Signature={signature}"


class Tencent:
    """The API endpoint. ``answers`` are given in order and the last one
    repeats: a ``Response`` body, an HTTP status or an exception."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        assert len(self.requests) < 50, "the connector does not stop polling"
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer, text="gateway")
        return httpx.Response(200, json={"Response": answer})

    def actions(self):
        return [r.headers["x-tc-action"] for r in self.requests]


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
    monkeypatch.setattr(tencent_module.time, "monotonic", c.now)
    monkeypatch.setattr(tencent_module.time, "sleep", c.sleep)
    monkeypatch.setattr(tencent_module.time, "time", lambda: NOW + 0.75)
    return c


@pytest.fixture
def connect(monkeypatch, clock):
    """connect(provider, **config): a connector whose HTTP client talks to ``provider``."""
    real_client = httpx.Client

    def make(provider, **config):
        monkeypatch.setattr(tencent_module.httpx, "Client",
                            lambda **kwargs: real_client(transport=httpx.MockTransport(provider), **kwargs))
        return TencentASRConnector({"secret_id": " AKIDtest ", "secret_key": " tencent-secret ", **config})

    return make


def request(audio=AUDIO, **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The signed requests
# --------------------------------------------------------------------------- #

def test_the_submit_and_the_poll_are_signed_over_the_body_that_is_sent_and_the_audio_goes_inline(connect, clock):
    provider = Tencent(SUBMITTED, {"Data": {"TaskId": 42, "Status": 0}}, {"Data": {"TaskId": 42, "Status": 1}},
                       done(Result="[0:0.000,0:1.200]  hello\n", AudioDuration=1.2))
    result = connect(provider, model="16k_zh_en_2.0", hotword_id="table-7").transcribe(request(diarize=True))

    assert provider.actions() == ["CreateRecTask", "DescribeTaskStatus", "DescribeTaskStatus", "DescribeTaskStatus"]
    for sent in provider.requests:
        assert (sent.method, str(sent.url)) == ("POST", "https://asr.tencentcloudapi.com")
        assert sent.headers["authorization"] == tc3_authorization("AKIDtest", "tencent-secret", sent.content, NOW)
        assert (sent.headers["content-type"], sent.headers["host"]) == ("application/json; charset=utf-8",
                                                                        "asr.tencentcloudapi.com")
        assert (sent.headers["x-tc-version"], sent.headers["x-tc-timestamp"]) == ("2019-06-14", str(NOW))
    assert json.loads(provider.requests[0].content) == {
        "EngineModelType": "16k_zh_en_2.0", "ChannelNum": 1, "ResTextFormat": 3, "SpeakerDiarization": 1,
        "HotwordId": "table-7", "SourceType": 1, "Data": base64.b64encode(AUDIO).decode(), "DataLen": len(AUDIO)}
    assert [json.loads(r.content) for r in provider.requests[1:]] == [{"TaskId": 42}] * 3
    assert clock.sleeps == [5.0, 5.0]
    assert (result.text, result.segments, result.duration, result.model) == (
        "[0:0.000,0:1.200]  hello\n", None, 1.2, "16k_zh_en_2.0")


def test_hotwords_outside_ascii_are_signed_and_sent_as_utf8(connect):
    provider = Tencent(SUBMITTED, done(Result="ok"))
    connect(provider).transcribe(request(hotwords="志恒, Speakr"))
    sent = provider.requests[0]
    assert "志恒|5,Speakr|5".encode("utf-8") in sent.content
    assert sent.headers["authorization"] == tc3_authorization("AKIDtest", "tencent-secret", sent.content, NOW)


# --------------------------------------------------------------------------- #
# A refused submit
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("answer,status,message,saved", [
    ({"Error": {"Code": "AuthFailure.SignatureFailure", "Message": "PRIVATE"}}, 400,
     "^Tencent CreateRecTask: AuthFailure.SignatureFailure. Check credentials, CAM permissions and system clock.$",
     [SUBMITTING, None]),
    ({"Error": {"Code": "RequestLimitExceeded"}}, 429, "^Tencent CreateRecTask: RequestLimitExceeded.$",
     [SUBMITTING, None]),
    ({"Error": {"Code": "FailedOperation.ErrorDownFile"}}, 400, "^Tencent CreateRecTask: FailedOperation.ErrorDownFile.$",
     [SUBMITTING, None]),
    ({"Error": {"Code": "InternalError.FailAccessDatabase"}}, 500,
     "^Tencent CreateRecTask: InternalError.FailAccessDatabase.$", [SUBMITTING]),
    (502, 502, "^Tencent CreateRecTask: HTTP 502$", [SUBMITTING]),
    ({"Data": {"TaskId": "42"}}, None, "^Tencent submit returned no task ID$", [SUBMITTING]),
    ({"Data": {"TaskId": True}}, None, "^Tencent submit returned no task ID$", [SUBMITTING]),
    ({"Data": {}}, None, "^Tencent submit returned no task ID$", [SUBMITTING]),
])
def test_a_definite_refusal_clears_the_saved_submission_and_an_unclear_answer_keeps_it(connect, answer, status,
                                                                                       message, saved):
    provider, store = Tencent(answer), []
    with pytest.raises(ProviderError, match=message) as error:
        connect(provider).transcribe(request(save_provider_task=store.append))
    assert (error.value.provider, error.value.status_code) == ("tencent_asr", status)
    assert "PRIVATE" not in str(error.value)
    assert provider.actions() == ["CreateRecTask"]
    assert store == saved


# --------------------------------------------------------------------------- #
# The polled task
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("poll,kind,message", [
    ({"Error": {"Code": "AuthFailure.SecretIdNotFound"}}, ProviderError,
     "^Tencent DescribeTaskStatus: AuthFailure.SecretIdNotFound. Check credentials"),
    ({"Data": {"TaskId": 42, "Status": 7}}, ProviderError, "^Tencent task 42: unexpected status$"),
    ({"Data": "done"}, ProviderError, "^Tencent DescribeTaskStatus: invalid JSON response$"),
    ({"Data": {"TaskId": 42, "Status": 3, "ErrorMsg": "PRIVATE"}}, TranscriptionError,
     "^Tencent task 42 failed; check the ASR console for details$"),
])
def test_a_refused_poll_an_unknown_status_and_a_failed_task_end_the_attempt_at_once(connect, clock, poll, kind,
                                                                                    message):
    provider = Tencent(SUBMITTED, poll)
    with pytest.raises(kind, match=message):
        connect(provider).transcribe(request())
    assert provider.actions() == ["CreateRecTask", "DescribeTaskStatus"]
    assert clock.sleeps == []


def test_polls_keep_the_interval_and_end_at_the_timeout_with_the_task_named(connect, clock):
    provider, store = Tencent(SUBMITTED, {"Data": {"TaskId": 42, "Status": 1}}), []
    with pytest.raises(TranscriptionError, match="^Tencent task 42: polling timed out. .*resumes polling the same task"):
        connect(provider, timeout=12, poll_interval=5).transcribe(request(save_provider_task=store.append))
    assert clock.sleeps == [5.0, 5.0, 2.0]
    assert provider.actions() == ["CreateRecTask"] + ["DescribeTaskStatus"] * 3
    assert store[-1] == {"task_id": 42, "submitted_at": NOW + 0.75, "staging_locator": None}


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("diarize,speakers,labels", [(True, ["SPEAKER_00", "SPEAKER_12"], ["SPEAKER_12", "SPEAKER_00", None]),
                                                     (False, None, [None, None, None])])
def test_sentences_become_segments_in_seconds_blank_ones_are_left_out_and_labels_follow_the_request(
        connect, diarize, speakers, labels):
    provider = Tencent(SUBMITTED, done(Result="raw text", AudioDuration=4.2, ResultDetail=[
        {"FinalSentence": " Good morning. ", "StartMs": 1234, "EndMs": 2950, "SpeakerId": 12},
        {"FinalSentence": "   ", "StartMs": 2950, "EndMs": 3000, "SpeakerId": 0},
        {"FinalSentence": "Hello.", "StartMs": 3000, "EndMs": 4100, "SpeakerId": 0},
        {"FinalSentence": None, "StartMs": 4100, "EndMs": 4150, "SpeakerId": 0},
        {"FinalSentence": "Who is this?", "StartMs": 4150},
    ]))
    result = connect(provider).transcribe(request(diarize=diarize))

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        (labels[0], "Good morning.", 1.234, 2.95), (labels[1], "Hello.", 3.0, 4.1),
        (labels[2], "Who is this?", 4.15, None)]
    assert (result.text, result.speakers) == ("Good morning.\nHello.\nWho is this?", speakers)
    assert (result.duration, result.provider, result.model) == (4.2, "tencent_asr", "16k_zh_en_meeting")


@pytest.mark.parametrize("detail", [None, [], [{"FinalSentence": "  ", "StartMs": 0, "EndMs": 5}]])
def test_a_result_without_spoken_sentences_is_stored_as_its_plain_text(connect, detail):
    provider = Tencent(SUBMITTED, done(Result="plain text", ResultDetail=detail))
    result = connect(provider).transcribe(request(diarize=True))
    assert (result.text, result.segments, result.speakers) == ("plain text", None, None)
