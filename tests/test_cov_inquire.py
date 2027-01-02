#!/usr/bin/env python3
"""
Coverage-focused tests for src/api/inquire.py (semantic search + chat-over-library).

These complement tests/test_inquire_mode.py (which covers models / imports /
reindex) by exercising the HTTP routes and the streaming RAG generator end to
end. Everything external is mocked at the inquire.py import site:
  - semantic_search_chunks  (vector similarity search)
  - call_chat_completion     (router + query enrichment LLM calls)
  - call_chat_completion    (the final answer LLM call)
  - process_streaming_with_thinking (DIRECT-path streaming)
  - client                  (OpenRouter client availability gate)

so the suite is fully offline and deterministic.

SHARED-DB NOTE: the pytest DB is shared across files. Every test creates its
own user/recording/chunk rows and scopes all assertions to those IDs; nothing
asserts on global counts or lists.
"""
import os
import sys
import json
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from src.app import app, db
from src.models import InquireSession, Recording, Tag, TranscriptChunk

app.config['WTF_CSRF_ENABLED'] = False


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #

from tests.inquire_support import _suffix, client, _login, _make_user, _make_recording, _make_chunk, _get_chunk_pair, _sse_events, _llm_msg, _by_operation, _stream_chunks, _rag_router_then, _capturing_chat_completion  # noqa: F401  (client is a fixture)
















def _search_returning(chunk_id, similarity=0.8):
    """Build a semantic_search_chunks side_effect that re-fetches the chunk inside
    whatever app context is active when the search runs, keeping it session-bound."""
    def _side_effect(*args, **kwargs):
        return [_get_chunk_pair(chunk_id, similarity)]
    return _side_effect




# --------------------------------------------------------------------------- #
# Auth: all routes require login
# --------------------------------------------------------------------------- #

def test_inquire_page_requires_login(client):
    resp = client.get('/inquire')
    assert resp.status_code in (302, 401)


@pytest.mark.parametrize("method,path,body", [
    pytest.param("POST", "/api/inquire/search", {"query": "x"}, id="search"),
    pytest.param("POST", "/api/inquire/chat", {"message": "x"}, id="chat"),
    pytest.param("GET", "/api/inquire/sessions", None, id="sessions_get"),
    pytest.param("GET", "/api/inquire/available_filters", None, id="available_filters"),
])
def test_inquire_api_requires_login(client, method, path, body):
    resp = client.open(path, method=method, json=body)
    assert resp.status_code in (302, 401)


# --------------------------------------------------------------------------- #
# /inquire page
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize('enabled, status', [(True, 200), (False, 302)],
                         ids=['enabled renders', 'disabled redirects'])
def test_inquire_page(client, enabled, status):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', enabled):
        resp = client.get('/inquire')
        assert resp.status_code == status


# --------------------------------------------------------------------------- #
# Inquire-mode disabled => 403 on the JSON APIs
# --------------------------------------------------------------------------- #

