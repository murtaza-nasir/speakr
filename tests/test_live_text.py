"""Live text: draft text of a recording that is still running.

The service is a fake connector; the text of a piece is what it answers.
"""

import io
import json
import struct
import threading
import wave
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.app import app, db
from src.models import LiveText, LiveTextSegment, TranscriptionUsage, User
from src.services import live_text
from tests.request_body_support import make_world


def wav(seconds=2.0, rate=16000, channels=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate) * channels)
    return out.getvalue()


class Service:
    PROVIDER_NAME = "fake"
    model = "fake-1"

    def __init__(self):
        self.requests, self.error, self.during = [], None, None
        self.segments = [SimpleNamespace(text=" Hello there. ", start_time=0.5, end_time=1.5)]
        self.text = "Hello there."

    def transcribe(self, request):
        self.requests.append(request)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        return SimpleNamespace(segments=self.segments, text=self.text)


@pytest.fixture(scope="module")
def world():
    with make_world() as ids:
        yield ids


@pytest.fixture
def service(world):
    fake, values = Service(), {"enable_live_text": True, "disable_browser_recording": False}
    real = live_text.system_settings.get
    with patch.object(live_text.system_settings, "get", side_effect=lambda k: values[k] if k in values else real(k)), \
            patch("src.services.asr_config.resolve_default", return_value=(fake, None)):
        fake.settings = values
        yield fake
    with app.app_context():
        for live in LiveText.query.all():
            db.session.delete(live)
        # PostgreSQL refuses to delete the users of `world` while they have usage.
        TranscriptionUsage.query.filter(TranscriptionUsage.user_id.in_([world['owner'], world['admin']])).delete()
        db.session.commit()


def client_of(world, who="owner"):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(world[who])
        session["_fresh"] = True
    return client


def start(client, **body):
    answer = client.post("/live-text", json=body)
    assert answer.status_code == 201, answer.data
    return answer.get_json()["id"]


def send(client, live, number=1, data=None, start_ms=0):
    return client.post(f"/live-text/{live}/pieces/{number}?start_ms={start_ms}",
                       data=wav() if data is None else data, content_type="audio/wav")


def test_a_piece_is_answered_with_its_text_at_its_place(world, service):
    client = client_of(world)
    live = start(client, language="de")
    answer = send(client, live, start_ms=60000)
    assert answer.status_code == 200
    (segment,) = answer.get_json()["segments"]
    assert (segment["text"], segment["start_time"], segment["end_time"]) == ("Hello there.", 60.5, 61.5)
    (request,) = service.requests
    assert request.live and request.diarize is False and request.language == "de"


@pytest.mark.parametrize("sent, used", [("auto", None), ("", None), ("de-AT", "de"), ("en\nERROR x", None)])
def test_only_a_known_language_is_sent_to_the_service(world, service, sent, used):
    client = client_of(world)
    send(client, start(client, language=sent))
    assert service.requests[0].language == used


def test_text_without_segments_covers_the_piece(world, service):
    service.segments = []
    client = client_of(world)
    (segment,) = send(client, start(client), start_ms=1000).get_json()["segments"]
    assert (segment["start_time"], segment["end_time"]) == (1.0, 3.0)


def test_silence_adds_nothing(world, service):
    service.segments, service.text = [], ""
    client = client_of(world)
    assert send(client, start(client)).get_json() == {"segments": [], "speakers": {}}


def test_a_piece_sent_again_is_not_transcribed_again(world, service):
    client = client_of(world)
    live = start(client)
    first = send(client, live).get_json()
    assert send(client, live).get_json() == first
    assert len(service.requests) == 1


def test_a_missing_piece_does_not_stop_the_next(world, service):
    client = client_of(world)
    live = start(client)
    assert send(client, live, 1).status_code == 200
    assert send(client, live, 4).status_code == 200


@pytest.mark.parametrize("data", [b"", b"not audio", wav(rate=8000), wav(channels=2), wav(36), wav(0), wav()[:-100]],
                         ids=["empty", "text", "rate", "stereo", "long", "zero", "cut"])
