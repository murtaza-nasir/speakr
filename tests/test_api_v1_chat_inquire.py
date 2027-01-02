"""Chat sources and v1 Inquire (mailr spec G9), and the shared chat prompt (#412 C1).

The model is mocked: no request leaves the test.

SHARED-DB: users, tokens, shares, states and recordings are removed afterwards.
"""

import json
import os
import secrets
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, InternalShare, Recording, SharedRecordingState,
                        TranscriptChunk, User)
from src.utils.token_auth import hash_token
from tests.inquire_support import _get_chunk_pair, _llm_msg, _stream_chunks

SEGMENTS = [{"speaker": "Dana", "sentence": "Welcome back.", "start_time": 0.0, "end_time": 3.0},
            {"speaker": "Omar", "sentence": "So the budget freeze applies to travel only.", "start_time": 754.2,
             "end_time": 761.0}]


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"ch_{s}", email=f"ch_{s}@local.test", password="x")
        guest = User(username=f"chg_{s}", email=f"chg_{s}@local.test", password="x")
        db.session.add_all([owner, guest])
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Weekly sync", status="COMPLETED", original_filename="a.wav",
                        transcription=json.dumps(SEGMENTS), notes="OWNER SECRET NOTE")
        other = Recording(user_id=guest.id, title="Guest only", status="COMPLETED", original_filename="b.wav")
        db.session.add_all([rec, other])
        db.session.commit()
        db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=guest.id))
        db.session.add(SharedRecordingState(recording_id=rec.id, user_id=guest.id, personal_notes="GUEST NOTE"))
        tokens = {}
        for key, user, scopes in (("process", owner, ["read", "process"]), ("read", owner, ["read"])):
            p = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=user.id, token_hash=hash_token(p), name=key, scopes=json.dumps(scopes)))
            tokens[key] = p
        db.session.commit()
        ids = dict(owner=owner.id, guest=guest.id, rec=rec.id, other=other.id, tokens=tokens)
    yield ids
    with app.app_context():
        db.session.rollback()
        SharedRecordingState.query.filter_by(recording_id=ids["rec"]).delete()
        InternalShare.query.filter_by(recording_id=ids["rec"]).delete()
        Recording.query.filter(Recording.id.in_([ids["rec"], ids["other"]])).delete(synchronize_session=False)
        APIToken.query.filter_by(user_id=ids["owner"]).delete()
        User.query.filter(User.id.in_([ids["owner"], ids["guest"]])).delete(synchronize_session=False)
        db.session.commit()


def _completion(text):
    return MagicMock(choices=[MagicMock(message=MagicMock(content=text))])


def _chat(world, body, reply):
    seen = {}

    def fake(messages, **kw):
        seen["messages"] = messages
        return _completion(reply)

    with patch("src.services.llm_config.get_client", return_value=MagicMock()), \
            patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
        with app.test_client() as c:
            resp = c.post(f"/api/v1/recordings/{world['rec']}/chat", json=body,
                          headers={"Authorization": f"Bearer {world['tokens']['process']}"})
    return resp, seen.get("messages")


def test_with_sources_marks_segments_and_checks_quotes(world):
    reply = 'Travel only [S1 "budget freeze applies to travel"], not hiring [S1 "freeze on hiring"] [S9 "x"].'
    resp, messages = _chat(world, {"message": "What does the freeze cover?", "with_sources": True}, reply)
    assert resp.status_code == 200, resp.get_json()
    system = messages[0]["content"]
    assert "[S1 12:34 Omar] So the budget freeze applies to travel only." in system and '[S12 "exact words"]' in system
    body = resp.get_json()
    assert body["response"] == "Travel only [1], not hiring [2] [3]."
    first, invented, missing = body["sources"]
    assert (first["segment_index"], first["start_time"], first["end_time"], first["speaker"], first["verified"]) == \
        (1, 754.2, 761.0, "Omar", True)
    assert invented["verified"] is False and invented["segment_index"] == 1
    assert missing["segment_index"] is None and missing["verified"] is False