def test_sessions_get_disabled_403(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', False):
        resp = client.get('/api/inquire/sessions')
        assert resp.status_code == 403


def test_sessions_post_disabled_403(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', False):
        resp = client.post('/api/inquire/sessions', json={'session_name': 'x'})
        assert resp.status_code == 403


def test_search_disabled_403(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', False):
        resp = client.post('/api/inquire/search', json={'query': 'x'})
        assert resp.status_code == 403


def test_chat_disabled_403(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', False):
        resp = client.post('/api/inquire/chat', json={'message': 'x'})
        assert resp.status_code == 403


def test_available_filters_disabled_403(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', False):
        resp = client.get('/api/inquire/available_filters')
        assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Sessions: create + list
# --------------------------------------------------------------------------- #

def test_create_session_no_data_400(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        # Empty JSON body -> data is falsy -> 400
        resp = client.post('/api/inquire/sessions', json={})
        assert resp.status_code == 400


def test_create_session_success(client):
    user_id = _make_user()
    rid = _make_recording(user_id)
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json={
            'session_name': 'My Session',
            'filter_tags': [1, 2],
            'filter_speakers': ['Alice'],
            'filter_date_from': '2024-01-01',
            'filter_date_to': '2024-12-31',
            'filter_recording_ids': [rid],
        })
        assert resp.status_code == 201
        data = resp.get_json()
        assert data['session_name'] == 'My Session'
        assert data['filter_speakers'] == ['Alice']
        assert data['filter_recording_ids'] == [rid]
        assert data['filter_date_from'] == '2024-01-01'


@pytest.mark.parametrize('body', [
    {'filter_recording_ids': 'all'}, {'filter_recording_ids': 42}, {'filter_recording_ids': {'a': 1}},
    {'filter_recording_ids': ['1', '2']}, {'filter_recording_ids': [True]}, {'filter_tags': 'notlist'},
    {'filter_tags': ['x']}, {'filter_speakers': 42}, {'filter_speakers': ['Alice', 3]},
    {'session_name': 123}, {'session_name': {'a': 1}},
])
def test_create_session_rejects_invalid_filter_shapes(client, body):
    """A session is stored only with filters its readers can use (#629)."""
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json=body)
        assert resp.status_code == 400 and resp.is_json and resp.get_json()['code']
    with app.app_context():
        assert InquireSession.query.filter_by(user_id=user_id).all() == []


def test_create_session_rejects_inaccessible_recording_id(client):
    me = _make_user()
    other = _make_user()
    foreign = _make_recording(other)
    mine = _make_recording(me)
    with _login(client, me), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json={'filter_recording_ids': [mine, foreign]})
        assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_recording_ids'
        resp = client.post('/api/inquire/sessions', json={'filter_recording_ids': [mine]})
        assert resp.status_code == 201 and resp.get_json()['filter_recording_ids'] == [mine]


def test_create_session_name_length_boundary(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json={'session_name': 'n' * 201})
        assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_session_name'
        with app.app_context():
            assert InquireSession.query.filter_by(user_id=user_id).count() == 0
        resp = client.post('/api/inquire/sessions', json={'session_name': 'n' * 200})
        assert resp.status_code == 201 and len(resp.get_json()['session_name']) == 200


def test_search_rejects_non_integer_ids(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks') as search:
        resp = client.post('/api/inquire/search', json={'query': 'x', 'filter_recording_ids': ['1']})
        assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_recording_ids_list'
        search.assert_not_called()


def test_get_sessions_owner_scoped(client):
    """A session created by user A must not appear for user B."""
    user_a = _make_user()
    user_b = _make_user()
    with app.app_context():
        sess = InquireSession(user_id=user_a, session_name='A-only', filter_tags='[]')
        db.session.add(sess)
        db.session.commit()
        sess_id = sess.id

    with _login(client, user_a), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.get('/api/inquire/sessions')
        assert resp.status_code == 200
        ids = [s['id'] for s in resp.get_json()]
        assert sess_id in ids

    with _login(client, user_b), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.get('/api/inquire/sessions')
        assert resp.status_code == 200
        ids = [s['id'] for s in resp.get_json()]
        assert sess_id not in ids


@pytest.mark.parametrize('body,code', [
    ({'filter_date_from': 'not-a-date'}, 'invalid_filter_date'),
    ({'filter_date_to': '2024-99-99'}, 'invalid_filter_date'),
    ({'filter_date_from': {'a': 1}}, 'invalid_filter_date'),
    ({'filter_date_from': 0}, 'invalid_filter_date'),
    ({'filter_tags': 'notlist'}, 'invalid_tag_ids'),
    ({'filter_recording_ids': 'all'}, 'invalid_recording_ids_list'),
    ({'filter_speakers': 123}, 'invalid_speaker_names'),
])
def test_create_session_rejects_malformed_filters(client, body, code):
    """A filter that cannot be used is a 400 with its code, never the exception text (#627)."""
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json=dict(body, session_name='bad'))
        assert resp.status_code == 400 and resp.is_json
        assert resp.get_json()['code'] == code
    with app.app_context():
        assert InquireSession.query.filter_by(user_id=user_id).count() == 0


def test_create_session_takes_a_single_speaker_name(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/sessions', json={'filter_speakers': 'Alice', 'filter_date_from': None})
        assert resp.status_code == 201
        assert resp.get_json()['filter_speakers'] == ['Alice']


def test_create_session_internal_error_has_no_exception_text(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.InquireSession', side_effect=RuntimeError("boom")):
        resp = client.post('/api/inquire/sessions', json={'session_name': 'x'})
        assert resp.status_code == 500
        assert resp.get_json()['code'] == 'unexpected_error'
        assert 'boom' not in resp.get_data(as_text=True)


# --------------------------------------------------------------------------- #
# Search endpoint
# --------------------------------------------------------------------------- #

def test_search_no_data_400(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/search', json={})
        assert resp.status_code == 400


def test_search_no_query_400(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/search', json={'top_k': 5})
        assert resp.status_code == 400


def test_search_returns_ranked_results(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Budget Meeting")
    chunk_id = _make_chunk(user_id, rec_id, content="We discussed the budget.",
                           speaker_name="Alice")

    def fake_search(uid, query, filters, top_k):
        assert uid == user_id
        return [_get_chunk_pair(chunk_id, 0.87)]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', side_effect=fake_search):
        resp = client.post('/api/inquire/search', json={'query': 'budget'})
        assert resp.status_code == 200
        results = resp.get_json()['results']
        assert len(results) == 1
        r = results[0]
        assert r['similarity'] == 0.87
        assert r['recording_title'] == "Budget Meeting"
        assert r['content'] == "We discussed the budget."


def test_search_empty_results(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', return_value=[]):
        resp = client.post('/api/inquire/search', json={'query': 'nothing matches'})
        assert resp.status_code == 200
        assert resp.get_json()['results'] == []


def test_search_passes_filters(client):
    """Date/tag/speaker/recording filters are parsed and forwarded to the search."""
    user_id = _make_user()
    captured = {}

    def fake_search(uid, query, filters, top_k):
        captured.update(filters)
        captured['top_k'] = top_k
        return []

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', side_effect=fake_search):
        resp = client.post('/api/inquire/search', json={
            'query': 'q',
            'filter_tags': [3],
            'filter_speakers': ['Bob'],
            'filter_recording_ids': [7],
            'filter_date_from': '2024-02-01',
            'filter_date_to': '2024-03-01',
            'top_k': 9,
        })
        assert resp.status_code == 200
    assert captured['tag_ids'] == [3]
    assert captured['speaker_names'] == ['Bob']
    assert captured['recording_ids'] == [7]
    assert str(captured['date_from']) == '2024-02-01'
    assert str(captured['date_to']) == '2024-03-01'
    assert captured['top_k'] == 9


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, uid, query, filters, top_k):
        self.calls.append(top_k)
        return []


@pytest.mark.parametrize('value', [-1, 0, 999999, 51, 'abc', 2.5, True, None])
def test_search_rejects_invalid_top_k(client, value):
    """top_k outside 1 to 50, or not an integer, is a 400 before any search (#628)."""
    user_id = _make_user()
    recorder = _Recorder()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', recorder):
        resp = client.post('/api/inquire/search', json={'query': 'x', 'top_k': value})
        assert resp.status_code == 400 and resp.is_json
        assert resp.get_json()['code'] in ('invalid_top_k', 'invalid_integer_value')
    assert recorder.calls == []


def test_search_top_k_range_edges(client):
    user_id = _make_user()
    recorder = _Recorder()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', recorder):
        assert client.post('/api/inquire/search', json={'query': 'x', 'top_k': 1}).status_code == 200
        assert client.post('/api/inquire/search', json={'query': 'x', 'top_k': 50}).status_code == 200
        resp = client.post('/api/inquire/search', json={'query': 'x', 'top_k': 51})
        assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_top_k'
    assert recorder.calls == [1, 50]


def test_search_top_k_default_is_five(client):
    user_id = _make_user()
    recorder = _Recorder()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', recorder):
        assert client.post('/api/inquire/search', json={'query': 'x'}).status_code == 200
    assert recorder.calls == [5]


@pytest.mark.parametrize('value', [0, -1, True, '3'])
def test_search_services_refuse_a_bad_top_k(value):
    """The service never reads a negative index as 'all but the last' (#628)."""
    from src.services.embeddings import basic_text_search_chunks, semantic_search_chunks
    with app.app_context():
        for search in (semantic_search_chunks, basic_text_search_chunks):
            with pytest.raises(ValueError):
                search(1, 'x', None, value)


def test_search_with_meeting_date_in_result(client):
    from datetime import datetime
    user_id = _make_user()
    rec_id = _make_recording(user_id, meeting_date=datetime(2024, 5, 1))
    chunk_id = _make_chunk(user_id, rec_id)

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks',
               return_value=None) as m:
        # Pass a callable that yields a real pair within the request context.
        m.side_effect = lambda *a, **k: [_get_chunk_pair(chunk_id, 0.5)]
        resp = client.post('/api/inquire/search', json={'query': 'x'})
        assert resp.status_code == 200
        r = resp.get_json()['results'][0]
        assert r['recording_meeting_date'] is not None


@pytest.mark.parametrize('body,code', [
    ({'filter_date_from': 'not-a-date'}, 'invalid_filter_date'),
    ({'filter_date_from': {'a': 1}}, 'invalid_filter_date'),
    ({'filter_speakers': 123}, 'invalid_speaker_names'),
    ({'filter_folders': 'x'}, 'invalid_ids_list'),
    ({'filter_recording_ids': 'all'}, 'invalid_recording_ids_list'),
    ({'filter_tags': 'notlist'}, 'invalid_tag_ids'),
])
def test_search_rejects_malformed_filters(client, body, code):
    """A bad filter is refused before any search runs (#627)."""
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks') as search:
        resp = client.post('/api/inquire/search', json=dict(body, query='q'))
        assert resp.status_code == 400 and resp.is_json
        assert resp.get_json()['code'] == code
        search.assert_not_called()


def test_search_internal_error_500(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks',
               side_effect=RuntimeError("boom")):
        resp = client.post('/api/inquire/search', json={'query': 'q'})
        assert resp.status_code == 500
        assert resp.get_json()['code'] == 'unexpected_error'
        assert 'boom' not in resp.get_data(as_text=True)


# --------------------------------------------------------------------------- #
# Chat endpoint
# --------------------------------------------------------------------------- #

def test_chat_no_data_400(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/chat', json={})
        assert resp.status_code == 400


def test_chat_no_message_400(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        resp = client.post('/api/inquire/chat', json={'message_history': []})
        assert resp.status_code == 400








@pytest.mark.parametrize('body,code', [
    ({'filter_date_from': {'a': 1}}, 'invalid_filter_date'),
    ({'filter_date_to': 'garbage'}, 'invalid_filter_date'),
    ({'filter_tags': 'notlist'}, 'invalid_tag_ids'),
])
def test_chat_rejects_malformed_filters(client, body, code):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True):
        resp = client.post('/api/inquire/chat', json=dict(body, message='hi'))
        assert resp.status_code == 400 and resp.is_json
        assert resp.get_json()['code'] == code
        assert not resp.mimetype.startswith('text/event-stream')


def test_chat_direct_path(client):
    """Router returns DIRECT -> uses process_streaming_with_thinking, no search."""
    user_id = _make_user()

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               return_value=_llm_msg("DIRECT")), \
         patch('src.services.ambrose_answer.legacy.process_streaming_with_thinking',
               return_value=iter([
                   {'delta': 'Here is a formatted answer.'},
                   {'end_of_stream': True},
               ])) as pst, \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many') as search:
        resp = client.post('/api/inquire/chat', json={'message': 'format this'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        deltas = [e.get('delta') for e in events if 'delta' in e]
        assert 'Here is a formatted answer.' in deltas
        # DIRECT path must NOT run semantic search.
        search.assert_not_called()
        pst.assert_called()


def test_chat_rag_path_with_results(client):
    """Router returns RAG -> enrichment -> search -> chat_completion answer."""
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Planning Call",
                             participants="Alice, Bob")
    chunk_id = _make_chunk(user_id, rec_id, content="Alice proposed a new timeline.",
                           speaker_name="Alice")

    # call_chat_completion is used for BOTH the router and the enrichment step.
    def llm_side_effect(messages, **kwargs):
        op = kwargs.get('operation_type')
        if op == 'query_routing':
            return _llm_msg("RAG")
        # query_enrichment -> JSON array
        return _llm_msg('["timeline", "planning"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.8)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(["Alice ", "proposed ", "a timeline."])))):
        resp = client.post('/api/inquire/chat', json={'message': 'what did Alice say?'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        assert "Alice proposed a timeline." in deltas
        assert any(e.get('end_of_stream') for e in events)


def test_chat_rag_no_results(client):
    """RAG path with zero search results still streams an answer (no context)."""
    user_id = _make_user()

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["foo"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', return_value=[]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(["No relevant info found."])))):
        resp = client.post('/api/inquire/chat', json={'message': 'anything?'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        assert "No relevant info found." in deltas


def test_chat_router_failure_falls_back_to_rag(client):
    """If the router LLM raises, code falls back to RAG enrichment + search."""
    user_id = _make_user()
    rec_id = _make_recording(user_id)
    chunk_id = _make_chunk(user_id, rec_id, content="fallback content")

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            raise RuntimeError("router down")
        return _llm_msg('["term"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(["answer"])))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        assert any(e.get('delta') == 'answer' for e in events)


def test_chat_enrichment_failure_uses_original_query(client):
    """If enrichment returns non-JSON, search proceeds with the original query."""
    user_id = _make_user()
    rec_id = _make_recording(user_id)
    chunk_id = _make_chunk(user_id, rec_id)

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg("not json at all")

    search_calls = {'n': 0}

    def search_side_effect(*a, **k):
        search_calls['n'] += 1
        return [[_get_chunk_pair(chunk_id, 0.6)]]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_side_effect), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(["ok"])))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        # Enrichment failed (non-JSON) -> the code falls back to the original
        # query and still searches and answers. Assert the fallback ran (search
        # was invoked at least once) and produced the streamed answer.
        assert search_calls['n'] >= 1
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        assert 'ok' in deltas


def test_chat_thinking_tags_split_out(client):
    """<think> content is emitted as 'thinking' events, the rest as 'delta'."""
    user_id = _make_user()
    rec_id = _make_recording(user_id)
    chunk_id = _make_chunk(user_id, rec_id)

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    streamed = ["Before ", "<think>", "secret reasoning", "</think>", "After"]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(streamed)))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        thinking = [e['thinking'] for e in events if 'thinking' in e]
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        assert any('secret reasoning' in t for t in thinking)
        assert 'secret reasoning' not in deltas
        assert 'Before' in deltas and 'After' in deltas


def test_chat_full_transcript_request(client):
    """If the model emits REQUEST_FULL_TRANSCRIPT, the full transcript is fetched
    and a second completion is run via process_streaming_with_thinking."""
    user_id = _make_user()
    rec_id = _make_recording(user_id, transcription="THE FULL TRANSCRIPT BODY")
    chunk_id = _make_chunk(user_id, rec_id)

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    first_stream = _stream_chunks([f"REQUEST_FULL_TRANSCRIPT:{rec_id}\n"])

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=first_stream))), \
         patch('src.services.ambrose_answer.legacy.process_streaming_with_thinking',
               return_value=iter([
                   {'delta': 'full-transcript answer'},
               ])) as pst:
        resp = client.post('/api/inquire/chat', json={'message': 'give me everything'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        deltas = "".join(e.get('delta', '') for e in events)
        assert 'full-transcript answer' in deltas
        pst.assert_called()


def test_chat_full_transcript_request_wrong_owner(client):
    """REQUEST_FULL_TRANSCRIPT for a recording the user doesn't own -> error event."""
    owner = _make_user()
    other = _make_user()
    rec_id = _make_recording(owner, transcription="OWNED")  # belongs to `owner`
    my_rec = _make_recording(other)
    my_chunk = _make_chunk(other, my_rec)

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    first_stream = _stream_chunks([f"REQUEST_FULL_TRANSCRIPT:{rec_id}\n"])

    with _login(client, other), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(my_chunk, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=first_stream))):
        resp = client.post('/api/inquire/chat', json={'message': 'show it'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        # Should surface an access error, not the owner's transcript.
        assert any('Unable to access full transcript' in str(e.get('delta', ''))
                   for e in events)


def test_chat_generation_error_emits_error_event(client):
    """An exception inside the generator is reported as an SSE error event."""
    user_id = _make_user()

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', return_value=[]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(side_effect=RuntimeError("kaboom")))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        assert any('kaboom' in str(e.get('error', '')) for e in events)


def test_chat_token_budget_exceeded(client):
    """TokenBudgetExceeded inside the generator is reported with budget_exceeded."""
    from src.services.ambrose_answer.legacy import TokenBudgetExceeded
    user_id = _make_user()

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', return_value=[]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(side_effect=TokenBudgetExceeded("over budget")))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        assert any(e.get('budget_exceeded') for e in events)


def test_the_prompt_names_the_speaker_and_date_filters_when_passages_are_found(client):
    user_id = _make_user()
    with app.app_context():
        rec = Recording(user_id=user_id, title="T", status="COMPLETED", participants="Alice", transcription="x")
        db.session.add(rec)
        db.session.commit()
        chunk = TranscriptChunk(recording_id=rec.id, user_id=user_id, chunk_index=0, content="freeze",
                                speaker_name="Alice")
        db.session.add(chunk)
        db.session.commit()
        chunk_id = chunk.id
    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.9)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')),
                                         MagicMock(side_effect=_capturing_chat_completion(captured)))):
        _sse_events(client.post('/api/inquire/chat', json={
            'message': 'q', 'filter_speakers': ['Alice'], 'filter_date_from': '2020-01-01'}))
    assert ('(filtered by <recording_data>\nspeakers: Alice\n</recording_data>; dates: from 2020-01-01)'
            in captured['system_prompt'])


# --------------------------------------------------------------------------- #
# Ask page stream contract
# --------------------------------------------------------------------------- #

def _wire(events):
    return ''.join(f"data: {json.dumps(e)}\n\n" for e in events)


def _long_history(count=60):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}"} for i in range(count)]


def _fixed_chunks(*parts):
    out = []
    for part in parts:
        ch = MagicMock()
        ch.choices = [MagicMock()]
        ch.choices[0].delta.content = part
        ch.choices[0].finish_reason = None
        ch.usage = None
        out.append(ch)
    return iter(out)


def _step(number, stage, icon, label, status):
    return {"agent_step": {"id": f"stage-{number}", "name": stage, "tool": stage,
                           "icon": icon, "label": label, "status": status}}


def _ask_contract(client, user_id, payload, llm):
    with _login(client, user_id), \
         patch.dict(os.environ, {"ENABLE_INQUIRE_AGENT": "false"}), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', return_value=[]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion', side_effect=llm):
        resp = client.post('/api/inquire/chat', json=payload)
        body = resp.get_data(as_text=True)
        try:
            resp.close()
        except Exception:
            pass
    return resp, body


def _rag_stage_events():
    return [
        {"status": "processing", "message": "Reading the question"},
        _step(1, "processing", "fa-comment-dots", "Reading the question", "running"),
        _step(1, "processing", "fa-comment-dots", "Reading the question", "done"),
        {"status": "enriching", "message": "Refining the search"},
        _step(2, "enriching", "fa-wand-magic-sparkles", "Refining the search", "running"),
        _step(2, "enriching", "fa-wand-magic-sparkles", "Refining the search", "done"),
        {"status": "searching", "message": "Searching your recordings"},
        _step(3, "searching", "fa-magnifying-glass", "Searching your recordings", "running"),
        _step(3, "searching", "fa-magnifying-glass", "Searching your recordings", "done"),
        {"status": "requerying", "message": "Widening the search"},
        _step(4, "requerying", "fa-arrows-left-right", "Widening the search", "running"),
        _step(4, "requerying", "fa-arrows-left-right", "Widening the search", "done"),
        {"status": "contextualizing", "message": "Reading the best matches"},
        _step(5, "contextualizing", "fa-layer-group", "Reading the best matches", "running"),
        _step(5, "contextualizing", "fa-layer-group", "Reading the best matches", "done"),
        {"status": "responding", "message": "Writing the answer"},
        _step(6, "responding", "fa-pen", "Writing the answer", "running"),
    ]


def test_ask_page_contract_pins_direct_stage_sequence_notice_and_termination(client):
    user_id = _make_user()

    def llm(messages, **kwargs):
        if kwargs.get("operation_type") == "query_routing":
            return _llm_msg("DIRECT")
        return _fixed_chunks("Here is ", "the [link](https://example.test) answer.")

    resp, body = _ask_contract(
        client, user_id,
        {"message": "format this", "message_history": _long_history()}, llm)
    expected = [
        {"agent_step": {"id": "history-trimmed", "name": "history_trimmed",
                        "tool": "history_trimmed", "icon": "fa-scissors", "status": "done",
                        "label": "Earlier messages left out (20)"}},
        {"status": "processing", "message": "Reading the question"},
        _step(1, "processing", "fa-comment-dots", "Reading the question", "running"),
        _step(1, "processing", "fa-comment-dots", "Reading the question", "done"),
        {"status": "responding", "message": "Writing the answer"},
        _step(2, "responding", "fa-pen", "Writing the answer", "running"),
        _step(2, "responding", "fa-pen", "Writing the answer", "done"),
        {"delta": "Here is "},
        {"delta": "the [link](https://example.test) answer."},
        {"end_of_stream": True},
    ]
    assert resp.status_code == 200
    assert body == _wire(expected)
    assert "[DONE]" not in body and '"source"' not in body


def test_ask_page_contract_pins_budget_error_payload(client):
    from src.services.ambrose_answer.legacy import TokenBudgetExceeded
    user_id = _make_user()

    def llm(messages, **kwargs):
        op = kwargs.get("operation_type")
        if op == "query_routing":
            return _llm_msg("RAG")
        if op == "query_enrichment":
            return _llm_msg('["term"]')
        raise TokenBudgetExceeded("monthly token budget exceeded")

    resp, body = _ask_contract(client, user_id, {"message": "q"}, llm)
    expected = _rag_stage_events() + [
        _step(6, "responding", "fa-pen", "Writing the answer", "done"),
        {"error": "monthly token budget exceeded", "budget_exceeded": True},
    ]
    assert resp.status_code == 200
    assert body == _wire(expected)
    assert "[DONE]" not in body


def test_ask_page_contract_pins_redacted_provider_error_payload(client):
    user_id = _make_user()

    def llm(messages, **kwargs):
        op = kwargs.get("operation_type")
        if op == "query_routing":
            return _llm_msg("RAG")
        if op == "query_enrichment":
            return _llm_msg('["term"]')
        raise RuntimeError('provider rejected "format this"')

    resp, body = _ask_contract(client, user_id, {"message": "format this"}, llm)
    expected = _rag_stage_events() + [
        _step(6, "responding", "fa-pen", "Writing the answer", "done"),
        {"error": 'provider rejected "[content removed]"'},
    ]
    assert resp.status_code == 200
    assert body == _wire(expected)
    assert "format this" not in body and "[DONE]" not in body


# --------------------------------------------------------------------------- #
# RAG generator internals: dedup, sort, speaker post-filter (mutation-targeted)
#
# These drive the streaming chat generator and inspect either the system prompt
# handed to call_chat_completion (which embeds the retrieved context) or the
# sequence of queries handed to semantic_search_chunks. Each test below is
# pinned to a specific surviving mutant in src/api/inquire.py.
# --------------------------------------------------------------------------- #





def test_chat_rag_dedups_repeated_chunks(client):
    """inquire.py:398 — a chunk returned twice by search must appear once in context.

    MUTATION-VERIFIED: 398 `not in`->`in` makes the dedup guard reject every chunk
    (the seen-set starts empty), so the context ends up empty and the marker count
    drops to 0 -> this test FAILS.
    """
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Dedup Rec", participants=None)
    marker = "DEDUPUNIQUECONTENT_" + _suffix()
    chunk_id = _make_chunk(user_id, rec_id, content=marker, chunk_index=0)

    def search_se(uid, query, filters, top_k):
        # Same chunk id returned twice within a single query's results.
        return [[_get_chunk_pair(chunk_id, 0.8), _get_chunk_pair(chunk_id, 0.8)]]

    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')), MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat', json={'message': 'tell me about the topic'})
        assert resp.status_code == 200
        _sse_events(resp)
    assert captured.get('system_prompt', '').count(marker) == 1


def test_chat_rag_sorts_by_similarity_desc(client):
    """inquire.py:403 — combined results are sorted by similarity DESCENDING before
    the top-N truncation, so the highest-scored chunk survives a top-1 cut.

    MUTATION-VERIFIED: 403 `reverse=True`->`reverse=False` sorts ascending, so the
    top-1 cut keeps the LOW-scored chunk instead -> this test FAILS.
    """
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Sort Rec", participants=None)
    high = "HIGHSCORECONTENT_" + _suffix()
    low = "LOWSCORECONTENT_" + _suffix()
    high_id = _make_chunk(user_id, rec_id, content=high, chunk_index=0)
    low_id = _make_chunk(user_id, rec_id, content=low, chunk_index=1)

    def search_se(uid, query, filters, top_k):
        # Returned low-first so input order differs from the sorted order.
        return [[_get_chunk_pair(low_id, 0.1), _get_chunk_pair(high_id, 0.9)]]

    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')), MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat',
                           json={'message': 'budget', 'context_chunks': 1})
        assert resp.status_code == 200
        _sse_events(resp)
    sp = captured.get('system_prompt', '')
    assert high in sp
    assert low not in sp


def test_chat_rag_speaker_postfilter(client):
    """inquire.py:427-436/458 — when a mentioned speaker is absent from the initial
    results, a speaker-filtered re-search runs; non-matching chunk is dropped and
    the matching speaker's chunks are kept (and deduped).

    MUTATION-VERIFIED:
      * 436 `if not speaker_in_results`->`if speaker_in_results` suppresses the
        auto speaker filter, so the non-Alice chunk is kept -> this test FAILS.
      * 458 `not in`->`in` makes the re-search dedup reject every chunk, so the
        auto-filtered set is empty and the code keeps the original chunk -> FAILS.
    """
    user_id = _make_user()
    # alice_rec's participants make 'Alice' an available speaker for this user.
    alice_rec = _make_recording(user_id, title="Alice Rec", participants="Alice")
    other_rec = _make_recording(user_id, title="Other Rec", participants=None)

    other_content = "OTHERSPEAKERCONTENT_" + _suffix()
    alice1_content = "ALICEONECONTENT_" + _suffix()
    alice2_content = "ALICETWOCONTENT_" + _suffix()
    other_id = _make_chunk(user_id, other_rec, content=other_content,
                           speaker_name="Bob", chunk_index=0)
    alice1_id = _make_chunk(user_id, alice_rec, content=alice1_content,
                            speaker_name="Alice", chunk_index=0)
    alice2_id = _make_chunk(user_id, alice_rec, content=alice2_content,
                            speaker_name="Alice", chunk_index=1)

    def search_se(uid, query, filters, top_k):
        if filters.get('speaker_names'):
            # Speaker-filtered re-search: Alice chunks, with alice1 duplicated to
            # also exercise the 458 dedup guard. Two distinct ids -> len >= 2 so the
            # downstream "<2 results" broader re-search is skipped.
            return [[_get_chunk_pair(alice1_id, 0.95),
                     _get_chunk_pair(alice1_id, 0.95),
                     _get_chunk_pair(alice2_id, 0.85)]]
        return [[_get_chunk_pair(other_id, 0.5)]]

    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')), MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat', json={'message': 'what did Alice say?'})
        assert resp.status_code == 200
        _sse_events(resp)
    sp = captured.get('system_prompt', '')
    assert alice1_content in sp          # matching speaker kept
    assert alice2_content in sp
    assert other_content not in sp       # non-matching speaker dropped
    assert sp.count(alice1_content) == 1  # 458: re-search dedup


def test_chat_rag_uses_enriched_terms(client):
    """inquire.py:360 — a non-empty enrichment response is parsed and its terms are
    actually searched (not discarded as if empty).

    MUTATION-VERIFIED: 360 `not raw_content`->`raw_content` treats the (truthy)
    enrichment JSON as empty, raises, and falls back to the original query only, so
    the enriched term is never searched -> this test FAILS.
    """
    user_id = _make_user()
    rec_id = _make_recording(user_id, participants=None)
    chunk_id = _make_chunk(user_id, rec_id, content="enr content " + _suffix())

    queries_seen = []

    def search_se(uid, queries, filters, top_k):
        queries_seen.extend(queries)
        return [[_get_chunk_pair(chunk_id, 0.7)] for _ in queries]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('["alphaterm"]')), MagicMock(return_value=_stream_chunks(["answer"])))):
        resp = client.post('/api/inquire/chat', json={'message': 'orig query'})
        assert resp.status_code == 200
        _sse_events(resp)
    assert 'orig query' in queries_seen   # original query always searched
    assert 'alphaterm' in queries_seen    # enriched term also searched