def test_a_piece_that_is_not_a_short_wav_is_refused(world, service, data):
    client = client_of(world)
    assert send(client, start(client), data=data).status_code in (400, 413)
    assert service.requests == []


@pytest.mark.parametrize("query", ["", "?start_ms=-1", "?start_ms=x", "?start_ms=99999999999"])
def test_a_wrong_place_is_refused(world, service, query):
    client = client_of(world)
    answer = client.post(f"/live-text/{start(client)}/pieces/1{query}", data=wav(), content_type="audio/wav")
    assert answer.status_code == 400


def test_others_do_not_see_it(world, service):
    owner, other = client_of(world), client_of(world, "admin")
    live = start(owner)
    send(owner, live)
    assert send(other, live, 2).status_code == 404
    assert other.post(f"/live-text/{live}/end").status_code == 404
    assert other.delete(f"/live-text/{live}").status_code == 404
    token = {"Authorization": f"Bearer {world['tokens']['admin']}"}
    assert app.test_client().get(f"/api/v1/live-text/{live}", headers=token).status_code == 404
    assert app.test_client().get("/api/v1/live-text", headers=token).get_json() == {"live_texts": []}


@pytest.mark.parametrize("values", [{"enable_live_text": False}, {"disable_browser_recording": True}])
def test_off(world, service, values):
    client = client_of(world)
    live = start(client)
    service.settings.update(values)
    assert client.post("/live-text", json={}).status_code == 403
    assert send(client, live).status_code == 403
    assert client.post(f"/live-text/{live}/chat", json={"message": "What?"}).status_code == 403
    token = {"Authorization": f"Bearer {world['tokens']['owner']}"}
    assert app.test_client().get("/api/v1/live-text", headers=token).get_json() == {"live_texts": []}
    assert service.requests == []


def test_off_by_default():
    from src.utils.system_settings import SETTINGS
    assert next(s for s in SETTINGS if s.key == "enable_live_text").default is False


def test_the_number_running_is_limited(world, service):
    client = client_of(world)
    lives = [start(client) for _ in range(live_text.MAX_RUNNING_PER_USER)]
    assert client.post("/live-text", json={}).status_code == 409
    assert client.post(f"/live-text/{lives[0]}/end").status_code == 204
    start(client)


def test_a_failure_is_not_stored_and_can_be_sent_again(world, service):
    client = client_of(world)
    live = start(client)
    service.error = RuntimeError("said something private")
    answer = send(client, live)
    assert answer.status_code == 502 and answer.get_json()["code"] == "live_text_failed"
    assert b"private" not in answer.data
    service.error = None
    assert len(send(client, live).get_json()["segments"]) == 1


def test_busy_asks_to_send_the_piece_again(world, service):
    client = client_of(world)
    live = start(client)
    with patch.object(live_text, "_slots", threading.BoundedSemaphore(1)) as slots, \
            patch.object(live_text, "WAIT_FOR_SLOT_SECONDS", 0.01):
        slots.acquire()
        answer = send(client, live)
        assert answer.status_code == 503 and answer.headers["Retry-After"] == "5"
        slots.release()
        assert send(client, live).status_code == 200


def test_the_place_is_free_again_after_a_failure(world, service):
    client = client_of(world)
    live = start(client)
    service.error = RuntimeError("x")
    for _ in range(live_text.MAX_ACTIVE_PIECES + 1):
        assert send(client, live).status_code == 502


def test_the_budget_applies(world, service):
    from src.services import budget
    client = client_of(world)
    live = start(client)
    with patch.object(budget, "enforce_budget", side_effect=budget.TranscriptionBudgetExceeded.__new__(
            budget.TranscriptionBudgetExceeded)):
        answer = send(client, live)
    assert answer.status_code == 403 and answer.get_json()["code"] == "live_text_budget_used"
    assert service.requests == []


def test_a_recording_discarded_meanwhile_keeps_no_text(world, service):
    client = client_of(world)
    live = start(client)

    def discard():
        with app.app_context():
            live_text.remove(db.session.get(LiveText, live))
    service.during = discard
    assert send(client, live).status_code == 404
    with app.app_context():
        assert LiveTextSegment.query.count() == 0