def test_without_sources_nothing_changes(world):
    resp, messages = _chat(world, {"message": "Summarise"}, "A summary [S1].")
    assert resp.get_json() == {"response": "A summary [S1].", "sources": []}
    assert "[S1 " not in messages[0]["content"]


def test_the_prompt_carries_the_notes_this_user_can_see(world):
    from src.services.recording_chat import build_chat_messages
    with app.app_context():
        rec = db.session.get(Recording, world["rec"])
        guest_prompt = build_chat_messages(rec, db.session.get(User, world["guest"]), "hi")[0][0]["content"]
        owner_prompt = build_chat_messages(rec, db.session.get(User, world["owner"]), "hi")[0][0]["content"]
    assert "GUEST NOTE" in guest_prompt and "OWNER SECRET NOTE" not in guest_prompt
    assert "OWNER SECRET NOTE" in owner_prompt


def _inquire(world, body, token="process", env="true"):
    with patch.dict(os.environ, {"ENABLE_INQUIRE_MODE": env}):
        with app.test_client() as c:
            return c.post("/api/v1/inquire", json=body, headers={"Authorization": f"Bearer {world['tokens'][token]}"})


def test_inquire_refusals(world):
    off = _inquire(world, {"question": "x"}, env="false")
    assert off.status_code == 403 and off.get_json()["code"] == "feature_disabled"
    read = _inquire(world, {"question": "x"}, token="read")
    assert read.status_code == 403 and read.get_json()["code"] == "insufficient_scope"
    assert _inquire(world, {"question": ""}).status_code == 400


@pytest.mark.parametrize("filters,code", [
    ({"date_from": "not-a-date"}, "invalid_filter_date"),
    ({"date_to": "2024-99-99"}, "invalid_filter_date"),
    ({"date_from": {"a": 1}}, "invalid_filter_date"),
    ({"recording_ids": 5}, "invalid_recording_ids_list"),
    ({"tag_ids": "x"}, "invalid_tag_ids"),
    ({"folder_ids": 3}, "invalid_ids_list"),
    ({"speakers": 7}, "invalid_speaker_names"),
])
def test_inquire_rejects_malformed_filters(world, filters, code):
    """A filter that cannot be used is a JSON 400 with its code (#627)."""
    with patch("src.services.ambrose_answer.stream.legacy_inquire_chat") as stream:
        resp = _inquire(world, {"question": "x", "filters": filters})
    assert resp.status_code == 400 and resp.is_json and resp.get_json()["code"] == code
    stream.assert_not_called()


def test_inquire_still_narrows_digit_string_recording_ids(world):
    seen = {}

    def fake_stream(context):
        seen.update(context.data)
        yield {'end_of_stream': True}

    with patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream):
        resp = _inquire(world, {"question": "x", "filters": {"recording_ids": [str(world["rec"]), world["other"]]}})
    assert resp.status_code == 200 and seen["filter_recording_ids"] == [world["rec"]]


def test_inquire_parses_agent_links_into_citations(world):
    events = [
        {"agent_step": {"id": 1, "tool": "search"}},
        {"delta": f"The freeze covers travel [Weekly sync @ 12:34](/recordings/{world['rec']}?t=754) "},
        {"delta": f"and again [Weekly sync @ 12:34](/recordings/{world['rec']}?t=754); "
                  f"see [Weekly sync](/recordings/{world['rec']}) and [Guest only](/recordings/{world['other']})."},
        {"agent_summary": {"steps": 3, "line": "3 searches"}},
        {"end_of_stream": True},
    ]

    def fake_stream(*args, **kwargs):
        assert args[6] == {"recording_ids": [world["rec"]]}          # own scope only
        for e in events:
            yield e

    with patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_stream), \
            patch("src.services.inquire_agent.agent_enabled", return_value=True):
        resp = _inquire(world, {"question": "What about the freeze?"})
    body = resp.get_json()
    assert resp.status_code == 200, body
    assert body["answer"] == "The freeze covers travel [1] and again [1]; see [2] and Guest only."
    assert [(c["n"], c["recording_id"], c["start_time"], c["url"]) for c in body["citations"]] == [
        (1, world["rec"], 754.0, f"/recordings/{world['rec']}?t=754"),
        (2, world["rec"], None, f"/recordings/{world['rec']}")]
    assert body["citations"][0]["title"] == "Weekly sync"
    assert body["mode_used"] == "agent" and body["steps"] == 3


