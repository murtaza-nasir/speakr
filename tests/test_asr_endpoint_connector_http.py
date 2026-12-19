"""Synchronous requests and parsed answers of the ASR endpoint connector
(src/services/transcription/connectors/asr_endpoint.py).

The connector runs against an in-process HTTP transport that records each
request and returns a prepared answer. The service here reports no jobs API
in /health, so every recording goes to POST /asr. Read here: the query
parameters and the file part of that request, the diarization default of the
connector, the request for speaker embeddings, the segments, speakers and
text built from the answer, an answer that is not JSON, the model list and
the health check.

Other files cover the jobs API (test_asr_async_jobs.py), the error text of a
refused request (test_error_body.py, test_asr_error_excerpt.py), timeouts
(test_asr_sync_failure_classification.py), an empty model name
(test_model_defaults_409.py) and the probe (test_asr_probes.py).

No network is used and no rows are written.
"""

import io

import httpx
import pytest

from src.services.transcription.base import TranscriptionRequest
from src.services.transcription.connectors import asr_endpoint as asr_module
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
from src.services.transcription.exceptions import ProviderError, TranscriptionError

AUDIO = b"RIFF-not-really-audio"
BASE_PARAMS = {"encode": "true", "task": "transcribe", "output": "json"}
NO_DIARIZATION = {"diarize": "false", "enable_diarization": "false"}
DIARIZATION = {"diarize": "true", "enable_diarization": "true"}


class Service:
    """An ASR webservice without the jobs API. ``answers`` maps a path to
    (status, body); a str body is sent as text, an exception is raised."""

    def __init__(self, **answers):
        self.answers = {"/health": (200, {"status": "healthy"}), "/asr": (200, {"text": "hello"})}
        self.answers.update({"/" + name.replace("__", "/").strip("_"): answer for name, answer in answers.items()})
        self.requests = []

    def __call__(self, request):
        request.read()
        self.requests.append(request)
        status, body = self.answers.get(request.url.path, (404, {"detail": "Not Found"}))
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    def sent(self, path):
        return [r for r in self.requests if r.url.path == path]


@pytest.fixture(autouse=True)
def _reset_shared_http_client():
    asr_module.close_shared_http_client()
    yield
    asr_module.close_shared_http_client()


@pytest.fixture
def connect(monkeypatch):
    """connect(service, **config): a connector whose HTTP clients talk to ``service``."""
    real_client = httpx.Client
    monkeypatch.delenv("ASR_ASYNC_JOBS", raising=False)

    def make(service, **config):
        def client(**kwargs):
            kwargs.pop("transport", None)
            return real_client(transport=httpx.MockTransport(service), **kwargs)

        monkeypatch.setattr(asr_module.httpx, "Client", client)
        return ASREndpointConnector({"base_url": "http://asr.test:9000/", **config})

    return make


def request(audio=AUDIO, **fields):
    return TranscriptionRequest(audio_file=io.BytesIO(audio), filename="talk.wav", mime_type="audio/wav", **fields)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("config,fields,expected", [
    ({}, {}, {**BASE_PARAMS, **NO_DIARIZATION}),
    ({}, {"language": "de", "diarize": True, "min_speakers": 2, "max_speakers": 4,
          "prompt": "A stand-up", "hotwords": "Speakr, Kubernetes", "model": "large-v3"},
     {**BASE_PARAMS, **DIARIZATION, "language": "de", "min_speakers": "2", "max_speakers": "4",
      "initial_prompt": "A stand-up", "hotwords": "Speakr, Kubernetes", "model": "large-v3"}),
    ({}, {"diarize": True, "max_speakers": 3}, {**BASE_PARAMS, **DIARIZATION, "max_speakers": "3"}),
])
def test_the_asr_request_has_the_options_as_query_parameters_and_the_file_as_audio_file(connect, config, fields,
                                                                                     expected):
    service = Service()
    connect(service, **config).transcribe(request(**fields))

    (sent,) = service.sent("/asr")
    assert (sent.method, str(sent.url.copy_with(query=None))) == ("POST", "http://asr.test:9000/asr")
    assert dict(sent.url.params) == expected
    assert b'name="audio_file"; filename="talk.wav"\r\nContent-Type: audio/wav\r\n\r\n' + AUDIO in sent.content