def test_deduped_search_queries_drops_blanks_and_case_duplicates():
    from src.services.ambrose_answer.legacy import _deduped_search_queries

    # A blank term and a term repeating the question are dropped.
    assert _deduped_search_queries('Budget', ['  ', 'budget ', 'Budget Deadline']) == [
        'Budget', 'Budget Deadline']
    # A repeat among the enriched terms goes too.
    assert _deduped_search_queries(
        'Budget', ['budget deadline', 'BUDGET DEADLINE', 'extra', 'never']) == [
        'Budget', 'budget deadline', 'extra']
    # The original list was capped at three enriched terms; the cap stays.
    assert _deduped_search_queries('Budget', ['a', 'b', 'c', 'd']) == ['Budget', 'a', 'b', 'c']


def test_chat_searches_each_distinct_term_once(client):
    """Repeated or blank enrichment terms are dropped before the batched search."""
    user_id = _make_user()
    calls = []

    def search_se(uid, queries, filters, top_k):
        calls.append(list(queries))
        return [[] for _ in queries]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(
                   MagicMock(side_effect=_rag_router_then('["deadline", "budget", "DEADLINE"]')),
                   MagicMock(return_value=_stream_chunks(["answer"])))):
        resp = client.post('/api/inquire/chat', json={'message': 'budget'})
        assert resp.status_code == 200
        _sse_events(resp)
    # One batched call with the question and one distinct enriched term.
    assert calls == [['budget', 'deadline']]