# ---------------------------------------------------------------------------
# API v1 chat and Inquire contracts
# ---------------------------------------------------------------------------

def _wire(events):
    return ''.join(f"data: {json.dumps(e)}\n\n" for e in events)


def _long_history(count=60):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(count)]


def _chat_on(world, rec_id, body, reply):
    seen = {}

    def fake(messages, **kw):
        seen["messages"] = messages
        return _completion(reply)

    with patch("src.services.llm_config.get_client", return_value=MagicMock()), \
            patch("src.services.ambrose_answer.collect.call_chat_completion", side_effect=fake):
        with app.test_client() as c:
            resp = c.post(f"/api/v1/recordings/{rec_id}/chat", json=body,
                          headers={"Authorization": f"Bearer {world['tokens']['process']}"})
    return resp, seen.get("messages")


def test_chat_sources_contract_pins_exact_response_and_sources(world):
    reply = ('Travel only [S1 "budget freeze applies to travel"], hiring [S1 "freeze on hiring"] '
             'and missing [S9 "x"].')
    resp, _ = _chat(world, {"message": "What does the freeze cover?", "with_sources": True}, reply)
    assert resp.status_code == 200
    assert resp.get_json() == {
        "response": "Travel only [1], hiring [2] and missing [3].",
        "sources": [
            {"n": 1, "segment_index": 1, "start_time": 754.2, "end_time": 761.0,
             "speaker": "Omar", "quote": "budget freeze applies to travel", "verified": True},
            {"n": 2, "segment_index": 1, "start_time": 754.2, "end_time": 761.0,
             "speaker": "Omar", "quote": "freeze on hiring", "verified": False},
            {"n": 3, "segment_index": None, "start_time": None, "end_time": None,
             "speaker": None, "quote": "x", "verified": False},
        ],
    }


def test_chat_with_sources_on_a_plain_transcript_changes_nothing(world):
    with app.app_context():
        rec = Recording(user_id=world["owner"], title="Plain", status="COMPLETED",
                        original_filename="p.wav", transcription="Dana: we froze the travel budget.")
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id
    try:
        reply = 'Plain answer [S1 "x"].'
        resp, messages = _chat_on(world, rec_id, {"message": "Summarise", "with_sources": True}, reply)
        assert resp.status_code == 200
        assert resp.get_json() == {"response": reply, "sources": []}
        assert "[S0 " not in messages[0]["content"]
    finally:
        with app.app_context():
            db.session.rollback()
            Recording.query.filter_by(id=rec_id).delete(synchronize_session=False)
            db.session.commit()


def test_chat_without_sources_keeps_markers_and_returns_no_sources(world):
    reply = 'Cite [S1 "budget freeze applies to travel"].'
    for body in ({"message": "Summarise"}, {"message": "Summarise", "with_sources": False}):
        resp, messages = _chat(world, body, reply)
        assert resp.status_code == 200
        assert resp.get_json() == {"response": reply, "sources": []}
        assert "[S1 " not in messages[0]["content"]


def test_chat_failure_payload_is_fixed_without_repeating_the_request(world):
    with patch("src.services.llm_config.get_client", return_value=MagicMock()), \
            patch("src.services.ambrose_answer.collect.call_chat_completion",
                  side_effect=RuntimeError('provider rejected "budget freeze applies to travel" '
                                           'and "What does the freeze cover?"')):
        with app.test_client() as c:
            resp = c.post(f"/api/v1/recordings/{world['rec']}/chat",
                          json={"message": "What does the freeze cover?"},
                          headers={"Authorization": f"Bearer {world['tokens']['process']}"})
    assert resp.status_code == 500
    assert resp.get_json() == {"error": "Chat failed", "code": "chat_failed"}
    raw = resp.get_data(as_text=True)
    assert "budget freeze" not in raw and "What does the freeze cover?" not in raw