def test_ended_takes_no_more_sound_and_stays_readable(world, service):
    client = client_of(world)
    live = start(client)
    send(client, live)
    assert client.post(f"/live-text/{live}/end").status_code == 204
    assert send(client, live, 2).status_code == 409
    token = {"Authorization": f"Bearer {world['tokens']['owner']}"}
    answer = app.test_client().get(f"/api/v1/live-text/{live}", headers=token).get_json()
    assert answer["ended"] is True and len(answer["segments"]) == 1


def test_the_api_gives_only_what_is_new(world, service):
    client = client_of(world)
    live = start(client)
    api, token = app.test_client(), {"Authorization": f"Bearer {world['tokens']['owner']}"}
    assert [x["id"] for x in api.get("/api/v1/live-text", headers=token).get_json()["live_texts"]] == [live]
    send(client, live, 1)
    first = api.get(f"/api/v1/live-text/{live}", headers=token).get_json()
    assert len(first["segments"]) == 1 and first["ended"] is False
    url = f"/api/v1/live-text/{live}?since={first['next_since']}"
    again = api.get(url, headers=token).get_json()
    assert again["segments"] == [] and again["next_since"] == first["next_since"]
    send(client, live, 2, start_ms=2000)
    assert [s["start_time"] for s in api.get(url, headers=token).get_json()["segments"]] == [2.5]
    for wrong in ("-1", "x", "9" * 19, "9" * 30):
        assert api.get(f"/api/v1/live-text/{live}?since={wrong}", headers=token).status_code == 400


def test_usage_is_counted(world, service):
    from src.services.transcription_tracking import transcription_tracker
    client = client_of(world)
    live = start(client)
    with patch.object(transcription_tracker, "record_usage") as usage:
        send(client, live)
    assert usage.call_args.kwargs["audio_duration_seconds"] == 2


def test_cleanup_removes_what_is_a_day_old(world, service):
    client = client_of(world)
    old, new = start(client), start(client)
    send(client, old)
    with app.app_context():
        db.session.get(LiveText, old).last_seen_at = datetime.utcnow() - timedelta(hours=25)
        db.session.commit()
        assert live_text.cleanup() == 1
        assert db.session.get(LiveText, old) is None and LiveTextSegment.query.count() == 0
        assert db.session.get(LiveText, new) is not None


def test_the_text_goes_with_the_account(world, service):
    with app.app_context():
        user = User(username="lt_gone", email="lt_gone@local.test", password="x", approved=True)
        db.session.add(user)
        db.session.commit()
        live = live_text.start(user)
        db.session.add(LiveTextSegment(live_text_id=live.id, piece=1, start_ms=0, end_ms=1, text="a"))
        db.session.commit()
        db.session.delete(user)
        db.session.commit()
        assert LiveText.query.count() == 0 and LiveTextSegment.query.count() == 0


def test_the_whisperx_connector_answers_a_piece_without_a_job():
    from src.services.transcription import TranscriptionRequest
    from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
    connector = ASREndpointConnector({"base_url": "http://asr.test:9000"})
    request = TranscriptionRequest(audio_file=io.BytesIO(wav()), filename="live.wav", live=True)
    with patch.object(connector, "_job_capabilities") as jobs, patch.object(connector, "_transcribe_sync") as sync:
        connector.transcribe(request)
    jobs.assert_not_called()
    assert sync.call_args.args[1]["word_timestamps"] is False


# --- the time limit -------------------------------------------------------------------------------

def test_a_piece_is_given_up_after_the_limit_and_the_next_one_works(world, service):
    client = client_of(world)
    live = start(client)
    release = threading.Event()
    service.during = lambda: release.wait(20)
    with patch.object(live_text, "PIECE_TIMEOUT_SECONDS", 0.2), patch.object(live_text, "_given_up", set()) as open_ones:
        answer = send(client, live)
        assert answer.status_code == 504 and answer.get_json()["code"] == "live_text_timeout"
        assert len(open_ones) == 1
        service.during = None
        assert send(client, live, 2).status_code == 200
        release.set()