def test_chat_batched_keyword_search_sends_one_notice(client):
    """Every query of a keyword fallback reports the same reason; the notice is sent once."""
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Planning Call")
    chunk_id = _make_chunk(user_id, rec_id, content="The timeline moves to May.")
    prompts = []
    events = _rag_chat(
        client, user_id,
        lambda *a, **k: [_keyword_results(chunk_id), _keyword_results(chunk_id)],
        prompts)
    notices = [e for e in events if e.get('search_mode')]
    assert notices == [{'search_mode': 'keyword', 'degraded_reason': 'embedding_api_unavailable'}]
    assert prompts and '(keyword match: 0.500)' in prompts[0]


def test_chat_direct_path_passes_stream_true(client):
    """inquire.py:284 — the DIRECT-path completion is invoked with stream=True.

    MUTATION-VERIFIED: 284 `stream=True`->`stream=False` changes the kwarg passed
    to call_chat_completion for the 'chat' operation -> this test FAILS.
    """
    user_id = _make_user()
    router = MagicMock(return_value=_llm_msg("DIRECT"))
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion', router), \
         patch('src.services.ambrose_answer.legacy.process_streaming_with_thinking',
               return_value=iter([{'end_of_stream': True}])), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many') as search:
        resp = client.post('/api/inquire/chat', json={'message': 'format this'})
        assert resp.status_code == 200
        _sse_events(resp)
        search.assert_not_called()
    chat_calls = [c for c in router.call_args_list
                  if c.kwargs.get('operation_type') == 'chat']
    assert len(chat_calls) == 1
    assert chat_calls[0].kwargs.get('stream') is True