@pytest.mark.parametrize("default,choice,sent", [(True, None, "true"), (False, None, "false"),
                                                 (True, False, "false"), (False, True, "true")])
def test_the_diarization_default_of_the_connector_applies_only_to_a_request_without_a_choice(connect, default, choice,
                                                                                             sent):
    service = Service()
    connect(service, diarize=default).transcribe(request(diarize=choice))
    params = service.sent("/asr")[0].url.params
    assert (params["diarize"], params["enable_diarization"]) == (sent, sent)


@pytest.mark.parametrize("embeddings,diarize,asked", [(True, True, True), (True, False, False), (False, True, False)])
def test_speaker_embeddings_are_asked_for_only_with_the_setting_and_diarization(connect, embeddings, diarize, asked):
    service = Service()
    connect(service, return_speaker_embeddings=embeddings).transcribe(request(diarize=diarize))
    params = service.sent("/asr")[0].url.params
    assert (params.get("return_speaker_embeddings") == "true") is asked


# --------------------------------------------------------------------------- #
# The answer
# --------------------------------------------------------------------------- #

def test_segments_keep_their_times_and_a_segment_without_a_speaker_takes_the_one_before():
    answer = {"text": "Well. Good morning. And you? Fine.", "language": "en", "segments": [
        {"text": " Well. ", "start": 0.0, "end": 0.4},
        {"speaker": "SPEAKER_01", "text": "Good morning.", "start": 0.4, "end": 1.5},
        {"speaker": None, "text": "And you?", "start": 1.5, "end": 2.2},
        {"speaker": "SPEAKER_00", "text": "Fine."},
    ], "speaker_embeddings": {"SPEAKER_00": [0.1], "SPEAKER_01": [0.2]}}
    result = ASREndpointConnector({"base_url": "http://asr.test:9000"})._parse_response(answer)

    assert [(s.speaker, s.text, s.start_time, s.end_time) for s in result.segments] == [
        ("UNKNOWN_SPEAKER", "Well.", 0.0, 0.4), ("SPEAKER_01", "Good morning.", 0.4, 1.5),
        ("SPEAKER_01", "And you?", 1.5, 2.2), ("SPEAKER_00", "Fine.", None, None)]
    assert result.speakers == ["SPEAKER_00", "SPEAKER_01", "UNKNOWN_SPEAKER"]
    assert (result.text, result.language) == ("Well. Good morning. And you? Fine.", "en")
    assert result.speaker_embeddings == {"SPEAKER_00": [0.1], "SPEAKER_01": [0.2]}
    assert (result.provider, result.model) == ("asr_endpoint", "asr-endpoint")


@pytest.mark.parametrize("answer,text,segments", [
    ({"segments": [{"speaker": "A", "text": "Good morning."}, {"speaker": "B", "text": "Hello."}]},
     "[A]: Good morning.\n[B]: Hello.", 2),
    ({"text": None, "segments": [{"speaker": "A", "text": "Good morning."}]}, "[A]: Good morning.", 1),
    ({"text": "Only text"}, "Only text", 0),
    ({"text": "Only text", "segments": None}, "Only text", 0),
    ({"segments": []}, "", 0),
])
def test_an_answer_without_text_is_stored_as_labelled_lines_and_one_without_segments_as_its_text(connect, answer, text,
                                                                                                segments):
    result = connect(Service(asr=(200, answer))).transcribe(request())
    assert (result.text, len(result.segments), result.raw_response) == (text, segments, answer)


def test_a_200_answer_that_is_neither_json_nor_html_is_reported_as_an_invalid_response(connect):
    service = Service(asr=(200, "upstream said: ok"))
    with pytest.raises(TranscriptionError, match="ASR service returned invalid response") as error:
        connect(service).transcribe(request())
    assert "HTML" not in str(error.value)
    assert isinstance(error.value, ProviderError) and error.value.status_code == 200
    assert len(service.sent("/asr")) == 1


# --------------------------------------------------------------------------- #
# The model list and the health check
# --------------------------------------------------------------------------- #