class Slow:
    def is_alive(self):
        return True


def test_too_many_open_requests_are_not_joined_by_more(world, service):
    client = client_of(world)
    live = start(client)
    slow = {Slow() for _ in range(live_text.MAX_GIVEN_UP)}
    with patch.object(live_text, "_given_up", slow):
        assert send(client, live).status_code == 503
        assert service.requests == []
        next(iter(slow)).is_alive = lambda: False
        assert send(client, live).status_code == 200, "an ended request still took a place"


def test_a_polling_service_is_asked_often_and_not_for_long(world, service):
    seen = []
    service.poll_timeout, service.poll_interval = 3600.0, 10
    service.__class__ = type("Polling", (Service,), {"transcribe": lambda self, request: (
        seen.append((self.poll_timeout, self.poll_interval)), Service.transcribe(self, request))[1]})
    client = client_of(world)
    assert send(client, start(client)).status_code == 200
    assert seen == [(live_text.PIECE_TIMEOUT_SECONDS, live_text.POLL_SECONDS)]
    assert (service.poll_timeout, service.poll_interval) == (3600.0, 10), "the shared connector was changed"


# --- speakers --------------------------------------------------------------------------------------

ANN, BEN = [1.0, 0.0, 0.1, 0.0], [0.0, 1.0, 0.0, 0.1]


def heard(service, *turns):
    """The answer to the next piece: (label, embedding, start, end, text)."""
    from src.services.transcription.base import TranscriptionCapability
    service.CAPABILITIES = {TranscriptionCapability.SPEAKER_EMBEDDINGS}
    service.segments = [SimpleNamespace(speaker=label, start_time=a, end_time=b, text=text)
                        for label, _voice, a, b, text in turns]
    vectors = {label: voice for label, voice, *_ in turns}
    transcribe = Service.transcribe

    def answer(self, request):
        response = transcribe(self, request)
        response.speaker_embeddings = vectors
        return response
    service.__class__ = type("Voices", (Service,), {"transcribe": answer})


def test_a_voice_keeps_its_label_in_all_pieces(world, service):
    client = client_of(world)
    live = start(client)
    heard(service, ("SPEAKER_00", ANN, 0, 6, "One."), ("SPEAKER_01", BEN, 6, 12, "Two."))
    first = send(client, live, data=wav(13)).get_json()["segments"]
    heard(service, ("SPEAKER_00", BEN, 0, 6, "Three."), ("SPEAKER_01", ANN, 6, 12, "Four."))
    second = send(client, live, 2, data=wav(13)).get_json()["segments"]
    assert service.requests[0].diarize is True
    assert [s["speaker"] for s in first] == ["SPEAKER_00", "SPEAKER_01"]
    assert [s["speaker"] for s in second] == ["SPEAKER_01", "SPEAKER_00"]


def test_a_short_turn_gets_no_label(world, service):
    client = client_of(world)
    heard(service, ("SPEAKER_00", ANN, 0, 6, "One."), ("SPEAKER_01", BEN, 6, 7, "Yes."))
    segments = send(client, start(client), data=wav(13)).get_json()["segments"]
    assert [s["speaker"] for s in segments] == ["SPEAKER_00", None]


def test_a_service_without_voices_gives_no_labels(world, service):
    service.segments = [SimpleNamespace(speaker="SPEAKER_00", start_time=0, end_time=6, text="One.")]
    client = client_of(world)
    assert send(client, start(client), data=wav(7)).get_json()["segments"][0]["speaker"] is None
    assert service.requests[0].diarize is False


def test_names_follow_the_rule_of_finished_recordings(world, service):
    asked = []

    def names(recording, user):
        asked.append((sorted(recording.speaker_embeddings), json.loads(recording.transcription)[0]["end_time"], user.id))
        return {"SPEAKER_00": "Dana"}
    client = client_of(world)
    live = start(client)
    heard(service, ("SPEAKER_00", ANN, 0, 6, "One."))
    with patch("src.services.speaker_embedding_matcher.apply_auto_speaker_labels", side_effect=names):
        answer = send(client, live, data=wav(7)).get_json()
    assert answer["speakers"] == {"SPEAKER_00": "Dana"}
    assert asked == [(["SPEAKER_00"], 6, world["owner"])]
    token = {"Authorization": f"Bearer {world['tokens']['owner']}"}
    assert app.test_client().get(f"/api/v1/live-text/{live}", headers=token).get_json()["speakers"] == {"SPEAKER_00": "Dana"}