def test_chat_empty_router_falls_back_to_rag(client):
    """inquire.py:257 — an empty router response is treated as a failure: the code
    must NOT take the DIRECT path and instead falls through to RAG (search + the
    streaming answer via call_chat_completion).
    """
    user_id = _make_user()
    rec_id = _make_recording(user_id, participants=None)
    chunk_id = _make_chunk(user_id, rec_id, content="rag content " + _suffix())

    def llm_se(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("")   # empty router content
        return _llm_msg('["t"]')

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.process_streaming_with_thinking') as pst, \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_se), MagicMock(return_value=_stream_chunks(["rag answer"])))):
        resp = client.post('/api/inquire/chat', json={'message': 'who said what?'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        # RAG answer streamed (DIRECT path, which uses process_streaming_with_thinking,
        # was not taken).
        assert 'rag answer' in deltas
        pst.assert_not_called()


# --------------------------------------------------------------------------- #
# available_filters endpoint
# --------------------------------------------------------------------------- #

def test_available_filters_returns_owner_data(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Standup", status='COMPLETED',
                             participants="Carol, Dave")
    with app.app_context():
        tag = Tag(name=f"tag_{_suffix()}", user_id=user_id, group_id=None)
        db.session.add(tag)
        db.session.commit()
        tag_id = tag.id

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.get_accessible_recording_ids',
               return_value=[rec_id]):
        resp = client.get('/api/inquire/available_filters')
        assert resp.status_code == 200
        data = resp.get_json()
        assert tag_id in [t['id'] for t in data['tags']]
        assert 'Carol' in data['speakers'] and 'Dave' in data['speakers']
        assert rec_id in [r['id'] for r in data['recordings']]


def test_available_filters_error_500(client):
    user_id = _make_user()
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.listed_condition',
               side_effect=RuntimeError("db gone")):
        resp = client.get('/api/inquire/available_filters')
        assert resp.status_code == 500
        assert 'error' in resp.get_json()


def test_chat_rag_keeps_explicit_speaker_filter_on_requery(client):
    """A speaker filter from the request is a ceiling: the fewer-than-two-chunks
    broader requery must not drop it and pull in other speakers."""
    user_id = _make_user()
    alice_rec = _make_recording(user_id, title="Alice Rec", participants="Alice")
    bob_rec = _make_recording(user_id, title="Bob Rec", participants="Bob")
    alice_content = "ALICEEXPLICIT_" + _suffix()
    bob_content = "BOBEXPLICIT_" + _suffix()
    alice_id = _make_chunk(user_id, alice_rec, content=alice_content,
                           speaker_name="Alice", chunk_index=0)
    bob_id = _make_chunk(user_id, bob_rec, content=bob_content,
                         speaker_name="Bob", chunk_index=0)

    search_filters = []

    def search_se(uid, queries, filters, top_k):
        search_filters.append(dict(filters) if filters else {})
        if filters and filters.get('speaker_names'):
            return [[_get_chunk_pair(alice_id, 0.9)] for _ in queries]
        return [[_get_chunk_pair(bob_id, 0.99)] for _ in queries]

    captured = {}

    def answer(messages, **kwargs):
        captured['system_prompt'] = messages[0]['content']
        if bob_content in captured['system_prompt']:
            return _stream_chunks([f"See [Bob Rec](/recordings/{bob_rec})."])
        return _stream_chunks([f"See [Alice Rec](/recordings/{alice_rec})."])

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')),
                                         MagicMock(side_effect=answer))):
        resp = client.post('/api/inquire/chat', json={
            'message': 'what did Alice say?', 'filter_speakers': ['Alice']})
        assert resp.status_code == 200
        events = _sse_events(resp)
    assert search_filters
    assert all(f.get('speaker_names') == ['Alice'] for f in search_filters), search_filters
    prompt = captured['system_prompt']
    assert alice_content in prompt
    assert bob_content not in prompt
    assert 'Bob Rec' not in prompt
    answer_text = ''.join(event.get('delta', '') for event in events)
    assert f'/recordings/{alice_rec}' in answer_text
    assert f'/recordings/{bob_rec}' not in answer_text


