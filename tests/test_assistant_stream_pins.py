"""Characterization pins for the Ambrose answer streams .

These tests pin the wire output of the answer engines, byte for byte: the LLM streaming producer, the agent's setup-failure and
fallback seams, and the two transformers' raw-payload pass-through. The
route surfaces (the Ask page route, the recording panel, the incognito
chat and API v1) are checked through parsed events in
tests/test_cov_inquire.py, tests/test_incognito_chat.py,
tests/test_api_v1_chat_inquire.py and tests/test_assistant_events.py.

_wire() joins a stream exactly as the wire carries it: a string chunk is
already wire bytes, a dict is serialized like sse() does. That keeps the
pins valid while the engines move from strings to events.
"""

import json
import os
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app  # noqa: E402
from src.services import inquire_agent as ia  # noqa: E402
from src.services.assistant_events import library_events, recording_events, sse  # noqa: E402
from src.services.llm import process_streaming_with_thinking  # noqa: E402
from tests.inquire_agent_support import USER_CTX, FakeLLM, data, env_agent  # noqa: E402,F401


def _wire(chunks):
    out = []
    for chunk in chunks:
        if isinstance(chunk, str):
            out.append(chunk if chunk.startswith('data: ') else f'data: {chunk}\n\n')
        else:
            out.append(f'data: {json.dumps(chunk)}\n\n')
    return ''.join(out)


def _chunk(content, finish=None):
    return NS(choices=[NS(delta=NS(content=content), finish_reason=finish)])


# ---------------------------------------------------------------------------
# The LLM streaming producer
# ---------------------------------------------------------------------------

def test_llm_streaming_wire_bytes_with_thinking_and_truncation():
    stream = iter([_chunk('<think>hmm</think>Ans'), _chunk('wer', 'length')])
    assert _wire(process_streaming_with_thinking(stream)) == (
        'data: {"thinking": "hmm"}\n\n'
        'data: {"delta": "Ans"}\n\n'
        'data: {"delta": "wer"}\n\n'
        'data: {"end_of_stream": true, "finish_reason": "length", "truncated": true}\n\n')


def test_llm_streaming_wire_bytes_plain():
    stream = iter([_chunk('Plain')])
    assert _wire(process_streaming_with_thinking(stream)) == (
        'data: {"delta": "Plain"}\n\n'
        'data: {"end_of_stream": true}\n\n')


# ---------------------------------------------------------------------------
# The transformers pass a raw (non-JSON) payload through unchanged
# ---------------------------------------------------------------------------

def test_library_events_passes_a_raw_payload_through():
    assert list(library_events(['[DONE]'])) == ['[DONE]']


def test_recording_events_passes_a_raw_payload_through_with_segments():
    segments = [{'index': 0, 'speaker': 'Dana', 'sentence': 'Welcome back.', 'start_time': 0.0, 'end_time': 3.0}]
    raw = ['[DONE]', {'end_of_stream': True}]
    assert list(recording_events(raw, segments)) == raw


# ---------------------------------------------------------------------------
# The agent: setup failure, and the legacy fallback before any answer
# ---------------------------------------------------------------------------

def _legacy():
    yield {'status': 'processing', 'message': 'Analyzing your query...'}
    yield {'delta': 'legacy answer'}
    yield {'end_of_stream': True}


_LEGACY_WIRE = (sse({'status': 'processing', 'message': 'Analyzing your query...'})
                + sse({'delta': 'legacy answer'})
                + sse({'end_of_stream': True}))


def test_agent_setup_failure_yields_the_error_event(data):
    with patch.object(ia, 'build_toolbox', side_effect=RuntimeError('boom')):
        gen = ia.run_inquire_agent(app, data['owner'], USER_CTX, 'What?', [], None, {})
        assert _wire(gen) == sse({'error': 'boom'})


def test_agent_setup_failure_redacts_the_echoed_question(data):
    question = 'What did the board decide about the merger?'
    with patch.object(ia, 'build_toolbox',
                      side_effect=RuntimeError(f'setup failed reading "{question}"')):
        gen = ia.run_inquire_agent(app, data['owner'], USER_CTX, question, [], None, {})
        assert _wire(gen) == sse({'error': 'setup failed reading "[content removed]"'})


def test_agent_setup_failure_runs_the_legacy_fallback_verbatim(data):
    with patch.object(ia, 'build_toolbox', side_effect=RuntimeError('boom')):
        gen = ia.run_inquire_agent(app, data['owner'], USER_CTX, 'What?', [], None, {},
                                   legacy_fallback=_legacy)
        assert _wire(gen) == _LEGACY_WIRE


def test_agent_failure_before_any_answer_runs_the_legacy_fallback_verbatim(data, env_agent):
    gen = ia.run_inquire_agent(app, data['owner'], USER_CTX, 'What?', [], None, {},
                               legacy_fallback=_legacy,
                               llm_call=FakeLLM([RuntimeError('llm down')]))
    wire = _wire(gen)
    # The context usage estimate goes out before the first model call; the
    # fallback answer then follows it verbatim.
    assert wire.startswith('data: {"context_usage": ')
    assert wire.endswith(_LEGACY_WIRE)