def test_inquire_streaming_pins_raw_passthrough_without_notice_or_done(world):
    events = [
        {"status": "processing", "message": "Analyzing your query..."},
        {"delta": f"The freeze covers travel [Weekly sync @ 12:34](/recordings/{world['rec']}?t=754) "},
        {"search_mode": "keyword", "degraded_reason": "embedding_api_unavailable"},
        {"agent_step": {"id": 1, "tool": "search"}},
        {"agent_summary": {"steps": 3, "line": "3 searches"}},
        {"end_of_stream": True},
    ]
    seen = {}

    def fake_stream(context):
        seen.update(context.data)
        for event in events:
            yield event

    with patch.dict(os.environ, {"ENABLE_INQUIRE_MODE": "true"}), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream):
        c = app.test_client()
        resp = c.post("/api/v1/inquire",
                      json={"question": "What about the freeze?", "stream": True, "history": _long_history()},
                      headers={"Authorization": f"Bearer {world['tokens']['process']}"})
        text = resp.get_data(as_text=True)
        resp.close()
    assert resp.status_code == 200
    assert resp.mimetype == "text/event-stream"
    assert text == _wire(events)
    assert "data: [DONE]" not in text
    assert len(seen["message_history"]) == 40


def test_inquire_streaming_passes_budget_error_without_synthetic_end(world):
    events = [
        {"delta": "partial"},
        {"error": "monthly token budget exceeded", "budget_exceeded": True},
    ]

    def fake_stream(context):
        for event in events:
            yield event

    with patch.dict(os.environ, {"ENABLE_INQUIRE_MODE": "true"}), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream):
        c = app.test_client()
        resp = c.post("/api/v1/inquire", json={"question": "x", "stream": True},
                      headers={"Authorization": f"Bearer {world['tokens']['process']}"})
        text = resp.get_data(as_text=True)
        resp.close()
    assert resp.status_code == 200
    assert text == _wire(events)
    assert "data: [DONE]" not in text and "end_of_stream" not in text


def test_inquire_non_streaming_pins_agent_result_shape(world):
    events = [
        {"agent_step": {"id": 1, "tool": "search"}},
        {"delta": f"The freeze covers travel [Weekly sync @ 12:34](/recordings/{world['rec']}?t=754) "},
        {"delta": f"and again [Weekly sync @ 12:34](/recordings/{world['rec']}?t=754); "
                  f"see [Weekly sync](/recordings/{world['rec']}) and [Guest only](/recordings/{world['other']})."},
        {"search_mode": "keyword", "degraded_reason": "embedding_api_unavailable"},
        {"agent_summary": {"steps": 3, "line": "3 searches"}},
        {"end_of_stream": True},
    ]

    def fake_agent(*args, **kwargs):
        for event in events:
            yield event

    with patch("src.services.ambrose_answer.stream.run_inquire_agent", side_effect=fake_agent), \
            patch("src.services.inquire_agent.agent_enabled", return_value=True):
        resp = _inquire(world, {"question": "What about the freeze?"})
    assert resp.status_code == 200
    assert resp.get_json() == {
        "answer": "The freeze covers travel [1] and again [1]; see [2] and Guest only.",
        "citations": [
            {"n": 1, "recording_id": world["rec"], "title": "Weekly sync", "start_time": 754.0,
             "quote": None, "url": f"/recordings/{world['rec']}?t=754"},
            {"n": 2, "recording_id": world["rec"], "title": "Weekly sync", "start_time": None,
             "quote": None, "url": f"/recordings/{world['rec']}"},
        ],
        "mode_used": "agent",
        "steps": 3,
        "usage": None,
        "search_mode": "keyword",
        "degraded_reason": "embedding_api_unavailable",
    }