@pytest.mark.parametrize("speaker_payload", [{}, {"filter_speakers": []}],
                         ids=["no-speaker-filter", "empty-speaker-filter"])
def test_chat_rag_auto_speaker_filter_still_broadens_when_auto_added(client, speaker_payload):
    """A speaker filter added by Step 2.5 is not a user ceiling: when it leaves
    fewer than two chunks, Step 3 still removes it and broadens the search."""
    user_id = _make_user()
    alice_rec = _make_recording(user_id, title="Alice Rec", participants="Alice")
    other_rec = _make_recording(user_id, title="Other Rec", participants="Bob")
    alice_content = "AUTOBROADALICE_" + _suffix()
    bob_content = "AUTOBROADBOB_" + _suffix()
    alice_id = _make_chunk(user_id, alice_rec, content=alice_content,
                           speaker_name="Alice", chunk_index=0)
    bob_id = _make_chunk(user_id, other_rec, content=bob_content,
                         speaker_name="Bob", chunk_index=0)

    search_filters = []

    def search_se(uid, queries, filters, top_k):
        search_filters.append(dict(filters) if filters else {})
        if filters and filters.get('speaker_names'):
            return [[_get_chunk_pair(alice_id, 0.95)] for _ in queries]
        return [[_get_chunk_pair(bob_id, 0.5)] for _ in queries]

    captured = {}
    payload = dict({'message': 'what did Alice say?'}, **speaker_payload)
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')),
                                         MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat', json=payload)
        assert resp.status_code == 200
        _sse_events(resp)
    assert [f.get('speaker_names') for f in search_filters] == [None, ['Alice'], None]
    prompt = captured['system_prompt']
    assert bob_content in prompt


