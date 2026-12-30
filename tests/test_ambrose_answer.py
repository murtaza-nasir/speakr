"""The shared Ambrose answer stream, exercised below the HTTP routes."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import has_app_context

from src.app import app, db
from src.models import Recording, User
from src.services.ambrose_answer import AnswerRequest, answer_events
from src.services.recording_chat import IncognitoTranscript

SEGMENTS = [
    {"speaker": "Dana", "sentence": "Welcome back.", "start_time": 0.0, "end_time": 3.0},
    {"speaker": "Omar", "sentence": "So the budget freeze applies to travel only.",
     "start_time": 754.2, "end_time": 761.0},
]


@pytest.fixture
def user_id():
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f"amb_{suffix}", email=f"amb_{suffix}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        uid = user.id
    yield uid
    with app.app_context():
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


@pytest.fixture
def recording_id(user_id):
    with app.app_context():
        rec = Recording(user_id=user_id, title="Weekly sync", status="COMPLETED",
                        original_filename="a.wav", participants="Dana, Omar",
                        transcription=json.dumps(SEGMENTS), summary="The budget freeze.",
                        notes="Bring the contract")
        db.session.add(rec)
        db.session.commit()
        rid = rec.id
    yield rid
    with app.app_context():
        db.session.delete(db.session.get(Recording, rid))
        db.session.commit()


def _chunk(text, finish_reason=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text),
                                                    finish_reason=finish_reason)], usage=None)


def _reply(parts, closed=None):
    def chunks():
        try:
            for part in parts:
                yield _chunk(part)
        finally:
            if closed is not None:
                closed.append(True)
    return chunks()


def _stream(user_id, *, transcription="The budget is 12.", history=None, parts=("pong",),
            error=None, closed=None, at_call=None, surface="incognito", target=None, target_id=None):
    def fake(*args, **kwargs):
        if at_call is not None:
            at_call(args, kwargs)
        if error is not None:
            raise error
        return _reply(parts, closed=closed)

    with app.test_request_context("/api/recordings/incognito/chat", method="POST"):
        user = db.session.get(User, user_id)
        if target is None and target_id is not None:
            target = db.session.get(Recording, target_id)
        if target is None:
            target = IncognitoTranscript(transcription, "", "")
        request = AnswerRequest(surface=surface, target=target, question="What is the budget?",
                                history=history, filters=None, mode=None, user=user)
        stream = answer_events(request)
    return stream, fake


def test_a_normal_finish_streams_citations_and_closes_the_context_and_stream(user_id):
    seen, closed, calls = [], [], []

    def at_call(args, kwargs):
        seen.append(has_app_context())
        calls.append((kwargs["messages"], kwargs))

    marker = '[S1 "budget freeze applies to travel"]'
    stream, fake = _stream(user_id, transcription=json.dumps(SEGMENTS),
                           parts=("Travel only ", marker + "."), closed=closed, at_call=at_call)
    assert not has_app_context()
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [
        {"delta": "Travel only "},
        {"source": {"n": 1, "marker": marker, "segment_index": 1, "start_time": 754.2,
                    "end_time": 761.0, "speaker": "Omar",
                    "quote": "budget freeze applies to travel", "verified": True}},
        {"delta": marker + "."},
        {"end_of_stream": True},
        "[DONE]",
    ]
    assert seen == [True]
    assert closed == [True]
    assert not has_app_context()
    messages, kwargs = calls[0]
    assert kwargs["temperature"] == 0.7 and kwargs["stream"] is True and kwargs["operation_type"] == "chat"
    assert messages[-1] == {"role": "user", "content": "What is the budget?"}


def test_the_history_notice_comes_first_and_the_trimmed_history_reaches_the_prompt(user_id):
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(60)]
    calls = []

    def at_call(args, kwargs):
        calls.append(kwargs["messages"])

    stream, fake = _stream(user_id, history=history, parts=("Answer",), at_call=at_call)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [
        {"agent_step": {"id": "history-trimmed", "name": "history_trimmed",
                        "tool": "history_trimmed", "icon": "fa-scissors", "status": "done",
                        "label": "Earlier messages left out (20)"}},
        {"delta": "Answer"},
        {"end_of_stream": True},
        "[DONE]",
    ]
    assert [m["content"] for m in calls[0][1:-1]] == [f"turn {i}" for i in range(20, 60)]


def test_a_budget_failure_yields_the_budget_event_without_done_and_cleans_up(user_id):
    from src.services.llm import TokenBudgetExceeded
    stream, fake = _stream(user_id, error=TokenBudgetExceeded("monthly token budget exceeded"))
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [{"error": "monthly token budget exceeded", "budget_exceeded": True}]
    assert not has_app_context()


@pytest.mark.parametrize("error, expected", [
    (RuntimeError("Connection refused"),
     {"error": "Couldn't reach the language model. Check that its service is running.",
      "code": "llm_connection_failed"}),
    (RuntimeError('provider rejected "The budget is 12."'),
     {"error": "An error occurred during chat", "code": "chat_error"}),
])
def test_provider_failures_map_to_fixed_events_without_done_and_clean_up(user_id, error, expected):
    stream, fake = _stream(user_id, error=error)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [expected]
    assert "The budget is 12." not in json.dumps(events)
    assert not has_app_context()


def test_an_error_during_the_stream_closes_the_stream_and_the_context(user_id):
    def failing_chunks():
        try:
            yield _chunk("Partial")
            raise RuntimeError("Connection refused")
        finally:
            closed.append(True)

    closed = []
    stream, _ = _stream(user_id)
    with patch("src.services.ambrose_answer.stream.call_chat_completion",
               side_effect=lambda *a, **k: failing_chunks()):
        events = list(stream)
    assert events == [
        {"delta": "Partial"},
        {"error": "Couldn't reach the language model. Check that its service is running.",
         "code": "llm_connection_failed"},
    ]
    assert closed == [True]
    assert not has_app_context()


def test_closing_the_consumer_early_closes_the_stream_and_pops_the_context(user_id):
    closed = []
    stream, fake = _stream(user_id, parts=("One ", "Two ", "Three."), closed=closed)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        assert next(stream) == {"delta": "One "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def _tracked_provider(chunks, closed):
    def stream():
        try:
            for chunk in chunks:
                yield chunk
        finally:
            closed.append(True)
    return stream()


def _exploding_chunk():
    class ExplodingChunk:
        usage = None

        @property
        def choices(self):
            raise RuntimeError("provider read failed")

    return ExplodingChunk()


def _legacy_call(router_reply, providers, held):
    def call(messages=None, **kwargs):
        operation = kwargs.get("operation_type")
        if operation == "query_routing":
            return _completion(router_reply)
        if operation == "query_enrichment":
            return _completion('["term"]')
        raw = next(providers)()
        held.append(raw)
        return raw
    return call


class _ClosableStream:
    def __init__(self, parts, closed):
        self._chunks = iter(parts)
        self._closed = closed

    def __iter__(self):
        return self

    def __next__(self):
        return _chunk(next(self._chunks))

    def close(self):
        self._closed.append(True)


def _history_notice_event():
    return {"agent_step": {"id": "history-trimmed", "name": "history_trimmed",
                           "tool": "history_trimmed", "icon": "fa-scissors", "status": "done",
                           "label": "Earlier messages left out (20)"}}


def _long_history(count=60):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(count)]


@pytest.mark.parametrize("surface", ["incognito", "live_text"])
def test_provider_setup_runs_before_the_history_notice_and_the_opened_stream_is_owned(user_id, surface):
    opened, closed = [], []

    def fake(*args, **kwargs):
        opened.append(True)
        return _ClosableStream(("Answer",), closed)

    stream, _ = _stream(user_id, surface=surface, history=_long_history())
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        try:
            event = next(stream)
        finally:
            opened_before_close = list(opened)
            closed_before_close = list(closed)
            stream.close()
    assert event == _history_notice_event()
    assert opened_before_close == [True]
    assert closed_before_close == []
    assert closed == [True]
    assert not has_app_context()


@pytest.mark.parametrize("surface", ["incognito", "live_text"])
def test_a_trimmed_history_budget_setup_failure_emits_only_the_budget_error(user_id, surface):
    from src.services.llm import TokenBudgetExceeded
    stream, fake = _stream(
        user_id, surface=surface, history=_long_history(),
        error=TokenBudgetExceeded("monthly token budget exceeded"))
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [{"error": "monthly token budget exceeded", "budget_exceeded": True}]
    assert not has_app_context()


@pytest.mark.parametrize("surface", ["incognito", "live_text"])
def test_a_trimmed_history_connection_setup_failure_emits_only_the_connection_error(user_id, surface):
    stream, fake = _stream(
        user_id, surface=surface, history=_long_history(),
        error=RuntimeError("Connection refused"))
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [{"error": "Couldn't reach the language model. Check that its service is running.",
                       "code": "llm_connection_failed"}]
    assert not has_app_context()


def test_legacy_direct_early_close_closes_the_provider_stream(user_id):
    closed, held = [], []
    providers = iter([lambda: _tracked_provider([_chunk("One "), _chunk("Two ")], closed)])
    call = _legacy_call("DIRECT", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call):
        for event in stream:
            if event.get("delta") == "One ":
                break
        assert closed == []
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def test_legacy_direct_error_closes_the_provider_stream(user_id):
    direct_closed, fallback_closed, held = [], [], []
    providers = iter([
        lambda: _tracked_provider([_exploding_chunk()], direct_closed),
        lambda: _tracked_provider([_chunk("Fallback")], fallback_closed),
    ])
    call = _legacy_call("DIRECT", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call):
        events = list(stream)
    assert any(event.get("delta") == "Fallback" for event in events)
    assert direct_closed == [True]
    assert fallback_closed == [True]
    assert not has_app_context()


def test_legacy_rag_early_close_closes_the_provider_stream(user_id):
    closed, held = [], []
    providers = iter([lambda: _tracked_provider([_chunk("One "), _chunk("Two ")], closed)])
    call = _legacy_call("RAG", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call), \
            patch("src.services.ambrose_answer.legacy.semantic_search_chunks_many", return_value=[]):
        for event in stream:
            if event.get("delta") == "One ":
                break
        assert closed == []
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def test_legacy_rag_error_closes_the_provider_stream(user_id):
    closed, held = [], []
    providers = iter([lambda: _tracked_provider([_exploding_chunk()], closed)])
    call = _legacy_call("RAG", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call), \
            patch("src.services.ambrose_answer.legacy.semantic_search_chunks_many", return_value=[]):
        events = list(stream)
    assert events[-1] == {"error": "provider read failed"}
    assert closed == [True]
    assert not has_app_context()


def test_legacy_full_transcript_early_close_closes_both_provider_streams(user_id, recording_id):
    closed, held = [], []
    providers = iter([
        lambda: _tracked_provider([_chunk(f"REQUEST_FULL_TRANSCRIPT:{recording_id}\n")], closed),
        lambda: _tracked_provider([_chunk("One "), _chunk("Two ")], closed),
    ])
    call = _legacy_call("RAG", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call), \
            patch("src.services.ambrose_answer.legacy.semantic_search_chunks_many", return_value=[]):
        for event in stream:
            if event.get("delta") == "One ":
                break
        assert closed == []
        stream.close()
    assert closed == [True, True]
    assert not has_app_context()


def test_legacy_full_transcript_error_closes_both_provider_streams(user_id, recording_id):
    closed, held = [], []
    providers = iter([
        lambda: _tracked_provider([_chunk(f"REQUEST_FULL_TRANSCRIPT:{recording_id}\n")], closed),
        lambda: _tracked_provider([_exploding_chunk()], closed),
    ])
    call = _legacy_call("RAG", providers, held)
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=call), \
            patch("src.services.ambrose_answer.legacy.semantic_search_chunks_many", return_value=[]):
        events = list(stream)
    assert events[-1] == {"error": "provider read failed"}
    assert closed == [True, True]
    assert not has_app_context()


def test_live_text_streams_with_notes_and_panel_history_and_no_done_marker(user_id):
    history = [
        {"role": "user", "content": "Earlier question"},
        {"role": "assistant", "content": 'Earlier answer [S1 "budget freeze"].',
         "sources": [{"n": 3, "segment_index": 1, "start_time": 754.2, "speaker": "Omar",
                      "quote": "budget freeze"}]},
    ]
    calls = []
    target = IncognitoTranscript(
        "The budget is 12.", notes="Bring the contract",
        about=["The recording is still running."])
    stream, fake = _stream(
        user_id, surface="live_text", target=target, history=history, parts=("Answer",),
        at_call=lambda args, kwargs: calls.append(kwargs["messages"]))
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [{"delta": "Answer"}, {"end_of_stream": True}]
    messages = calls[0]
    assert "The recording is still running." in messages[0]["content"]
    assert "Bring the contract" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "Earlier question"}
    assert messages[2] == {"role": "assistant", "content": 'Earlier answer [S1 "budget freeze"].'}
    assert messages[3]["role"] == "system"
    assert '3 = segment S1 of this recording at 12:34 (Omar) "budget freeze"' in messages[3]["content"]
    assert messages[-1] == {"role": "user", "content": "What is the budget?"}
    assert not has_app_context()


def test_live_text_provider_errors_are_fixed_and_have_no_done_marker(user_id):
    cases = [
        (RuntimeError("Connection refused"),
         {"error": "Couldn't reach the language model. Check that its service is running.",
          "code": "llm_connection_failed"}),
        (RuntimeError('provider rejected "The budget is 12."'),
         {"error": "An error occurred during chat", "code": "chat_error"}),
    ]
    for error, expected in cases:
        stream, fake = _stream(user_id, surface="live_text", error=error)
        with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
            events = list(stream)
        assert events == [expected]
        assert "The budget is 12." not in json.dumps(events)
        assert not has_app_context()


def test_live_text_early_close_closes_the_stream_and_pops_the_context(user_id):
    closed = []
    stream, fake = _stream(user_id, surface="live_text", parts=("One ", "Two "), closed=closed)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        assert next(stream) == {"delta": "One "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def test_recording_panel_streams_citations_panel_history_and_no_done_marker(user_id, recording_id):
    history = [
        {"role": "user", "content": "What did we decide?"},
        {"role": "assistant", "content": 'Earlier answer [S1 "budget freeze"].',
         "sources": [{"n": 3, "segment_index": 1, "start_time": 754.2, "speaker": "Omar",
                      "quote": "budget freeze"}]},
    ]
    seen, closed, calls = [], [], []

    def at_call(args, kwargs):
        seen.append(has_app_context())
        calls.append(kwargs)

    marker = '[S1 "budget freeze applies to travel"]'
    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=False):
        stream, fake = _stream(
            user_id, surface="recording_panel", target_id=recording_id, history=history,
            parts=("Travel only ", marker + "."), closed=closed, at_call=at_call)
    assert not has_app_context()
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [
        {"delta": "Travel only "},
        {"source": {"n": 1, "marker": marker, "segment_index": 1, "start_time": 754.2,
                    "end_time": 761.0, "speaker": "Omar",
                    "quote": "budget freeze applies to travel", "verified": True}},
        {"delta": marker + "."},
        {"end_of_stream": True},
    ]
    assert "[DONE]" not in events
    assert seen == [True]
    assert closed == [True]
    assert not has_app_context()
    kwargs = calls[0]
    messages = kwargs["messages"]
    assert kwargs["temperature"] == 0.7 and kwargs["stream"] is True
    assert kwargs["operation_type"] == "chat" and kwargs["max_tokens"] == 2000
    assert messages[1] == {"role": "user", "content": "What did we decide?"}
    assert messages[2] == {"role": "assistant", "content": 'Earlier answer [S1 "budget freeze"].'}
    assert messages[3]["role"] == "system"
    assert '3 = segment S1 of this recording at 12:34 (Omar) "budget freeze"' in messages[3]["content"]
    assert messages[-1] == {"role": "user", "content": "What is the budget?"}


def test_recording_panel_budget_failure_has_no_done_marker_and_cleans_up(user_id, recording_id):
    from src.services.llm import TokenBudgetExceeded
    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=False):
        stream, fake = _stream(
            user_id, surface="recording_panel", target_id=recording_id,
            error=TokenBudgetExceeded("monthly token budget exceeded"))
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [{"error": "monthly token budget exceeded", "budget_exceeded": True}]
    assert "[DONE]" not in events
    assert not has_app_context()


@pytest.mark.parametrize("error, expected", [
    (RuntimeError("Connection refused"),
     {"error": "Couldn't reach the language model. Check that its service is running.",
      "code": "llm_connection_failed"}),
    (RuntimeError('provider rejected "budget freeze applies to travel only" and "What is the budget?"'),
     {"error": 'provider rejected "[content removed]" and "[content removed]"'}),
])
def test_recording_panel_provider_errors_are_redacted_and_classified(user_id, recording_id, error, expected):
    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=False):
        stream, fake = _stream(
            user_id, surface="recording_panel", target_id=recording_id, error=error)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        events = list(stream)
    assert events == [expected]
    assert "[DONE]" not in events
    serialized = json.dumps(events)
    assert "budget freeze" not in serialized and "What is the budget?" not in serialized
    assert not has_app_context()


def test_recording_panel_early_close_closes_the_stream_and_pops_the_context(user_id, recording_id):
    closed = []
    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=False):
        stream, fake = _stream(
            user_id, surface="recording_panel", target_id=recording_id,
            parts=("One ", "Two ", "Three."), closed=closed)
    with patch("src.services.ambrose_answer.stream.call_chat_completion", side_effect=fake):
        assert next(stream) == {"delta": "One "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def test_recording_panel_uses_the_library_agent_and_closes_it_early(user_id, recording_id):
    seen, closed = [], []

    def fake_agent(*args, **kwargs):
        seen.append((args, kwargs))

        def events():
            try:
                yield {"delta": "Agent "}
                yield {"delta": "answer."}
            finally:
                closed.append(True)

        return events()

    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=True), \
            patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent):
        stream, _ = _stream(user_id, surface="recording_panel", target_id=recording_id)
        assert next(stream) == {"delta": "Agent "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()
    args, kwargs = seen[0]
    assert args[0] is app and args[1] == user_id
    assert args[2]["language"] == "en" and args[2]["name"]
    assert args[3:] == ("What is the budget?", [], None, {})
    assert kwargs["tool_names"] == ["search_transcripts", "search_text", "list_recordings",
                                    "find_similar_recordings", "find_people", "get_transcript",
                                    "get_recording_metadata", "get_summary", "get_notes"]
    assert kwargs["operation_type"] == "chat" and callable(kwargs["legacy_fallback"])
    assert callable(kwargs["llm_call"])
    scope = kwargs["recording_scope"]
    assert scope["recording_id"] == recording_id and scope["markers"] is True
    assert scope["cut"] is None
    assert scope["messages"][-1] == {"role": "user", "content": "What is the budget?"}


@pytest.mark.parametrize("error_text, expected", [
    ("Connection refused",
     {"error": "Couldn't reach the language model. Check that its service is running.",
      "code": "llm_connection_failed"}),
    ('provider rejected "budget freeze applies to travel only" and "What is the budget?"',
     {"error": 'provider rejected "[content removed]" and "[content removed]"'}),
])
def test_recording_panel_agent_errors_are_redacted_and_classified(
        user_id, recording_id, error_text, expected):
    closed = []

    def fake_agent(*args, **kwargs):
        def events():
            try:
                yield {"error": error_text}
            finally:
                closed.append(True)
        return events()

    with patch("src.services.ambrose_answer.stream._assistant_library_tools", return_value=True), \
            patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent):
        stream, _ = _stream(user_id, surface="recording_panel", target_id=recording_id)
        events = list(stream)
    assert events == [expected]
    assert "[DONE]" not in events
    assert "budget freeze" not in json.dumps(events) and "What is the budget?" not in json.dumps(events)
    assert closed == [True]
    assert not has_app_context()


def _ask_stream(user_id, *, question="What is the budget?", history=None, filters=None, mode=None):
    with app.test_request_context("/api/inquire/chat", method="POST"):
        user = db.session.get(User, user_id)
        request = AnswerRequest(
            surface="ask", target=None, question=question, history=history,
            filters=filters if filters is not None else {"message": question, "message_history": history or []},
            mode=mode, user=user)
        stream = answer_events(request)
    return stream


def _fake_legacy_engine(events, closed=None, push_context=False, seen=None):
    def engine(context):
        if seen is not None:
            seen.append(context)
        ctx = app.app_context() if push_context else None
        if ctx is not None:
            ctx.push()
        try:
            for event in events:
                yield event
        finally:
            if ctx is not None:
                ctx.pop()
            if closed is not None:
                closed.append(True)
    return engine


def test_ask_auto_mode_uses_the_legacy_engine_with_stage_steps_notice_and_no_done(user_id):
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(60)]
    seen, closed = [], []
    fake_events = [
        {"status": "processing", "message": "Analyzing your query..."},
        {"delta": "Answer"},
        {"end_of_stream": True},
    ]
    stream = _ask_stream(user_id, history=history)
    assert not has_app_context()
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(fake_events, closed, seen=seen)):
        events = list(stream)
    assert events == [
        {"agent_step": {"id": "history-trimmed", "name": "history_trimmed",
                        "tool": "history_trimmed", "icon": "fa-scissors", "status": "done",
                        "label": "Earlier messages left out (20)"}},
        {"status": "processing", "message": "Reading the question"},
        {"agent_step": {"id": "stage-1", "name": "processing", "tool": "processing",
                        "icon": "fa-comment-dots", "label": "Reading the question", "status": "running"}},
        {"agent_step": {"id": "stage-1", "name": "processing", "tool": "processing",
                        "icon": "fa-comment-dots", "label": "Reading the question", "status": "done"}},
        {"delta": "Answer"},
        {"end_of_stream": True},
    ]
    assert "[DONE]" not in events
    assert len(seen) == 1
    context = seen[0]
    assert context.user_id == user_id
    assert context.user_message == "What is the budget?"
    assert context.message_history == history[20:]
    assert context.filters == {}
    assert context.data["message"] == "What is the budget?"
    assert closed == [True]
    assert not has_app_context()


@pytest.mark.parametrize("mode, agent_on, uses_agent", [
    ("rag", True, False),
    ("agent", True, True),
    ("auto", False, False),
    ("auto", True, True),
])
def test_ask_selects_the_engine_from_the_mode_and_agent_setting(user_id, mode, agent_on, uses_agent):
    legacy_seen, agent_seen, closed = [], [], []
    filters = {"message": "q", "filter_tags": [3]}
    legacy_events = [{"delta": "legacy"}, {"end_of_stream": True}]

    def fake_agent(*args, **kwargs):
        agent_seen.append((args, kwargs))

        def events():
            yield {"delta": "agent"}
            yield {"end_of_stream": True}
        return events()

    with patch("src.services.inquire_agent.agent_enabled", return_value=agent_on), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(legacy_events, closed, seen=legacy_seen)), \
            patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent):
        events = list(_ask_stream(user_id, question="q", filters=filters, mode=mode))
    assert [event["delta"] for event in events if "delta" in event] == ["agent" if uses_agent else "legacy"]
    if uses_agent:
        assert not legacy_seen and len(agent_seen) == 1
        args, kwargs = agent_seen[0]
        assert args[0] is app and args[1] == user_id
        assert args[2]["language"] == "en"
        assert args[3:6] == ("q", [], None)
        assert args[6] == {"tag_ids": [3]}
        assert kwargs["tool_names"] is None and callable(kwargs["legacy_fallback"])
    else:
        assert agent_seen == [] and len(legacy_seen) == 1
        assert legacy_seen[0].filters == {"tag_ids": [3]}
    assert not has_app_context()


def test_ask_agent_fallback_runs_the_legacy_engine_inside_the_shaped_stream(user_id):
    closed = []
    legacy_events = [{"delta": "legacy fallback"}, {"end_of_stream": True}]

    def fake_agent(*args, **kwargs):
        return kwargs["legacy_fallback"]()

    with patch("src.services.inquire_agent.agent_enabled", return_value=True), \
            patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(legacy_events, closed)):
        events = list(_ask_stream(user_id))
    assert events == [{"delta": "legacy fallback"}, {"end_of_stream": True}]
    assert closed == [True]
    assert "[DONE]" not in events
    assert not has_app_context()


@pytest.mark.parametrize("engine_event, expected", [
    ({"error": "monthly token budget exceeded", "budget_exceeded": True},
     {"error": "monthly token budget exceeded", "budget_exceeded": True}),
    ({"error": 'provider rejected "What is the budget?"'},
     {"error": 'provider rejected "[content removed]"'}),
    ({"error": "Connection refused"}, {"error": "Connection refused"}),
])
def test_ask_engine_errors_keep_budget_and_redact_provider_text(user_id, engine_event, expected):
    closed = []
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine([engine_event], closed)):
        events = list(stream)
    assert events == [expected]
    assert "[DONE]" not in events
    assert "What is the budget?" not in json.dumps(events)
    assert closed == [True]
    assert not has_app_context()


def test_ask_unexpected_engine_error_is_redacted_without_done(user_id):
    def boom(context):
        raise RuntimeError('provider rejected "What is the budget?"')
        yield  # pragma: no cover

    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=boom):
        events = list(stream)
    assert events == [{"error": 'provider rejected "[content removed]"'}]
    assert "[DONE]" not in events
    assert "What is the budget?" not in json.dumps(events)
    assert not has_app_context()


def test_ask_early_close_closes_the_nested_stream_and_pops_the_context(user_id):
    closed = []
    stream = _ask_stream(user_id)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(
                      [{"delta": "One "}, {"delta": "Two "}, {"end_of_stream": True}],
                      closed, push_context=True)):
        assert next(stream) == {"delta": "One "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()


def _api_v1_request(user_id, *, question="What is the budget?", history=None, filters=None, mode=None):
    user = db.session.get(User, user_id)
    return AnswerRequest(
        surface="api_v1", target=None, question=question, history=history,
        filters=filters if filters is not None else {"message": question, "message_history": history or []},
        mode=mode, user=user)


def test_api_v1_stream_keeps_raw_events_without_notice_stage_steps_or_done(user_id):
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(60)]
    events = [
        {"status": "processing", "message": "Analyzing your query..."},
        {"delta": "Answer"},
        {"end_of_stream": True},
    ]
    seen = []
    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(user_id, history=history)
        stream = answer_events(request)
    assert not has_app_context()
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(events, seen=seen)):
        got = list(stream)
    assert got == events
    assert "[DONE]" not in got
    assert len(seen[0].message_history) == 40
    assert not has_app_context()


def test_api_v1_collect_answer_shapes_citations_and_reports_mode_steps_and_keyword_fields(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer
    other_id = recording_id + 1000
    events = [
        {"agent_step": {"id": 1, "tool": "search"}},
        {"delta": f"The freeze covers travel [Weekly sync @ 12:34](/recordings/{recording_id}?t=754) "},
        {"delta": f"and again [Weekly sync @ 12:34](/recordings/{recording_id}?t=754); "
                  f"see [Weekly sync](/recordings/{recording_id}) and [Guest only](/recordings/{other_id})."},
        {"search_mode": "keyword", "degraded_reason": "embedding_api_unavailable"},
        {"agent_summary": {"steps": 3, "line": "3 searches"}},
        {"end_of_stream": True},
    ]

    def fake_agent(*args, **kwargs):
        for event in events:
            yield event

    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(
            user_id, filters={"message": "What about the freeze?",
                              "filter_recording_ids": [recording_id]})
        with patch("src.services.inquire_agent.agent_enabled", return_value=True), \
                patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent):
            result = collect_answer(request)
    assert result == {
        "answer": "The freeze covers travel [1] and again [1]; see [2] and Guest only.",
        "citations": [
            {"n": 1, "recording_id": recording_id, "title": "Weekly sync", "start_time": 754.0,
             "quote": None, "url": f"/recordings/{recording_id}?t=754"},
            {"n": 2, "recording_id": recording_id, "title": "Weekly sync", "start_time": None,
             "quote": None, "url": f"/recordings/{recording_id}"},
        ],
        "mode_used": "agent",
        "steps": 3,
        "usage": None,
        "search_mode": "keyword",
        "degraded_reason": "embedding_api_unavailable",
    }
    assert not has_app_context()


def test_api_v1_early_close_closes_the_nested_stream_and_pops_the_context(user_id):
    closed = []
    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(user_id)
        stream = answer_events(request)
    assert not has_app_context()
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine(
                      [{"delta": "One "}, {"delta": "Two "}, {"end_of_stream": True}],
                      closed, push_context=True)):
        assert next(stream) == {"delta": "One "}
        assert has_app_context()
        stream.close()
    assert closed == [True]
    assert not has_app_context()


@pytest.mark.parametrize("engine_event, expected", [
    ({"error": "monthly token budget exceeded", "budget_exceeded": True},
     {"error": "monthly token budget exceeded", "budget_exceeded": True}),
    ({"error": 'provider rejected "What is the budget?"'},
     {"error": 'provider rejected "[content removed]"'}),
    ({"error": "Connection refused"}, {"error": "Connection refused"}),
])
def test_api_v1_engine_errors_keep_budget_and_redact_provider_text(user_id, engine_event, expected):
    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(user_id)
        stream = answer_events(request)
    with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                  side_effect=_fake_legacy_engine([engine_event])):
        events = list(stream)
    assert events == [expected]
    assert "[DONE]" not in events
    assert "What is the budget?" not in json.dumps(events)
    assert not has_app_context()


def test_api_v1_collect_answer_reports_a_provider_error_without_answer(user_id):
    from src.services.ambrose_answer import collect_answer
    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(user_id)
        with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
                patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                      side_effect=_fake_legacy_engine([{"error": "Provider unavailable"}])):
            result = collect_answer(request)
    assert result == {"error": "Provider unavailable"}
    assert not has_app_context()


def test_api_v1_collect_answer_keeps_a_partial_answer_when_an_error_follows(user_id):
    from src.services.ambrose_answer import collect_answer
    events = [{"delta": "Partial answer"}, {"error": "Provider unavailable"}]
    with app.test_request_context("/api/v1/inquire", method="POST"):
        request = _api_v1_request(user_id)
        with patch("src.services.inquire_agent.agent_enabled", return_value=False), \
                patch("src.services.ambrose_answer.stream.legacy_inquire_chat",
                      side_effect=_fake_legacy_engine(events)):
            result = collect_answer(request)
    assert result == {
        "answer": "Partial answer", "citations": [], "mode_used": "rag", "steps": 0, "usage": None,
    }
    assert not has_app_context()


def _recording_chat_request(user_id, recording_id, *, history=None, with_sources=False):
    return AnswerRequest(
        surface="api_v1_recording_chat", target=db.session.get(Recording, recording_id),
        question="What does the freeze cover?", history=history,
        with_sources=with_sources, mode=None, user=db.session.get(User, user_id))


def _completion(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


def test_api_v1_recording_chat_collect_answer_parses_sources_from_the_prompt(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer
    reply = ('Travel only [S1 "budget freeze applies to travel"], hiring [S1 "freeze on hiring"], '
             'missing [S9 "x"].')
    seen = {}

    def fake(messages, **kwargs):
        seen["messages"] = messages
        seen["kwargs"] = kwargs
        return _completion(reply)

    with app.test_request_context("/api/v1/recordings/1/chat", method="POST"):
        request = _recording_chat_request(user_id, recording_id, with_sources=True)
        with patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
            result = collect_answer(request)
    assert result == {
        "response": "Travel only [1], hiring [2], missing [3].",
        "sources": [
            {"n": 1, "segment_index": 1, "start_time": 754.2, "end_time": 761.0,
             "speaker": "Omar", "quote": "budget freeze applies to travel", "verified": True},
            {"n": 2, "segment_index": 1, "start_time": 754.2, "end_time": 761.0,
             "speaker": "Omar", "quote": "freeze on hiring", "verified": False},
            {"n": 3, "segment_index": None, "start_time": None, "end_time": None,
             "speaker": None, "quote": "x", "verified": False},
        ],
    }
    system = seen["messages"][0]["content"]
    assert "[S1 12:34 Omar] So the budget freeze applies to travel only." in system
    assert '[S12 "exact words"]' in system
    assert seen["kwargs"] == {"temperature": 0.7, "user_id": user_id, "operation_type": "chat"}


def test_api_v1_recording_chat_collect_answer_without_sources_keeps_markers(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer
    reply = 'Cite [S1 "budget freeze applies to travel"].'
    seen = {}

    def fake(messages, **kwargs):
        seen["messages"] = messages
        return _completion(reply)

    with app.test_request_context("/api/v1/recordings/1/chat", method="POST"):
        request = _recording_chat_request(user_id, recording_id)
        with patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
            result = collect_answer(request)
    assert result == {"response": reply, "sources": []}
    assert "[S1 " not in seen["messages"][0]["content"]


def test_api_v1_recording_chat_collect_answer_bounds_history_without_a_notice(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(60)]
    seen = {}

    def fake(messages, **kwargs):
        seen["messages"] = messages
        return _completion("Answer")

    with app.test_request_context("/api/v1/recordings/1/chat", method="POST"):
        request = _recording_chat_request(user_id, recording_id, history=history)
        with patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
            result = collect_answer(request)
    assert result == {"response": "Answer", "sources": []}
    assert seen["messages"][1:-1] == history[20:]
    assert seen["messages"][-1] == {"role": "user", "content": "What does the freeze cover?"}
    assert "history_trimmed" not in json.dumps(result)


def test_api_v1_recording_chat_collect_answer_failure_is_fixed_without_echo(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer

    def failing(*args, **kwargs):
        raise RuntimeError('provider rejected "budget freeze applies to travel" '
                           'and "What does the freeze cover?"')

    with app.test_request_context("/api/v1/recordings/1/chat", method="POST"):
        request = _recording_chat_request(user_id, recording_id)
        with patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=failing):
            result = collect_answer(request)
    assert result == {"error": "Chat failed", "code": "chat_failed"}
    raw = json.dumps(result)
    assert "budget freeze" not in raw and "What does the freeze cover?" not in raw


def test_api_v1_recording_chat_collect_answer_accepts_with_sources_in_filters(user_id, recording_id):
    from src.services.ambrose_answer import collect_answer
    reply = 'Travel only [S1 "budget freeze applies to travel"].'
    seen = {}

    def fake(messages, **kwargs):
        seen["messages"] = messages
        return _completion(reply)

    with app.test_request_context("/api/v1/recordings/1/chat", method="POST"):
        request = AnswerRequest(
            surface="api_v1_recording_chat", target=db.session.get(Recording, recording_id),
            question="What does the freeze cover?", filters={"with_sources": True},
            user=db.session.get(User, user_id))
        with patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
            result = collect_answer(request)
    assert result == {
        "response": "Travel only [1].",
        "sources": [
            {"n": 1, "segment_index": 1, "start_time": 754.2, "end_time": 761.0,
             "speaker": "Omar", "quote": "budget freeze applies to travel", "verified": True},
        ],
    }
    assert '[S1 12:34 Omar]' in seen["messages"][0]["content"]


def test_the_sse_adapter_closes_the_answer_iterator_on_early_close():
    from src.services.assistant_events import serialize_events
    closed = []

    def events():
        try:
            yield {"delta": "one"}
            yield "[DONE]"
        finally:
            closed.append(True)

    wire = serialize_events(events())
    assert next(wire) == 'data: {"delta": "one"}\n\n'
    wire.close()
    assert closed == [True]


def test_prestream_failures_follow_the_surface_contract_and_redact_echoes():
    from src.services.ambrose_answer.errors import failure_response
    connection = RuntimeError("Connection refused")
    assert failure_response(connection, "incognito") == (
        {"error": "Couldn't reach the language model. Check that its service is running.",
         "code": "llm_connection_failed"}, 503)
    assert failure_response(connection, "ask") == ({"error": "Connection refused"}, 500)
    assert failure_response(RuntimeError('provider rejected "The budget is 12."'), "incognito") == (
        {"error": "An error occurred during chat", "code": "chat_error"}, 500)
    target = SimpleNamespace(transcription="The budget is 12.")
    payload, status = failure_response(
        RuntimeError('provider rejected "The budget is 12." and "What is the budget?"'),
        "recording_panel", target=target, question="What is the budget?")
    assert payload == {"error": 'provider rejected "[content removed]" and "[content removed]"'}
    assert status == 500
    assert failure_response(
        RuntimeError('provider rejected "What is the budget?"'), "ask",
        question="What is the budget?") == (
        {"error": 'provider rejected "[content removed]"'}, 500)


def test_recording_panel_prestream_failure_redacts_prompt_hotwords_and_filename_stem():
    from src.services.ambrose_answer.errors import failure_response
    target = SimpleNamespace(
        transcription="The budget is 12.",
        resolved_initial_prompt="initial-prompt-secret",
        resolved_hotwords="okapi, other-hotword",
        original_filename="notes-secret.wav",
    )
    question = "What is the budget?"
    error = RuntimeError(
        'provider rejected "initial-prompt-secret" and "The budget is 12." '
        'and okapi and notes-secret and "What is the budget?"')
    payload, status = failure_response(
        error, "recording_panel", target=target, question=question)
    assert payload == {"error": (
        'provider rejected "[content removed]" and "[content removed]" '
        'and [content removed] and [content removed] and "[content removed]"')}
    assert status == 500
    assert failure_response(
        RuntimeError('provider rejected "What is the budget?"'), "ask",
        question=question) == (
        {"error": 'provider rejected "[content removed]"'}, 500)
    assert failure_response(
        RuntimeError('provider rejected "What is the budget?"'), "incognito") == (
        {"error": "An error occurred during chat", "code": "chat_error"}, 500)
