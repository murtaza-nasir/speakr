"""Live text: draft text of a recording that is still running.

The service is a fake connector; the text of a piece is what it answers.
"""

import io
import threading
import wave
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.app import app, db
from src.models import LiveText, LiveTextSegment, User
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


def test_auto_language_is_left_to_the_service(world, service):
    client = client_of(world)
    send(client, start(client, language="auto"))
    assert service.requests[0].language is None


def test_text_without_segments_covers_the_piece(world, service):
    service.segments = []
    client = client_of(world)
    (segment,) = send(client, start(client), start_ms=1000).get_json()["segments"]
    assert (segment["start_time"], segment["end_time"]) == (1.0, 3.0)


def test_silence_adds_nothing(world, service):
    service.segments, service.text = [], ""
    client = client_of(world)
    assert send(client, start(client)).get_json() == {"segments": []}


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