def test_chat_rag_agent_setup_failure_fallback_keeps_explicit_speaker_filter(client):
    """The legacy engine reached when agent setup fails keeps the explicit
    speaker filter on every search."""
    user_id = _make_user()
    alice_rec = _make_recording(user_id, title="Alice Rec", participants="Alice")
    bob_rec = _make_recording(user_id, title="Bob Rec", participants="Bob")
    alice_content = "FALLBACKALICE_" + _suffix()
    bob_content = "FALLBACKBOB_" + _suffix()
    alice_id = _make_chunk(user_id, alice_rec, content=alice_content,
                           speaker_name="Alice", chunk_index=0)
    bob_id = _make_chunk(user_id, bob_rec, content=bob_content,
                         speaker_name="Bob", chunk_index=0)

    search_filters = []

    def search_se(uid, queries, filters, top_k):
        search_filters.append(dict(filters) if filters else {})
        if filters and filters.get('speaker_names'):
            return [[_get_chunk_pair(alice_id, 0.9)] for _ in queries]
        return [[_get_chunk_pair(bob_id, 0.99)] for _ in queries]

    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.inquire_agent.agent_enabled', return_value=True), \
         patch('src.services.inquire_agent.build_toolbox', side_effect=RuntimeError('setup failed')), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')),
                                         MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat', json={
            'message': 'what did Alice say?', 'filter_speakers': ['Alice']})
        assert resp.status_code == 200
        _sse_events(resp)
    assert search_filters
    assert all(f.get('speaker_names') == ['Alice'] for f in search_filters), search_filters
    prompt = captured['system_prompt']
    assert alice_content in prompt
    assert bob_content not in prompt and 'Bob Rec' not in prompt


def test_chat_rag_present_speaker_not_auto_filtered(client):
    """inquire.py:433 — a mentioned speaker who is ALREADY present in the initial
    chunk results must NOT trigger the auto speaker-filter re-search.

    The user message mentions 'Alice', who is an available speaker (a recording
    lists her as a participant) AND whose chunks are already in the results. So
    `speaker_in_results` becomes True, Alice is NOT appended to
    `mentioned_speakers`, and no speaker-filtered re-search is run.

    MUTATION-VERIFIED: line 433 `speaker_in_results = True`->`False` makes the
    present speaker look missing, so Alice is appended and the auto speaker
    filter fires — semantic_search_chunks gets called with
    filters['speaker_names'] == ['Alice'] and a 'filtering' status event is
    emitted -> this test FAILS.
    """
    user_id = _make_user()
    # alice_rec's participants make 'Alice' an available speaker for this user.
    alice_rec = _make_recording(user_id, title="Alice Rec", participants="Alice")

    a1 = "ALICEPRESENTONE_" + _suffix()
    a2 = "ALICEPRESENTTWO_" + _suffix()
    a1_id = _make_chunk(user_id, alice_rec, content=a1,
                        speaker_name="Alice", chunk_index=0)
    a2_id = _make_chunk(user_id, alice_rec, content=a2,
                        speaker_name="Alice", chunk_index=1)

    search_filters = []

    def search_se(uid, queries, filters, top_k):
        # Record the filters of every search so we can assert no speaker re-search.
        search_filters.append(dict(filters) if filters else {})
        # Alice is already present in the initial results (two distinct chunks so
        # len >= 2 skips the downstream "<2 results" broader re-search).
        return [[_get_chunk_pair(a1_id, 0.9), _get_chunk_pair(a2_id, 0.8)] for _ in queries]

    captured = {}
    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search_se), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=_rag_router_then('[]')), MagicMock(side_effect=_capturing_chat_completion(captured)))):
        resp = client.post('/api/inquire/chat', json={'message': 'what did Alice say?'})
        assert resp.status_code == 200
        events = _sse_events(resp)

    # No search call may carry a speaker filter — the auto re-search never runs.
    assert all(not f.get('speaker_names') for f in search_filters), \
        f"unexpected speaker-filtered re-search: {search_filters}"
    # And no 'filtering' status event should be emitted for a present speaker.
    statuses = [e.get('status') for e in events]
    assert 'filtering' not in statuses, f"unexpected filtering event: {events}"