def test_inquire_non_streaming_pins_rag_result_shape_without_keyword_fields(world):
    def fake_stream(context):
        yield {"delta": "Plain answer"}
        yield {"end_of_stream": True}

    with patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream), \
            patch("src.services.inquire_agent.agent_enabled", return_value=True):
        resp = _inquire(world, {"question": "x", "mode": "rag"})
    assert resp.status_code == 200
    assert resp.get_json() == {
        "answer": "Plain answer", "citations": [], "mode_used": "rag", "steps": 0, "usage": None,
    }


@pytest.mark.parametrize("body, agent_on", [
    pytest.param({"question": "What did Alice say?"}, False, id="default-auto-agent-off"),
    pytest.param({"question": "What did Alice say?", "mode": "rag"}, True, id="explicit-rag-agent-on"),
])
def test_inquire_rag_keeps_explicit_speaker_filter(world, body, agent_on):
    suffix = secrets.token_hex(4)
    alice_content = f'V1ALICE_{suffix}'
    bob_content = f'V1BOB_{suffix}'
    with app.app_context():
        alice = Recording(user_id=world['owner'], title=f'Alice call {suffix}', status='COMPLETED',
                          original_filename='a.wav', transcription='Alice transcript',
                          participants='Alice')
        bob = Recording(user_id=world['owner'], title=f'Bob call {suffix}', status='COMPLETED',
                        original_filename='b.wav', transcription='Bob transcript',
                        participants='Bob')
        db.session.add_all([alice, bob])
        db.session.flush()
        alice_chunk = TranscriptChunk(
            recording_id=alice.id, user_id=world['owner'], chunk_index=0,
            content=alice_content, start_time=0.0, end_time=3.0, speaker_name='Alice')
        bob_chunk = TranscriptChunk(
            recording_id=bob.id, user_id=world['owner'], chunk_index=0,
            content=bob_content, start_time=0.0, end_time=3.0, speaker_name='Bob')
        db.session.add_all([alice_chunk, bob_chunk])
        db.session.commit()
        alice_rec, bob_rec = alice.id, bob.id
        alice_chunk_id, bob_chunk_id = alice_chunk.id, bob_chunk.id

    search_filters = []

    def search_se(uid, queries, filters, top_k):
        search_filters.append(dict(filters) if filters else {})
        if filters and filters.get('speaker_names'):
            return [[_get_chunk_pair(alice_chunk_id, 0.9)] for _ in queries]
        return [[_get_chunk_pair(bob_chunk_id, 0.99)] for _ in queries]

    captured = {}

    def llm(messages, **kwargs):
        operation = kwargs.get('operation_type')
        if operation == 'query_routing':
            return _llm_msg('RAG')
        if operation == 'query_enrichment':
            return _llm_msg('[]')
        captured['system_prompt'] = messages[0]['content']
        if bob_content in captured['system_prompt']:
            return _stream_chunks([f"See [Bob call](/recordings/{bob_rec})."])
        return _stream_chunks([f"See [Alice call](/recordings/{alice_rec})."])

    payload = dict(body, filters={'speakers': ['Alice']})
    try:
        with patch("src.services.inquire_agent.agent_enabled", return_value=agent_on), \
                patch("src.services.llm_config.is_configured", return_value=True), \
                patch("src.services.ambrose_answer.stream.run_inquire_agent") as agent, \
                patch("src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE", True), \
                patch("src.services.ambrose_answer.legacy.semantic_search_chunks_many", side_effect=search_se), \
                patch("src.services.ambrose_answer.legacy.call_chat_completion", side_effect=llm):
            resp = _inquire(world, payload)
        assert resp.status_code == 200, resp.get_json()
        result = resp.get_json()
        agent.assert_not_called()
        assert result['mode_used'] == 'rag'
        assert search_filters
        assert all(f.get('speaker_names') == ['Alice'] for f in search_filters), search_filters
        prompt = captured['system_prompt']
        assert alice_content in prompt
        assert bob_content not in prompt and 'Bob call' not in prompt
        assert result['answer'] == 'See [1].'
        assert [citation['recording_id'] for citation in result['citations']] == [alice_rec]
    finally:
        with app.app_context():
            db.session.rollback()
            TranscriptChunk.query.filter(
                TranscriptChunk.id.in_([alice_chunk_id, bob_chunk_id])).delete(
                synchronize_session=False)
            Recording.query.filter(
                Recording.id.in_([alice_rec, bob_rec])).delete(synchronize_session=False)
            db.session.commit()


