"""Chat on an incognito recording (#527).

The handler passed an undefined name to build_chat_messages, so every
question returned 500. The transcript, participants and notes come from the
request, and no Recording row is written.

SHARED-DB: the user is removed afterwards.
"""

import json
import os
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, User
from src.services.assistant_events import parse_sse

app.config["WTF_CSRF_ENABLED"] = False

URL = "/api/recordings/incognito/chat"


@pytest.fixture
def client():
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        u = User(username=f"incchat_{s}", email=f"incchat_{s}@local.test", password="x")
        db.session.add(u)
        db.session.commit()
        uid = u.id
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(uid)
    yield c
    with app.app_context():
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _chunks(text):
    return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])]


def _recording_count():
    with app.app_context():
        return db.session.query(Recording).count()


def test_incognito_chat_streams_and_saves_nothing(client):
    before = _recording_count()
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True), \
         patch("src.services.llm_config.is_configured", return_value=True), \
         patch("src.services.ambrose_answer.stream.call_chat_completion", return_value=_chunks("pong")) as call:
        r = client.post(URL, json={"transcription": "The budget is 12.", "message": "What is the budget?",
                                   "message_history": [], "participants": "", "notes": ""})
        body = r.get_data(as_text=True)
    assert r.status_code == 200
    assert r.content_type.startswith("text/event-stream")
    assert "pong" in body and "data: [DONE]" in body
    messages = call.call_args.kwargs["messages"]
    system = messages[0]["content"]
    assert "The budget is 12." in system
    assert "No specific participants information provided." in system
    assert messages[-1] == {"role": "user", "content": "What is the budget?"}
    assert _recording_count() == before


def test_incognito_chat_prompt_has_participants_notes_and_history(client):
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True), \
         patch("src.services.llm_config.is_configured", return_value=True), \
         patch("src.services.ambrose_answer.stream.call_chat_completion", return_value=_chunks("ok")) as call:
        r = client.post(URL, json={"transcription": "Text.", "message": "Who spoke?",
                                   "message_history": history, "participants": "Ada, Bo",
                                   "notes": "Spell the product as Widget"})
        r.get_data()
    assert r.status_code == 200
    messages = call.call_args.kwargs["messages"]
    assert "Ada, Bo" in messages[0]["content"]
    assert "Spell the product as Widget" in messages[0]["content"]
    assert messages[1:3] == history


def test_incognito_chat_refuses_malformed_history(client):
    """A history that is not a list of messages is a 400, not silently dropped (#633)."""
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True), \
         patch("src.services.llm_config.is_configured", return_value=True), \
         patch("src.services.ambrose_answer.stream.call_chat_completion", return_value=_chunks("ok")) as call:
        r = client.post(URL, json={"transcription": "Text.", "message": "Q?", "message_history": "nope"})
    assert r.status_code == 400
    assert r.get_json()["code"] == "invalid_message_history"
    call.assert_not_called()


def test_incognito_chat_disabled_is_403(client):
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", False), \
         patch("src.services.ambrose_answer.stream.call_chat_completion") as call:
        r = client.post(URL, json={"transcription": "Text.", "message": "Q?"})
    assert r.status_code == 403
    assert r.get_json()["code"] == "incognito_disabled"
    call.assert_not_called()


@pytest.mark.parametrize("payload, code", [
    ({"message": "hi"}, "no_transcription_provided"),
    ({"transcription": "Text."}, "no_message_provided"),
    ({"transcription": ["not", "text"], "message": "hi"}, "no_transcription_provided"),
])
def test_incognito_chat_missing_fields_are_400(client, payload, code):
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True), \
         patch("src.services.llm_config.is_configured", return_value=True), \
         patch("src.services.ambrose_answer.stream.call_chat_completion") as call:
        r = client.post(URL, json=payload)
    assert r.status_code == 400
    assert r.get_json()["code"] == code
    call.assert_not_called()


def test_incognito_chat_requires_login():
    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True):
        r = app.test_client().post(URL, json={"transcription": "Text.", "message": "Q?"})
    assert r.status_code in (302, 401)


# ---------------------------------------------------------------------------
# Incognito stream contract
# ---------------------------------------------------------------------------

SEGMENTS = [
    {"speaker": "Dana", "sentence": "Welcome back.", "start_time": 0.0, "end_time": 3.0},
    {"speaker": "Omar", "sentence": "So the budget freeze applies to travel only.",
     "start_time": 754.2, "end_time": 761.0},
]


def _wire(events):
    return ''.join(f"data: {json.dumps(e) if isinstance(e, dict) else e}\n\n" for e in events)


def _long_history(count=60):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(count)]


def _reply_chunks(parts):
    return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=part), finish_reason=None)],
                            usage=None) for part in parts]


def _post_chat(client, *, transcription="The budget is 12.", chunks=None, error=None, history=None):
    def fake(*args, **kwargs):
        if error is not None:
            raise error
        return _reply_chunks(chunks or ["pong"])

    with patch("src.api.recordings.ENABLE_INCOGNITO_MODE", True), \
         patch("src.services.llm_config.is_configured", return_value=True), \
         patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        r = client.post(URL, json={"transcription": transcription, "message": "What is the budget?",
                                   "message_history": history or []})
        return r, r.get_data(as_text=True)


def test_incognito_contract_pins_citation_events_and_done_marker(client):
    marker = '[S1 "budget freeze applies to travel"]'
    _, body = _post_chat(client, transcription=json.dumps(SEGMENTS), chunks=["Travel only ", marker + "."])
    expected = [
        {"delta": "Travel only "},
        {"source": {"n": 1, "marker": marker, "segment_index": 1, "start_time": 754.2,
                    "end_time": 761.0, "speaker": "Omar",
                    "quote": "budget freeze applies to travel", "verified": True}},
        {"delta": marker + "."},
        {"end_of_stream": True},
        "[DONE]",
    ]
    assert parse_sse(body) == expected
    assert body == _wire(expected)


def test_incognito_contract_puts_the_history_notice_first(client):
    _, body = _post_chat(client, chunks=["Answer"], history=_long_history())
    expected = [
        {"agent_step": {"id": "history-trimmed", "name": "history_trimmed",
                        "tool": "history_trimmed", "icon": "fa-scissors", "status": "done",
                        "label": "Earlier messages left out (20)"}},
        {"delta": "Answer"},
        {"end_of_stream": True},
        "[DONE]",
    ]
    assert parse_sse(body) == expected
    assert body == _wire(expected)


def test_incognito_contract_pins_budget_error_without_done(client):
    from src.services.llm import TokenBudgetExceeded
    _, body = _post_chat(client, error=TokenBudgetExceeded("monthly token budget exceeded"))
    expected = [{"error": "monthly token budget exceeded", "budget_exceeded": True}]
    assert parse_sse(body) == expected
    assert body == _wire(expected)


@pytest.mark.parametrize("error, expected", [
    (RuntimeError("Connection refused"),
     {"error": "Couldn't reach the language model. Check that its service is running.",
      "code": "llm_connection_failed"}),
    (RuntimeError('provider rejected "The budget is 12."'),
     {"error": "An error occurred during chat", "code": "chat_error"}),
])
def test_incognito_contract_pins_provider_error_payloads_without_done(client, error, expected):
    _, body = _post_chat(client, error=error)
    assert parse_sse(body) == [expected]
    assert body == _wire([expected])
    assert "The budget is 12." not in body