@pytest.mark.parametrize("value", [0, -1, 51, "8", 2.5, True, None])
def test_chat_refuses_a_context_chunks_outside_1_to_50(value, client):
    """context_chunks bounds the chunks given to the model (#628)."""
    user_id = _make_user()
    with _login(client, user_id),          patch('src.api.inquire.ENABLE_INQUIRE_MODE', True),          patch('src.services.llm_config.is_configured', return_value=True):
        response = client.post('/api/inquire/chat', json={'message': 'hello', 'context_chunks': value})
    assert response.status_code == 400
    assert response.get_json()['code'] in ('invalid_integer_value', 'invalid_context_chunks')


@pytest.mark.parametrize("names", [[""], ["  "], ["Alice", ""]])
def test_create_session_refuses_an_empty_speaker_name(names, client):
    """A speaker filter holds names; an empty one is refused, not dropped (#629)."""
    user_id = _make_user()
    with _login(client, user_id), patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        response = client.post('/api/inquire/sessions', json={'session_name': 's', 'filter_speakers': names})
    assert response.status_code == 400
    assert response.get_json()['code'] == 'invalid_speaker_names'



def test_chat_thinking_tags_split_across_chunks(client):
    """A tag split between two stream events is neither shown nor missed (#708)."""
    user_id = _make_user()
    rec_id = _make_recording(user_id)
    chunk_id = _make_chunk(user_id, rec_id)

    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["t"]')

    streamed = ["Before <thi", "nk>secret reasoning</thi", "nk>After"]

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many',
               side_effect=lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.7)]]), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(return_value=_stream_chunks(streamed)))):
        resp = client.post('/api/inquire/chat', json={'message': 'q'})
        assert resp.status_code == 200
        events = _sse_events(resp)
        thinking = [e['thinking'] for e in events if 'thinking' in e]
        deltas = "".join(e['delta'] for e in events if 'delta' in e)
        assert thinking == ['secret reasoning']
        assert deltas == 'Before After'


# ---------------------------------------------------------------------------
# A keyword search during an embedding outage is reported (#723)
# ---------------------------------------------------------------------------

def _keyword_results(chunk_id, score=0.5):
    from src.services.embeddings import SearchResults
    return SearchResults([_get_chunk_pair(chunk_id, score)], 'keyword', 'embedding_api_unavailable')


def test_search_reports_a_keyword_search_and_names_its_scores(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Budget Meeting")
    chunk_id = _make_chunk(user_id, rec_id, content="We discussed the budget.")

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', side_effect=lambda *a, **k: _keyword_results(chunk_id)):
        body = client.post('/api/inquire/search', json={'query': 'budget'}).get_json()
    assert body['search_mode'] == 'keyword'
    assert body['degraded_reason'] == 'embedding_api_unavailable'
    assert body['results'][0]['keyword_score'] == 0.5
    assert 'similarity' not in body['results'][0]


def test_search_reports_a_semantic_search(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Budget Meeting")
    chunk_id = _make_chunk(user_id, rec_id, content="We discussed the budget.")

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.api.inquire.semantic_search_chunks', side_effect=lambda *a, **k: [_get_chunk_pair(chunk_id, 0.87)]):
        body = client.post('/api/inquire/search', json={'query': 'budget'}).get_json()
    assert body['search_mode'] == 'semantic'
    assert 'degraded_reason' not in body
    assert body['results'][0]['similarity'] == 0.87
    assert 'keyword_score' not in body['results'][0]


def _rag_chat(client, user_id, search, prompts):
    def llm_side_effect(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg('["timeline"]')

    def answer(messages, **kwargs):
        prompts.append(messages[0]['content'])
        return _stream_chunks(["An answer."])

    with _login(client, user_id), \
         patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.ambrose_answer.legacy.EMBEDDINGS_AVAILABLE', True), \
         patch('src.services.ambrose_answer.legacy.semantic_search_chunks_many', side_effect=search), \
         patch('src.services.ambrose_answer.legacy.call_chat_completion',
               side_effect=_by_operation(MagicMock(side_effect=llm_side_effect), MagicMock(side_effect=answer))):
        resp = client.post('/api/inquire/chat', json={'message': 'what was planned?'})
        assert resp.status_code == 200
        return _sse_events(resp)


def test_chat_says_when_the_context_came_from_a_keyword_search(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Planning Call")
    chunk_id = _make_chunk(user_id, rec_id, content="The timeline moves to May.")
    prompts = []
    events = _rag_chat(client, user_id, lambda *a, **k: [_keyword_results(chunk_id)], prompts)
    notices = [e for e in events if e.get('search_mode')]
    assert notices == [{'search_mode': 'keyword', 'degraded_reason': 'embedding_api_unavailable'}]
    assert prompts and '(keyword match: 0.500)' in prompts[0]
    assert '(similarity:' not in prompts[0]


def test_chat_with_a_semantic_search_sends_no_keyword_notice(client):
    user_id = _make_user()
    rec_id = _make_recording(user_id, title="Planning Call")
    chunk_id = _make_chunk(user_id, rec_id, content="The timeline moves to May.")
    prompts = []
    events = _rag_chat(client, user_id, lambda *a, **k: [[_get_chunk_pair(chunk_id, 0.8)]], prompts)
    assert not [e for e in events if 'search_mode' in e]
    assert prompts and '(similarity: 0.800)' in prompts[0]