def test_inquire_non_streaming_pins_empty_scope_result(world):
    with patch("src.services.ambrose_answer.stream.legacy_inquire_chat") as stream:
        resp = _inquire(world, {"question": "x", "filters": {"recording_ids": [world["other"]]}})
    assert resp.status_code == 200
    assert resp.get_json() == {
        "answer": "There are no recordings to search with these filters.",
        "citations": [], "mode_used": "rag", "steps": 0, "usage": None,
    }
    stream.assert_not_called()


def test_inquire_non_streaming_pins_error_payload(world):
    def fake_stream(context):
        yield {"error": "Provider unavailable"}

    with patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream):
        resp = _inquire(world, {"question": "x"})
    assert resp.status_code == 502
    assert resp.get_json() == {"error": "Provider unavailable", "code": "inquire_failed"}


def test_inquire_streaming_closes_the_answer_stream_on_early_disconnect(world):
    from flask import has_app_context
    closed = []

    def fake_stream(context):
        try:
            yield {"delta": "One "}
            yield {"delta": "Two."}
        finally:
            closed.append(True)

    with patch.dict(os.environ, {"ENABLE_INQUIRE_MODE": "true"}), \
            patch("src.services.ambrose_answer.stream.legacy_inquire_chat", side_effect=fake_stream):
        client = app.test_client()
        resp = client.post("/api/v1/inquire",
                           json={"question": "What about the freeze?", "stream": True},
                           headers={"Authorization": f"Bearer {world['tokens']['process']}"})
        try:
            assert resp.status_code == 200
            stream = iter(resp.response)
            first = next(stream)
            line = first if isinstance(first, str) else first.decode()
            assert '"delta": "One "' in line
            assert has_app_context()
        finally:
            resp.close()
    assert closed == [True]
    assert not has_app_context()


def test_chat_counts_toward_the_token_budget_and_stops_when_it_is_used_up(world):
    from datetime import date
    from src.models import TokenUsage
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="Travel."))],
        usage=MagicMock(prompt_tokens=90, completion_tokens=10, total_tokens=100, cost=None))

    def ask():
        with patch("src.services.llm_config.get_client", return_value=client), \
                patch("src.services.llm_config.is_configured", return_value=True):
            return app.test_client().post(
                f"/api/v1/recordings/{world['rec']}/chat", json={"message": "What is frozen?"},
                headers={"Authorization": f"Bearer {world['tokens']['process']}"})

    with app.app_context():
        TokenUsage.query.filter_by(user_id=world["owner"]).delete()
        db.session.get(User, world["owner"]).monthly_token_budget = 100
        db.session.commit()
    try:
        assert ask().status_code == 200
        with app.app_context():
            row = TokenUsage.query.filter_by(user_id=world["owner"], date=date.today(), operation_type="chat").one()
            assert row.total_tokens == 100
        refused = ask()
        body = refused.get_json()
        assert refused.status_code == 403
        assert body["code"] == "token_budget_exceeded" and body["budget_exceeded"] is True
        assert client.chat.completions.create.call_count == 1
    finally:
        with app.app_context():
            TokenUsage.query.filter_by(user_id=world["owner"]).delete()
            db.session.get(User, world["owner"]).monthly_token_budget = None
            db.session.commit()