# --- chat ------------------------------------------------------------------------------------------

@pytest.fixture
def model():
    """The chat model: keeps the messages and answers one sentence."""
    asked = []

    def complete(messages, **options):
        asked.append((messages, options))
        return iter(())
    with patch("src.services.llm.call_chat_completion", side_effect=complete), \
            patch("src.services.llm_config.is_configured", return_value=True), \
            patch("src.services.llm.process_streaming_with_thinking",
                  side_effect=lambda *a, **k: iter(['data: {"delta": "In March."}\n\n', 'data: {"end_of_stream": true}\n\n'])):
        yield asked


def ask(client, live, **body):
    return client.post(f"/live-text/{live}/chat", json={"message": "When?", **body})


def test_the_chat_reads_the_text_so_far_and_the_notes(world, service, model):
    client = client_of(world)
    live = start(client)
    send(client, live)
    answer = ask(client, live, notes="Bring the contract",
                 message_history=[{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}])
    assert answer.status_code == 200 and b"In March." in answer.data
    (messages, options), = model
    prompt = messages[0]["content"]
    assert "Hello there." in prompt and "Bring the contract" in prompt and "still running" in prompt
    assert [m["content"] for m in messages[1:]] == ["Hi", "Hello", "When?"]
    assert options["user_id"] == world["owner"]


def test_the_chat_of_a_long_recording_keeps_the_newest_part(world, service, model):
    client = client_of(world)
    live = start(client)
    with app.app_context():
        db.session.add_all([LiveTextSegment(live_text_id=live, piece=i + 1, start_ms=i * 10000, end_ms=i * 10000 + 9000,
                                            text=f"part{i} " + "x" * 500) for i in range(100)])
        db.session.commit()
    ask(client, live).get_data()
    prompt = model[0][0][0]["content"]
    assert "part99 " in prompt and "part0 " not in prompt and "is not included" in prompt


def test_the_chat_is_for_the_owner_and_needs_text(world, service, model):
    client = client_of(world)
    live = start(client)
    assert ask(client, live).status_code == 409
    send(client, live)
    assert ask(client_of(world, "admin"), live).status_code == 404
    assert ask(client, live, message=" ").status_code == 400
    assert ask(client, live, notes=5).status_code == 400
    assert model == []


def test_the_text_of_a_chat_failure_stays_out_of_the_answer(world, service):
    client = client_of(world)
    live = start(client)
    send(client, live)
    with patch("src.services.llm_config.is_configured", return_value=True), \
            patch("src.services.llm.call_chat_completion", side_effect=RuntimeError("quoted words")):
        data = ask(client, live).data
    assert b"quoted" not in data and b"chat_error" in data


def test_only_pieces_are_free_of_the_request_limit():
    from flask import request
    from src.app import exempt_status_endpoints
    for path, free in (("/live-text/a/pieces/3", True), ("/live-text/a/chat", False), ("/live-text", False)):
        with app.test_request_context(path, method="POST"):
            assert bool(exempt_status_endpoints()) is free, request.path


# --- sound that is not what it seems, and the load of one user ----------------------------------------

def two_headers(rate=100, seconds=35):
    """A WAV file with two format headers. Python reads the second (35 s),
    ffmpeg the first (hours)."""
    def chunk(name, body):
        return name + struct.pack("<I", len(body)) + body
    first = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, rate, rate, 1, 8))
    second = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16))
    body = b"WAVE" + first + second + chunk(b"data", b"\0\0" * 16000 * seconds)
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.mark.parametrize("data, seconds", [(two_headers(), 35), (wav(2) + b"x" * 500000, 2)], ids=["headers", "trailing"])
def test_the_service_gets_only_the_sound_that_was_checked(world, service, data, seconds):
    client = client_of(world)
    assert send(client, start(client), data=data).status_code == 200
    assert service.requests[0].audio_file.getvalue() == wav(seconds)


