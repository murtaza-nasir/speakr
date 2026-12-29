"""The full transcript a single-shot answer asks for stays inside the filters (#742).

With the agent off, the model can answer REQUEST_FULL_TRANSCRIPT:<id> and the
transcript of that recording is sent in a second request. The id now has to
be among the recordings the request's filters allow, as in the search; an
own recording outside the active tag filter gets the access error and no
second request.
"""

import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import RecordingTag, Tag  # noqa: E402
from tests.inquire_support import (  # noqa: E402,F401  (client is a fixture)
    _get_chunk_pair,
    _llm_msg,
    _login,
    _make_chunk,
    _make_recording,
    _make_user,
    _sse_events,
    _stream_chunks,
    client,
)


def _ask_for_full_transcript(client, user_id, tag_id, requested_id, chunk_id):
    """One chat request filtered by `tag_id` whose model asks for the full
    transcript of `requested_id`; returns (events, chat calls)."""
    chat_calls = []

    def completion(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg('RAG')
        if kwargs.get('operation_type') == 'query_enrichment':
            return _llm_msg('["scope"]')
        chat_calls.append(messages)
        if len(chat_calls) == 1:
            return _stream_chunks([f'REQUEST_FULL_TRANSCRIPT:{requested_id}\n'])
        return _stream_chunks(['FINAL'])

    with _login(client, user_id), \
            patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
            patch('src.services.llm_config.is_configured', return_value=True), \
            patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
            patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
                  side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.9)]]), \
            patch('src.services.ambrose_answer.legacy.call_chat_completion', side_effect=completion), \
            patch('src.services.ambrose_answer.legacy.get_chat_config', return_value={'model_name': 'm'}):
        resp = client.post('/api/inquire/chat', json={
            'message': 'scope', 'message_history': [], 'filter_tags': [tag_id]})
        assert resp.status_code == 200
        events = _sse_events(resp)
    return events, chat_calls


@pytest.fixture
def tagged(client, monkeypatch):
    monkeypatch.setenv('ENABLE_INQUIRE_AGENT', 'false')
    user_id = _make_user()
    included = _make_recording(user_id, title='Included', transcription='INCLUDED_FULL_TEXT')
    excluded = _make_recording(user_id, title='Excluded', transcription='EXCLUDED_FULL_TEXT')
    chunk_id = _make_chunk(user_id, included, content='tagged context', chunk_index=0)
    with app.app_context():
        tag = Tag(name='Included tag', user_id=user_id)
        db.session.add(tag)
        db.session.flush()
        db.session.add(RecordingTag(recording_id=included, tag_id=tag.id, order=0))
        db.session.commit()
        tag_id = tag.id
    return {'user': user_id, 'included': included, 'excluded': excluded, 'tag': tag_id, 'chunk': chunk_id}


def test_an_own_recording_outside_the_tag_filter_is_not_sent(client, tagged):
    events, chat_calls = _ask_for_full_transcript(
        client, tagged['user'], tagged['tag'], tagged['excluded'], tagged['chunk'])
    assert len(chat_calls) == 1
    assert 'EXCLUDED_FULL_TEXT' not in str(chat_calls)
    deltas = ''.join(e.get('delta', '') for e in events)
    assert 'Unable to access full transcript' in deltas
    assert 'EXCLUDED_FULL_TEXT' not in deltas


def test_a_recording_inside_the_tag_filter_is_still_sent(client, tagged):
    events, chat_calls = _ask_for_full_transcript(
        client, tagged['user'], tagged['tag'], tagged['included'], tagged['chunk'])
    assert len(chat_calls) == 2
    assert 'INCLUDED_FULL_TEXT' in chat_calls[1][0]['content']
    assert 'FINAL' in ''.join(e.get('delta', '') for e in events)
