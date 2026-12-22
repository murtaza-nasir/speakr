"""A thinking tag in the middle of an answer counts only when it closes (#851).

At the start of a reply a tag opens a thinking block at once, and an unclosed
block is thinking to the end (#749). In the middle of a reply the text from
the tag on is held back until the closing tag arrives; when the reply ends
first, the held text comes back as visible text with the tag in place, so an
answer that names a tag in its prose is not cut. ``<think>`` and
``<thinking>`` keep the rule of #749 for an unclosed block in the middle of a
reply as well.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app  # noqa: E402
from src.services import inquire_agent as ia  # noqa: E402
from src.services.thinking_filter import ThinkingFilter, split_thinking  # noqa: E402
from src.transcription_prompts import clean_llm_response  # noqa: E402
from tests.inquire_agent_support import (  # noqa: E402,F401  (data, env_agent are fixtures)
    FakeLLM,
    USER_CTX,
    data,
    env_agent,
    parse_events,
    text_chunk,
    tool_chunk,
)

ALL_TAGS = ['think', 'thinking', 'thought', 'thoughts', 'reasoning']
# The tags the mid-reply rule returns as text when they never close.
PROSE_TAGS = ['thought', 'thoughts', 'reasoning']
LEGACY_TAGS = ['think', 'thinking']


def _run(chunks):
    f = ThinkingFilter()
    events = []
    for chunk in chunks:
        events += f.feed_events(chunk)
    events += f.flush_events()
    visible = ''.join(text for kind, text in events if kind == 'delta')
    thinking = [text for kind, text in events if kind == 'thinking']
    return visible, thinking


def _all_ways(text):
    """The reply as one feed, character by character, and split in two at
    every position."""
    yield [text]
    yield list(text)
    for i in range(1, len(text)):
        yield [text[:i], text[i:]]


def _check(text, visible, thinking):
    for chunks in _all_ways(text):
        assert _run(chunks) == (visible, thinking), chunks
    parts = split_thinking(text)
    assert ''.join(t for k, t in parts if k == 'delta') == visible
    assert [t for k, t in parts if k == 'thinking'] == thinking


# ---------------------------------------------------------------------------
# The start of a reply: unchanged
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('tag', ALL_TAGS)
@pytest.mark.parametrize('lead', ['', ' \n\t'])
def test_leading_closed_block_is_hidden(tag, lead):
    _check(f'{lead}<{tag}>secret steps</{tag}>The answer.', f'{lead}The answer.', ['secret steps'])


@pytest.mark.parametrize('tag', ALL_TAGS)
@pytest.mark.parametrize('lead', ['', '\n\n'])
def test_leading_unclosed_block_is_thinking_to_the_end(tag, lead):
    _check(f'{lead}<{tag}>secret steps that never end', lead, ['secret steps that never end'])


@pytest.mark.parametrize('tag', ALL_TAGS)
def test_two_leading_blocks_are_both_at_the_start(tag):
    # Thinking is not visible text: the second block is still at the start.
    _check(f'<think>one</think>\n<{tag}>two', '\n', ['one', 'two'])


# ---------------------------------------------------------------------------
# The middle of a reply
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('tag', PROSE_TAGS)
def test_a_tag_named_in_prose_leaves_the_answer_whole(tag):
    text = (f'Ask the model to put its steps in <{tag}> tags and the result in '
            f'<answer> tags. Then parse the answer.')
    _check(text, text, [])


@pytest.mark.parametrize('tag', PROSE_TAGS)
def test_a_tag_named_in_prose_any_case(tag):
    text = f'Write <{tag.upper()}> before the steps.'
    _check(text, text, [])


@pytest.mark.parametrize('tag', LEGACY_TAGS)
def test_unclosed_think_in_the_middle_stays_thinking(tag):
    # The rule of #749, pinned in test_thinking_tags_malformed.py.
    _check(f'ok <{tag}>REASONING', 'ok ', ['REASONING'])


@pytest.mark.parametrize('tag', ALL_TAGS)
def test_a_closed_block_in_the_middle_is_hidden(tag):
    _check(f'First part. <{tag}>check</{tag}>Second part.', 'First part. Second part.', ['check'])


def test_a_named_pair_hides_the_text_between_the_tags():
    # An opening and a closing tag named in prose form a block: the parser
    # cannot tell this from a real block in the middle of an answer. The
    # text between the two tags moves to the thinking part; the rest of the
    # answer is kept. Master did the same for <think>.
    _check('Use <reasoning>...</reasoning> tags for the steps.',
           'Use  tags for the steps.', ['...'])


@pytest.mark.parametrize('opening, closing', [
    ('thought', 'think'), ('think', 'thinking'), ('reasoning', 'thoughts'), ('thinking', 'reasoning')])
def test_a_closing_tag_of_another_name_closes_the_block(opening, closing):
    _check(f'<{opening}>steps</{closing}>answer', 'answer', ['steps'])
    _check(f'Intro. <{opening}>steps</{closing}> answer', 'Intro.  answer', ['steps'])


def test_nested_tags_in_an_unclosed_named_tag_come_back_whole():
    text = 'Intro <reasoning>a<think>b</think>c and more'
    _check(text, text, [])


def test_named_tag_then_a_real_pair_comes_back_whole():
    # The first tag never closes, so the pair after it is one level deeper.
    text = 'Put steps in <reasoning> tags, like <reasoning>step</reasoning>. Done.'
    _check(text, text, [])


def test_nested_block_in_the_middle_closes_at_the_outer_tag():
    _check('Intro <thought>outer<think>INNER</think>TAIL</thought>answer',
           'Intro answer', ['outerINNERTAIL'])


def test_a_stray_closing_tag_is_dropped():
    _check('answer</reasoning> more', 'answer more', [])
    _check('</thought>answer', 'answer', [])


def test_a_partial_tag_at_the_end_of_a_held_block_comes_back():
    text = 'Intro <reasoning>steps </reas'
    _check(text, text, [])


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------

def test_text_streams_at_once_when_no_tag_is_pending():
    f = ThinkingFilter()
    assert f.feed_events('Hello ') == [('delta', 'Hello ')]
    assert f.feed_events('world. ') == [('delta', 'world. ')]
    # A tag in the middle delays only what follows it.
    assert f.feed_events('Before <reasoning>') == [('delta', 'Before ')]
    assert f.feed_events('held text') == []
    assert f.feed_events(' more') == []
    assert f.feed_events('</reasoning>After') == [('thinking', 'held text more'), ('delta', 'After')]
    assert f.feed_events(' tail') == [('delta', ' tail')]
    assert f.flush_events() == []


def test_held_text_is_returned_once_at_the_end():
    f = ThinkingFilter()
    assert f.feed_events('Put steps in <thought> tags.') == [('delta', 'Put steps in ')]
    assert f.feed_events(' Then go on.') == []
    assert f.flush_events() == [('delta', '<thought> tags. Then go on.')]
    assert f.flush_events() == []


# ---------------------------------------------------------------------------
# Whole replies cleaned for titles, summaries and translations
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('tag', ALL_TAGS)
def test_clean_llm_response_follows_the_filter(tag):
    assert clean_llm_response(f'<{tag}>steps</{tag}>Final answer') == 'Final answer'
    assert clean_llm_response(f'<{tag}>steps that never end') == ''
    assert clean_llm_response(f'Part one. <{tag}>steps</{tag}>Part two.') == 'Part one. Part two.'


def test_clean_llm_response_nested_block():
    assert clean_llm_response('<think>a<think>b</think>TAIL</think>Final') == 'Final'


def test_clean_llm_response_keeps_the_text_after_a_named_tag():
    # The tag itself is removed by the generic tag clean-up; the text stays.
    out = clean_llm_response('The team agreed to use <reasoning> tags in every prompt.')
    assert out == 'The team agreed to use  tags in every prompt.'


# ---------------------------------------------------------------------------
# The agent: each model reply starts a new answer
# ---------------------------------------------------------------------------

def test_agent_reply_after_a_tool_call_starts_at_the_start(data, monkeypatch):
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'native')
    long_text = 'I will look at the recordings first. ' * 8  # streamed live (> 200 characters)
    fake = FakeLLM([
        [text_chunk(long_text),
         tool_chunk(0, call_id='c1', name='list_recordings', args='{}')],
        # The second reply opens with a block that never closes: thinking.
        [text_chunk('<reasoning>SECOND_REPLY_STEPS')],
        [text_chunk('unused')],
    ])
    events = parse_events(list(ia.run_inquire_agent(
        app, data['owner'], USER_CTX, 'q?', [], None, {}, llm_call=fake)))
    deltas = ''.join(e['delta'] for e in events if 'delta' in e)
    assert 'SECOND_REPLY_STEPS' not in deltas
    assert '<reasoning>' not in deltas
    assert any('SECOND_REPLY_STEPS' in e['thinking'] for e in events if 'thinking' in e)


def test_agent_text_held_before_a_tool_call_is_not_lost(data, monkeypatch):
    monkeypatch.setenv('INQUIRE_AGENT_TOOL_MODE', 'native')
    long_text = 'I will look at the recordings first. ' * 8
    fake = FakeLLM([
        [text_chunk(long_text + 'Steps go in <thought> tags. HELD_MARKER'),
         tool_chunk(0, call_id='c1', name='list_recordings', args='{}')],
        [text_chunk('The final answer.')],
    ])
    events = parse_events(list(ia.run_inquire_agent(
        app, data['owner'], USER_CTX, 'q?', [], None, {}, llm_call=fake)))
    deltas = ''.join(e['delta'] for e in events if 'delta' in e)
    assert '<thought> tags. HELD_MARKER' in deltas
    assert deltas.index('HELD_MARKER') < deltas.index('The final answer.')