def test_a_body_without_a_length_is_read_up_to_the_limit(world, service):
    client = client_of(world)
    live, body = start(client), io.BytesIO(wav() + b"x" * (3 * live_text.MAX_PIECE_BYTES))
    client.post(f"/live-text/{live}/pieces/1?start_ms=0", input_stream=body, content_type="audio/wav",
                headers={"Transfer-Encoding": "chunked"}, environ_overrides={"wsgi.input_terminated": True})
    assert 0 < body.tell() <= live_text.MAX_PIECE_BYTES + 65536


def test_one_piece_of_a_user_at_a_time(world, service):
    client, other = client_of(world), client_of(world, "admin")
    live, second, others = start(client), start(client), start(other)
    answers = []

    def meanwhile():
        service.during = None
        # In threads of their own: requests in one thread share the signed-in user.
        for browser, text in ((client_of(world), live), (client_of(world), second), (other, others)):
            thread = threading.Thread(target=lambda: answers.append(send(browser, text)))
            thread.start()
            thread.join()
    service.during = meanwhile
    assert send(client, live).status_code == 200
    assert [a.status_code for a in answers] == [503, 503, 200]
    assert send(client, second).status_code == 200


@pytest.mark.parametrize("error", [None, RuntimeError("x")])
def test_the_next_piece_is_accepted_after_any_result(world, service, error):
    client = client_of(world)
    live = start(client)
    service.error = error
    send(client, live)
    with app.app_context():
        assert db.session.get(LiveText, live).busy_until is None


def test_a_claim_of_a_stopped_server_ends(world, service):
    client = client_of(world)
    live = start(client)
    for minutes, status in ((1, 503), (-1, 200)):
        with app.app_context():
            db.session.get(LiveText, live).busy_until = datetime.utcnow() + timedelta(minutes=minutes)
            db.session.commit()
        assert send(client, live).status_code == status


def test_few_requests_wait_for_a_place(world, service):
    client = client_of(world)
    live = start(client)
    with patch.object(live_text, "_places", threading.BoundedSemaphore(1)) as places, \
            patch.object(live_text, "WAIT_FOR_SLOT_SECONDS", 30):
        places.acquire()
        assert send(client, live).status_code == 503
        places.release()
        assert send(client, live).status_code == 200


@pytest.mark.parametrize("length, counted", [(0.3, 1), (2.0, 2), (2.2, 3)])
def test_a_short_piece_counts_as_a_second(world, service, length, counted):
    from src.services.transcription_tracking import transcription_tracker
    client = client_of(world)
    with patch.object(transcription_tracker, "record_usage") as usage:
        send(client, start(client), data=wav(length))
    assert usage.call_args.kwargs["audio_duration_seconds"] == counted


def test_a_piece_given_up_counts_toward_the_budget(world, service):
    from src.services.transcription_tracking import transcription_tracker
    client, release = client_of(world), threading.Event()
    service.during = lambda: release.wait(20)
    with patch.object(live_text, "PIECE_TIMEOUT_SECONDS", 0.2), patch.object(live_text, "_given_up", set()), \
            patch.object(transcription_tracker, "record_usage") as usage:
        assert send(client, start(client)).status_code == 504
        release.set()
    assert usage.call_count == 1


def test_connectors_wait_no_longer_than_the_piece(world, service):
    from src.services.transcription import base
    seen = []

    class Client:
        def with_options(self, **options):
            seen.append(options)
            return self
    service.client = shared = Client()
    service.during = lambda: seen.append((base.effective_asr_timeout(1800), base.limited_timeout()["timeout"].read))
    client = client_of(world)
    assert send(client, start(client)).status_code == 200
    most = live_text.PIECE_TIMEOUT_SECONDS
    assert seen == [{"timeout": most, "max_retries": 0}, (most, most)]
    assert service.client is shared and base.limited_timeout() == {} and base.answer_limit.get() is None