def test_the_model_list_names_each_model_of_the_service_that_has_an_id(connect):
    service = Service(v1__models=(200, {"object": "list", "data": [
        {"id": "large-v3", "owned_by": "whisperx"}, {"id": "distil-large-v3"}, {"object": "model"}, {"id": ""}]}))
    models = connect(service).list_models()
    assert str(service.requests[-1].url) == "http://asr.test:9000/v1/models"
    assert models == [{"id": "large-v3", "label": "large-v3", "owned_by": "whisperx"},
                      {"id": "distil-large-v3", "label": "distil-large-v3", "owned_by": "unknown"}]


@pytest.mark.parametrize("answer", [(404, {"detail": "Not Found"}), (200, "<html>proxy</html>"),
                                    (200, httpx.ConnectError("refused"))])
def test_the_model_list_is_empty_when_the_service_has_none(connect, answer):
    assert connect(Service(v1__models=answer)).list_models() == []


@pytest.mark.parametrize("health,root,healthy,asked", [
    ((200, {"status": "healthy"}), (200, {}), True, ["/health"]),
    ((404, {"detail": "Not Found"}), (200, {}), True, ["/health"]),
    ((503, "starting"), (200, "ok"), True, ["/health", "/"]),
    ((200, httpx.ConnectError("refused")), (200, "ok"), True, ["/health", "/"]),
    ((502, "bad gateway"), (502, "bad gateway"), False, ["/health", "/"]),
    ((200, httpx.ConnectError("refused")), (200, httpx.ConnectTimeout("slow")), False, ["/health", "/"]),
])
def test_the_service_is_healthy_when_health_or_the_root_answers_below_500(connect, health, root, healthy, asked):
    service = Service(health=health, _=root)
    assert connect(service).health_check() is healthy
    assert [r.url.path for r in service.requests] == asked


# --------------------------------------------------------------------------- #
# The shared HTTP client
# --------------------------------------------------------------------------- #

def test_the_same_shared_client_is_reused_by_two_connectors_and_their_requests(monkeypatch):
    service = Service()
    real_client = httpx.Client
    created = []

    def client(**kwargs):
        kwargs.pop("transport", None)
        instance = real_client(transport=httpx.MockTransport(service), **kwargs)
        created.append(instance)
        return instance

    monkeypatch.delenv("ASR_ASYNC_JOBS", raising=False)
    monkeypatch.setattr(asr_module.httpx, "Client", client)

    first = ASREndpointConnector({"base_url": "http://asr.test:9000"})
    second = ASREndpointConnector({"base_url": "http://asr.test:9000"})
    first.transcribe(request())
    second.transcribe(request())

    assert len(created) == 1
    assert len(service.sent("/asr")) == 2
    assert first._http_client() is second._http_client() is created[0]


def test_the_shared_client_has_a_bounded_connection_pool_and_sane_defaults(monkeypatch):
    seen = {}
    real_client = httpx.Client

    def client(**kwargs):
        seen.update(kwargs)
        kwargs.pop("transport", None)
        return real_client(transport=httpx.MockTransport(Service()), **kwargs)

    monkeypatch.setattr(asr_module.httpx, "Client", client)
    shared = asr_module._get_shared_http_client()

    limits = seen["limits"]
    assert limits.max_connections == asr_module.HTTP_CLIENT_MAX_CONNECTIONS
    assert limits.max_keepalive_connections == asr_module.HTTP_CLIENT_MAX_KEEPALIVE_CONNECTIONS
    assert 0 < limits.max_keepalive_connections <= limits.max_connections <= 100
    timeout = seen["timeout"]
    assert timeout.connect == timeout.read == timeout.write == timeout.pool == (
        asr_module.HTTP_CLIENT_DEFAULT_TIMEOUT_SECONDS)
    assert seen["verify"] is True
    assert shared is asr_module._get_shared_http_client()


def test_closing_the_shared_client_is_safe_to_repeat(connect):
    service = Service()
    connect(service).transcribe(request())
    client = asr_module._get_shared_http_client()
    assert not client.is_closed

    asr_module.close_shared_http_client()
    asr_module.close_shared_http_client()

    assert client.is_closed
    assert asr_module._shared_http_client is None
