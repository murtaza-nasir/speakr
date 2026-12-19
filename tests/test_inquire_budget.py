"""Native streaming inquire answers consume the user's Token usage budget.

The prompt-mode path calls the LLM without streaming, so the LLM service
records usage itself. The native path streams and consumes the chunks in
the agent (src/services/inquire_agent.py), so the agent must record the
usage reported in the stream's final chunk; otherwise streaming answers
bypass the monthly token budget checked before every call.
"""

import json
import os
import sys
from datetime import date
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models.token_usage import TokenUsage  # noqa: E402
from src.services import inquire_agent as ia  # noqa: E402
from src.services.token_tracking import token_tracker  # noqa: E402
from tests.test_inquire_agent import (  # noqa: E402,F401  (data, env_agent are fixtures)
    FakeLLM, NS, USER_CTX, data, env_agent, nonstream_response, parse_events,
    text_chunk, tool_chunk,
)


def _usage_chunk(prompt_tokens, completion_tokens):
    """The final chunk of a stream opened with stream_options include_usage:
    no choices, only usage."""
    total = prompt_tokens + completion_tokens
    return NS(choices=[], usage=NS(prompt_tokens=prompt_tokens,
                                   completion_tokens=completion_tokens,
                                   total_tokens=total))


def _run(data, fake):
    return parse_events(list(ia.run_inquire_agent(
        app, data['owner'], USER_CTX, 'what happened?', [], None, {}, llm_call=fake)))


def _usage_rows(user_id):
    return TokenUsage.query.filter_by(user_id=user_id, date=date.today(),
                                      operation_type='inquire_agent').all()


def _usage_total(user_id):
    db.session.expire_all()
    return sum(row.total_tokens or 0 for row in _usage_rows(user_id))


def _clear_usage(user_id):
    TokenUsage.query.filter_by(user_id=user_id, date=date.today(),
                               operation_type='inquire_agent').delete(synchronize_session=False)
    db.session.commit()


def test_streaming_answer_increments_usage(data, monkeypatch):
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'native')
    with app.app_context():
        _clear_usage(data['owner'])
        try:
            fake = FakeLLM([[text_chunk('The answer is ' * 30), _usage_chunk(10, 5)]])
            events = _run(data, fake)
            assert any(e.get('delta') for e in events)
            assert fake.calls[0]['stream'] is True
            assert _usage_total(data['owner']) == 15
            rows = _usage_rows(data['owner'])
            assert len(rows) == 1
            assert rows[0].prompt_tokens == 10
            assert rows[0].completion_tokens == 5
            assert rows[0].request_count == 1
        finally:
            db.session.rollback()
            _clear_usage(data['owner'])


def test_prompt_mode_still_tracks(data, monkeypatch):
    """Prompt mode is unchanged: the agent still calls without streaming, so
    the LLM service keeps recording usage there, and the agent records
    nothing itself (no double count)."""
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'prompt')
    fake = FakeLLM([nonstream_response('prompt answer')])
    with patch.object(token_tracker, 'record_usage') as record:
        events = _run(data, fake)
    assert any(e.get('delta') == 'prompt answer' for e in events)
    assert fake.calls[0]['stream'] is False
    record.assert_not_called()


def test_cached_tool_result_does_not_double_count(data, monkeypatch):
    """A duplicate tool call served from the agent's cache records no usage
    of its own: only the three LLM streams count, once each."""
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'native')
    with app.app_context():
        _clear_usage(data['owner'])
        try:
            args = json.dumps({'recording_id': data['r1'], 'limit': 5})
            fake = FakeLLM([
                [tool_chunk(0, 'c1', 'get_transcript', args), _usage_chunk(10, 5)],
                [tool_chunk(0, 'c2', 'get_transcript', args), _usage_chunk(20, 6)],
                [text_chunk('done ' * 50), _usage_chunk(30, 7)],
            ])
            events = _run(data, fake)
            summary = next(e['agent_summary'] for e in events if 'agent_summary' in e)
            assert summary['steps'] == 1  # the repeat came from the cache
            assert _usage_total(data['owner']) == 15 + 26 + 37
            rows = _usage_rows(data['owner'])
            assert len(rows) == 1
            assert rows[0].request_count == 3
            assert rows[0].prompt_tokens == 60
            assert rows[0].completion_tokens == 18
        finally:
            db.session.rollback()
            _clear_usage(data['owner'])
