"""Malformed thinking tags keep reasoning out of the answer (#749).

The streams and the prompt-mode agent answer share one parser
(src/services/thinking_filter.py). Tags nest, a closing tag outside a block is
dropped, and a block that never closes stays thinking; a reply of reasoning
alone gives the no-answer text, never the raw reply.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app  # noqa: E402
from src.services import inquire_agent as ia  # noqa: E402
from src.services.thinking_filter import ThinkingFilter, split_thinking  # noqa: E402
from tests.inquire_agent_support import (  # noqa: E402,F401  (data, env_agent are fixtures)
    FakeLLM,
    USER_CTX,
    data,
    env_agent,
    nonstream_response,
    parse_events,
)


def _stream(chunks):
    f = ThinkingFilter()
    events = []
    for chunk in chunks:
        events += f.feed_events(chunk)
    return events + f.flush_events()


def _visible(events):
    return ''.join(text for kind, text in events if kind == 'delta')


def _thinking(events):
    return [text for kind, text in events if kind == 'thinking']


@pytest.mark.parametrize('chunks, visible, thinking', [
    # Controls: plain text and well-formed tags, also split across chunks
    (['plain ', 'answer'], 'plain answer', []),
    (['before <th', 'ink>hidden</think> answer'], 'before  answer', ['hidden']),
    (['<thinking>a</thi', 'nking>b'], 'b', ['a']),
    (['x < y and a<b'], 'x < y and a<b', []),
    # Nested: the tail after the inner close stays hidden until the outer close
    (['<think>outer<th', 'ink>INNER_MARKER</think>', 'TAIL_MARKER</think>answer'],
     'answer', ['outer' + 'INNER_MARKER' + 'TAIL_MARKER']),
    # A closing tag outside a block is dropped, also when it is split
    (['answer</thi', 'nk> more'], 'answer more', []),
    # A block that never closes is thinking
    (['<think>THINKING_ONLY_MARKER'], '', ['THINKING_ONLY_MARKER']),
    (['ok <think>REASON', 'ING'], 'ok ', ['REASONING']),
])
def test_the_stream_parser(chunks, visible, thinking):
    events = _stream(chunks)
    assert _visible(events) == visible
    assert _thinking(events) == thinking
    for kind, text in events:
        if kind == 'delta':
            assert 'think>' not in text.lower()
    # A whole reply parses the same way as its stream
    assert _visible(split_thinking(''.join(chunks))) == visible


def _prompt_answer(data, monkeypatch, reply):
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'prompt')
    fake = FakeLLM([nonstream_response(reply)])
    return parse_events(list(ia.run_inquire_agent(
        app, data['owner'], USER_CTX, 'q?', [], None, {}, llm_call=fake)))


@pytest.mark.parametrize('reply, answer, thinking', [
    ('plain answer', 'plain answer', []),
    ('<think>hidden</think>clean answer', 'clean answer', ['hidden']),
    ('<think>THINKING_ONLY_MARKER', None, ['THINKING_ONLY_MARKER']),
    ('<think>outer<think>INNER</think>TAIL_MARKER</think>answer', 'answer', ['outerINNERTAIL_MARKER']),
])
def test_the_prompt_mode_answer(data, monkeypatch, reply, answer, thinking):
    events = _prompt_answer(data, monkeypatch, reply)
    deltas = [e['delta'] for e in events if 'delta' in e]
    assert len(deltas) == 1
    if answer is None:
        assert deltas == ['I could not produce an answer. Please try rephrasing your question.']
    else:
        assert deltas == [answer]
    assert [e['thinking'] for e in events if 'thinking' in e] == thinking
    assert 'MARKER' not in json.dumps(deltas)
