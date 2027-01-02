"""Web routes for saved Ambrose chats: gates, CRUD, send/stop, import."""

import json
import logging
import secrets
from datetime import datetime, timedelta

import pytest

from src.api import chats as chats_api
from src.app import app
from src.database import db
from src.models import (AmbroseChat, AmbroseChatMessage, AmbroseChatRecording, AuditEvent,
                        InternalShare, Recording, TranscriptChunk, User)
from src.services import ambrose_chats as chats
from src.services.ambrose_answer import legacy as legacy_module
from src.services.assistant_events import parse_sse
from tests.inquire_support import _get_chunk_pair, _llm_msg, _stream_chunks

TRANSCRIPT = json.dumps([{'start': 0.0, 'end': 4.0, 'text': 'We discussed pricing.'}])
DEFAULT_EVENTS = [{'delta': 'Answer'}, {'end_of_stream': True}]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(chats, 'admin_enabled', lambda: True)
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)
    monkeypatch.setattr(chats, 'history_days', lambda: 90)
    monkeypatch.setattr(chats_api, 'ENABLE_INQUIRE_MODE', True)
    monkeypatch.setattr(chats_api.llm_config, 'is_configured', lambda role: True)

    with app.app_context():
        tag = secrets.token_hex(4)
        user = User(username=f'chatapi_{tag}', email=f'chatapi_{tag}@local.test',
                    password='x', keep_chat_history=True)
        other = User(username=f'chatapi_o_{tag}', email=f'chatapi_o_{tag}@local.test',
                     password='x', keep_chat_history=True)
        db.session.add_all([user, other])
        db.session.flush()

        rec = Recording(user_id=user.id, title='Weekly Sync', status='COMPLETED',
                        transcription=TRANSCRIPT)
        failed_rec = Recording(user_id=user.id, title='Failed', status='COMPLETED',
                               transcription='Transcription failed: boom')
        blank_rec = Recording(user_id=user.id, title='Blank', status='COMPLETED',
                              transcription='   ')
        other_rec = Recording(user_id=other.id, title='Other', status='COMPLETED',
                              transcription=TRANSCRIPT)
        shared_rec = Recording(user_id=other.id, title='Shared', status='COMPLETED',
                               transcription=TRANSCRIPT)
        db.session.add_all([rec, failed_rec, blank_rec, other_rec, shared_rec])
        db.session.flush()
        share = InternalShare(recording_id=shared_rec.id, owner_id=other.id,
                              shared_with_user_id=user.id, can_edit=False,
                              can_reshare=False, source_type='manual')
        db.session.add(share)
        db.session.commit()
        ids = {
            'user': user.id, 'other': other.id,
            'rec': rec.id, 'failed_rec': failed_rec.id, 'blank_rec': blank_rec.id,
            'other_rec': other_rec.id, 'shared_rec': shared_rec.id,
        }
    yield ids

    user_ids = [ids['user'], ids['other']]
    recording_ids = [ids['rec'], ids['failed_rec'], ids['blank_rec'],
                     ids['other_rec'], ids['shared_rec']]
    with app.app_context():
        db.session.rollback()
        chat_ids = [row.id for row in AmbroseChat.query.filter(
            AmbroseChat.user_id.in_(user_ids)).all()]
        if chat_ids:
            AmbroseChatMessage.query.filter(
                AmbroseChatMessage.chat_id.in_(chat_ids)).delete(synchronize_session=False)
            AmbroseChat.query.filter(
                AmbroseChat.id.in_(chat_ids)).delete(synchronize_session=False)
        AuditEvent.query.filter(
            (AuditEvent.actor_user_id.in_(user_ids))
            | (AuditEvent.target_user_id.in_(user_ids))).delete(synchronize_session=False)
        InternalShare.query.filter(
            (InternalShare.owner_id.in_(user_ids))
            | (InternalShare.shared_with_user_id.in_(user_ids))).delete(synchronize_session=False)
        Recording.query.filter(
            Recording.id.in_(recording_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def _client(user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['_fresh'] = True
    return client


def _make_chat(user_id, kind='recording', recording_id=None, **attrs):
    with app.app_context():
        user = db.session.get(User, user_id)
        chat = chats.create_chat(
            user, kind, recording_id=recording_id if kind == 'recording' else None,
            filters=attrs.pop('filters', None) if kind == 'ask' else None,
            title=attrs.pop('title', None))
        for key, value in attrs.items():
            setattr(chat, key, value)
        db.session.commit()
        return chat.id


def _add_message(chat_id, seq, role, content='', status='complete', **extra):
    with app.app_context():
        message = AmbroseChatMessage(
            chat_id=chat_id, seq=seq, role=role, content=content,
            status=status, **extra)
        db.session.add(message)
        db.session.commit()
        return message.id


def _chat_state(chat_id):
    with app.app_context():
        chat = db.session.get(AmbroseChat, chat_id)
        if chat is None:
            return None
        return {
            'id': chat.id, 'kind': chat.kind, 'recording_id': chat.recording_id,
            'title': chat.title, 'title_source': chat.title_source,
            'pinned': chat.pinned, 'filters_json': chat.filters_json,
            'memory': chat.memory, 'memory_start_seq': chat.memory_start_seq,
            'context_usage': chat.context_usage, 'citation_next': chat.citation_next,
            'stale_at': chat.stale_at, 'stale_reason': chat.stale_reason,
            'last_activity_at': chat.last_activity_at,
            'updated_at': chat.updated_at, 'created_at': chat.created_at,
        }


def _message_state(message_id):
    with app.app_context():
        message = db.session.get(AmbroseChatMessage, message_id)
        if message is None:
            return None
        return {
            'id': message.id, 'seq': message.seq, 'role': message.role,
            'content': message.content, 'status': message.status,
            'error_code': message.error_code, 'thinking': message.thinking,
            'steps_json': message.steps_json, 'steps_label': message.steps_label,
            'activity_summary': message.activity_summary,
            'agent_step_count': message.agent_step_count,
            'keyword_search': message.keyword_search,
            'sources_json': message.sources_json,
            'client_message_id': message.client_message_id,
            'stop_requested': message.stop_requested,
            'finished_at': message.finished_at, 'created_at': message.created_at,
            'updated_at': message.updated_at,
        }


def _messages_for(chat_id):
    with app.app_context():
        rows = AmbroseChatMessage.query.filter_by(chat_id=chat_id).order_by(
            AmbroseChatMessage.seq.asc()).all()
        return [m.id for m in rows]


def _fake_answer_events(monkeypatch, events=None, error=None):
    calls = []
    payload = list(DEFAULT_EVENTS if events is None else events)

    def factory(request):
        calls.append(request)
        if error is not None:
            raise error
        return iter(payload)

    monkeypatch.setattr(chats_api, 'answer_events', factory)
    return calls


def _sse(response):
    return parse_sse(response.get_data(as_text=True))


def _routes():
    return [
        ('GET', '/api/chats'),
        ('POST', '/api/chats'),
        ('GET', '/api/chats/1'),
        ('PATCH', '/api/chats/1'),
        ('DELETE', '/api/chats/1'),
        ('POST', '/api/chats/1/messages'),
        ('POST', '/api/chats/1/stop'),
        ('POST', '/api/chats/import'),
    ]


def test_routes_require_login_and_feature_gates(env, monkeypatch):
    anon = app.test_client()
    for method, path in _routes():
        response = anon.open(path, method=method, json={} if method in ('POST', 'PATCH') else None)
        assert response.status_code == 401, (method, path)
        assert response.get_json()['code'] == 'authentication_required'

    client = _client(env['user'])
    monkeypatch.setattr(chats, 'admin_enabled', lambda: False)
    for method, path in _routes():
        response = client.open(path, method=method, json={} if method in ('POST', 'PATCH') else None)
        assert response.status_code == 403, (method, path)
        assert response.get_json()['code'] == 'persistent_chats_disabled'

    monkeypatch.setattr(chats, 'admin_enabled', lambda: True)
    with app.app_context():
        db.session.get(User, env['user']).keep_chat_history = False
        db.session.commit()
    for method, path in _routes():
        response = client.open(path, method=method, json={} if method in ('POST', 'PATCH') else None)
        assert response.status_code == 403, (method, path)
        assert response.get_json()['code'] == 'chat_history_disabled'
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 0


def test_list_search_order_paging_and_validation(env, monkeypatch):
    c1 = _make_chat(env['user'], recording_id=env['rec'], title='Pricing 100%')
    c2 = _make_chat(env['user'], recording_id=env['rec'], title='Other')
    c3 = _make_chat(env['user'], 'ask', title='Ask', filters={})
    c_empty = _make_chat(env['user'], recording_id=env['rec'], title='Empty')
    other_chat = _make_chat(env['other'], recording_id=env['other_rec'], title='Private')
    _add_message(c1, 1, 'user', 'What about 100% pricing?')
    _add_message(c2, 1, 'user', 'Second question')
    _add_message(c3, 1, 'user', 'Ask question')
    _add_message(other_chat, 1, 'user', 'secret private question')
    with app.app_context():
        base = datetime.utcnow()
        chat1 = db.session.get(AmbroseChat, c1)
        chat2 = db.session.get(AmbroseChat, c2)
        chat3 = db.session.get(AmbroseChat, c3)
        chat1.pinned = True
        chat1.last_activity_at = base - timedelta(hours=3)
        chat2.last_activity_at = base - timedelta(hours=2)
        chat3.last_activity_at = base - timedelta(hours=1)
        chat3.memory = 'stored memory'
        chat3.memory_start_seq = 1
        db.session.commit()

    client = _client(env['user'])
    response = client.get('/api/chats')
    assert response.status_code == 200
    body = response.get_json()
    assert body['total'] == 3
    assert [item['id'] for item in body['chats']] == [c1, c3, c2]
    assert body['has_more'] is False
    first = body['chats'][0]
    assert first['message_count'] == 1 and first['pinned'] is True
    assert first['has_active_stream'] is False
    assert 'messages' not in first and 'memory' not in first
    ask = body['chats'][1]
    assert ask['filters']['filter_tags'] == [] and ask['citation_next'] == 1
    assert ask['memory_start_seq'] == 1 and 'memory' not in ask
    assert c_empty not in [item['id'] for item in body['chats']]

    assert [item['id'] for item in client.get('/api/chats?kind=recording').get_json()['chats']] == [c1, c2]
    rec_body = client.get(f'/api/chats?kind=recording&recording_id={env["rec"]}').get_json()
    assert [item['id'] for item in rec_body['chats']] == [c1, c2]
    assert client.get('/api/chats?recording_id=' + str(env['other_rec'])).get_json()['total'] == 0
    assert [item['id'] for item in client.get('/api/chats?kind=ask').get_json()['chats']] == [c3]

    assert [item['id'] for item in client.get('/api/chats?q=100%25').get_json()['chats']] == [c1]
    assert client.get('/api/chats?q=_').get_json()['total'] == 0
    assert [item['id'] for item in client.get('/api/chats?q=PRICING').get_json()['chats']] == [c1]
    assert 'secret' not in response.get_data(as_text=True)

    page = client.get('/api/chats?limit=2&offset=0').get_json()
    assert page['total'] == 3 and len(page['chats']) == 2 and page['has_more'] is True
    page = client.get('/api/chats?limit=2&offset=2').get_json()
    assert len(page['chats']) == 1 and page['has_more'] is False

    for query in ('kind=other', 'kind=ask&recording_id=' + str(env['rec']),
                  'recording_id=0', 'recording_id=abc', 'limit=0', 'limit=101',
                  'limit=abc', 'offset=-1', 'q=' + 'x' * 201):
        bad = client.get('/api/chats?' + query)
        assert bad.status_code == 400, query
        assert bad.get_json()['code'] == 'invalid_parameter'

    monkeypatch.setattr(chats_api, 'ENABLE_INQUIRE_MODE', False)
    assert client.get('/api/chats?kind=ask').status_code == 200
    assert client.get(f'/api/chats/{c3}').status_code == 200
    disabled_create = client.post('/api/chats', json={'kind': 'ask'})
    assert disabled_create.status_code == 403
    assert disabled_create.get_json()['code'] == 'inquire_disabled'
    disabled_send = client.post(f'/api/chats/{c3}/messages', json={
        'message': 'More?', 'client_message_id': 'client-id-0001'})
    assert disabled_send.status_code == 403
    assert disabled_send.get_json()['code'] == 'inquire_disabled'


def test_recording_list_marks_only_non_empty_viewer_chats(env, monkeypatch):
    c = _make_chat(env['user'], recording_id=env['rec'])
    _add_message(c, 1, 'user', 'saved question')
    _make_chat(env['user'], recording_id=env['failed_rec'])
    foreign = _make_chat(env['other'], recording_id=env['blank_rec'])
    _add_message(foreign, 1, 'user', 'foreign question')
    ask = _make_chat(env['user'], 'ask', filters={})
    _add_message(ask, 1, 'user', 'ask question')

    client = _client(env['user'])
    response = client.get('/api/recordings?per_page=50')
    assert response.status_code == 200
    rows = {row['id']: row for row in response.get_json()['recordings']}
    assert rows[env['rec']]['has_saved_chats'] is True
    assert rows[env['failed_rec']]['has_saved_chats'] is False
    assert rows[env['blank_rec']]['has_saved_chats'] is False

    monkeypatch.setattr(chats, 'admin_enabled', lambda: False)
    rows = {row['id']: row for row in client.get('/api/recordings?per_page=50').get_json()['recordings']}
    assert all(row['has_saved_chats'] is False for row in rows.values())


def test_create_recording_chat_validation_and_titles(env, monkeypatch):
    client = _client(env['user'])
    assert client.post('/api/chats').status_code == 400
    assert client.post('/api/chats').get_json()['code'] == 'no_data_provided'
    assert client.post('/api/chats', data='[]', content_type='application/json').get_json()['code'] == 'body_must_be_object'
    assert client.post('/api/chats', data='{', content_type='application/json').get_json()['code'] == 'invalid_json'

    cases = [
        ({}, 'invalid_parameter'),
        ({'kind': 'other'}, 'invalid_parameter'),
        ({'kind': 'recording'}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': True}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': 0}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': str(env['rec'])}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': env['other_rec']}, 'recording_not_found'),
        ({'kind': 'recording', 'recording_id': env['other_rec'], 'recording_id2': 1}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': env['rec'], 'filters': {}}, 'invalid_parameter'),
        ({'kind': 'recording', 'recording_id': env['rec'], 'title': '   '}, 'invalid_title'),
        ({'kind': 'recording', 'recording_id': env['rec'], 'title': 'x' * 121}, 'invalid_title'),
        ({'kind': 'recording', 'recording_id': env['rec'], 'title': 3}, 'invalid_title'),
    ]
    for payload, code in cases:
        response = client.post('/api/chats', json=payload)
        assert response.status_code in (400, 404), (payload, response.get_json())
        assert response.get_json()['code'] == code, (payload, response.get_json())
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 0

    response = client.post('/api/chats', json={
        'kind': 'recording', 'recording_id': env['rec'], 'title': '  Q4 review  '})
    assert response.status_code == 201
    chat = response.get_json()['chat']
    assert chat['title'] == 'Q4 review' and chat['title_source'] == 'user'
    assert chat['kind'] == 'recording' and chat['recording_id'] == env['rec']
    assert chat['message_count'] == 0 and chat['id']
    assert 'messages' not in chat

    auto = client.post('/api/chats', json={'kind': 'recording', 'recording_id': env['rec']})
    assert auto.status_code == 201
    assert auto.get_json()['chat']['title'] is None
    assert auto.get_json()['chat']['title_source'] == 'auto'

    # Empty chats are not counted by the per-recording cap; a non-empty chat is.
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
    with app.app_context():
        first = chats.create_chat(db.session.get(User, env['user']), 'recording',
                                  recording_id=env['rec'])
        AmbroseChatMessage.query.filter_by(chat_id=first.id).delete()
        AmbroseChatMessage.query.filter_by(chat_id=chat['id']).delete()
        db.session.commit()
    _add_message(chat['id'], 1, 'user', 'occupied')
    capped = client.post('/api/chats', json={'kind': 'recording', 'recording_id': env['rec']})
    assert capped.status_code == 409
    assert capped.get_json()['code'] == 'chat_limit_reached'


def test_create_ask_chat_filters_and_limit(env, monkeypatch):
    client = _client(env['user'])
    monkeypatch.setattr(chats_api, 'ENABLE_INQUIRE_MODE', False)
    disabled = client.post('/api/chats', json={'kind': 'ask'})
    assert disabled.status_code == 403
    assert disabled.get_json()['code'] == 'inquire_disabled'
    monkeypatch.setattr(chats_api, 'ENABLE_INQUIRE_MODE', True)

    bad = client.post('/api/chats', json={'kind': 'ask', 'recording_id': env['rec']})
    assert bad.status_code == 400 and bad.get_json()['code'] == 'invalid_parameter'

    bad_filter = client.post('/api/chats', json={
        'kind': 'ask', 'filters': {'filter_date_from': 'not-a-date'}})
    assert bad_filter.status_code == 400
    assert bad_filter.get_json()['code'] == 'invalid_filter_date'
    bad_speaker = client.post('/api/chats', json={
        'kind': 'ask', 'filters': {'filter_speakers': [1]}})
    assert bad_speaker.status_code == 400
    assert bad_speaker.get_json()['code'] == 'invalid_speaker_names'
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 0

    response = client.post('/api/chats', json={'kind': 'ask', 'filters': {}})
    assert response.status_code == 201
    chat = response.get_json()['chat']
    assert chat['filters'] == {
        'filter_tags': [], 'filter_folders': [], 'filter_speakers': [],
        'filter_recording_ids': [], 'filter_date_from': None, 'filter_date_to': None,
    }
    assert chat['memory_start_seq'] is None and chat['context_usage'] is None
    assert chat['citation_next'] == 1 and chat['message_count'] == 0

    filtered = client.post('/api/chats', json={
        'kind': 'ask', 'filters': {
            'filter_speakers': ['Dana'], 'filter_recording_ids': [env['rec']]}})
    assert filtered.status_code == 201
    stored = filtered.get_json()['chat']['filters']
    assert stored['filter_speakers'] == 'Dana' or stored['filter_speakers'] == ['Dana']
    assert stored['filter_recording_ids'] == [env['rec']]

    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 1)
    _add_message(chat['id'], 1, 'user', 'occupied ask')
    capped = client.post('/api/chats', json={'kind': 'ask'})
    assert capped.status_code == 409
    assert capped.get_json()['code'] == 'chat_limit_reached'


def test_get_chat_pagination_serialization_and_access(env):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'], title='Paged')
    for seq in range(1, 6):
        _add_message(chat_id, seq, 'user' if seq % 2 else 'assistant', f'm{seq}')

    response = client.get(f'/api/chats/{chat_id}')
    assert response.status_code == 200
    body = response.get_json()
    assert set(body) == {'chat', 'messages', 'has_more_older'}
    assert body['chat']['message_count'] == 5
    assert 'messages' not in body['chat']
    assert [m['seq'] for m in body['messages']] == [1, 2, 3, 4, 5]
    assert body['has_more_older'] is False

    newest = client.get(f'/api/chats/{chat_id}?limit=2').get_json()
    assert [m['seq'] for m in newest['messages']] == [4, 5]
    assert newest['has_more_older'] is True
    older = client.get(f'/api/chats/{chat_id}?limit=2&before_seq=4').get_json()
    assert [m['seq'] for m in older['messages']] == [2, 3]
    assert older['has_more_older'] is True
    oldest = client.get(f'/api/chats/{chat_id}?limit=2&before_seq=2').get_json()
    assert [m['seq'] for m in oldest['messages']] == [1]
    assert oldest['has_more_older'] is False
    after = client.get(f'/api/chats/{chat_id}?limit=2&after_seq=2').get_json()
    assert [m['seq'] for m in after['messages']] == [3, 4]
    assert after['has_more_older'] is True
    from_zero = client.get(f'/api/chats/{chat_id}?limit=10&after_seq=0').get_json()
    assert [m['seq'] for m in from_zero['messages']] == [1, 2, 3, 4, 5]
    assert from_zero['has_more_older'] is False

    for query in ('limit=0', 'limit=201', 'limit=abc', 'before_seq=abc',
                  'after_seq=1.5', 'before_seq=2&after_seq=1'):
        bad = client.get(f'/api/chats/{chat_id}?' + query)
        assert bad.status_code == 400, query
        assert bad.get_json()['code'] == 'invalid_parameter'

    source_chat = _make_chat(env['user'], recording_id=env['rec'], title='Sources')
    _add_message(source_chat, 1, 'user', 'question', client_message_id='cid-12345678')
    sources = [
        {'n': 1, 'kind': 'segment', 'segment_index': 12, 'start_time': 3.0,
         'end_time': 5.0, 'speaker': 'Dana', 'verified': True, 'marker': '[S12 "exact words"]'},
        {'n': 2, 'kind': 'library', 'recording_id': env['rec'], 'seconds': 60},
        {'n': 3, 'kind': 'library', 'recording_id': env['other_rec'], 'seconds': 5},
    ]
    _add_message(source_chat, 2, 'assistant', 'answer', status='complete',
                 sources_json=json.dumps(sources), stop_requested=True)
    _add_message(source_chat, 3, 'assistant', 'partial', status='streaming',
                 stop_requested=True)
    serialized = client.get(f'/api/chats/{source_chat}').get_json()['messages']
    user_msg, assistant_msg, streaming_msg = serialized
    assert user_msg['client_message_id'] == 'cid-12345678'
    assert 'stop_requested' not in assistant_msg
    assert streaming_msg['stop_requested'] is True
    source_payload = assistant_msg['sources']
    assert source_payload[0] == dict(sources[0], quote='exact words')
    assert source_payload[1] == {
        'n': 2, 'kind': 'library', 'recording_id': env['rec'], 'seconds': 60,
        'title': 'Weekly Sync', 'available': True}
    assert source_payload[2]['title'] is None and source_payload[2]['available'] is False

    ask_id = _make_chat(env['user'], 'ask', title='Ask memory', filters={})
    with app.app_context():
        ask = db.session.get(AmbroseChat, ask_id)
        ask.memory = 'ask summary'
        ask.memory_start_seq = 2
        ask.context_usage = 70
        db.session.commit()
    ask_body = client.get(f'/api/chats/{ask_id}').get_json()
    assert ask_body['chat']['memory'] == 'ask summary'
    assert ask_body['chat']['memory_start_seq'] == 2
    assert ask_body['chat']['context_usage'] == 70
    assert 'messages' not in ask_body['chat']

    missing = client.get('/api/chats/987654321')
    assert missing.status_code == 404 and missing.get_json()['code'] == 'chat_not_found'
    foreign = _make_chat(env['other'], recording_id=env['other_rec'])
    assert client.get(f'/api/chats/{foreign}').status_code == 404
    assert client.get(f'/api/chats/{foreign}').get_json()['code'] == 'chat_not_found'

    # A chat about a recording that cannot be opened is not shown. Its owner can delete the chat.
    inaccessible = _make_chat(env['user'], recording_id=env['other_rec'])
    _add_message(inaccessible, 1, 'user', 'old question')
    _add_message(inaccessible, 2, 'assistant', 'old answer', sources_json=json.dumps([
        {'n': 1, 'kind': 'library', 'recording_id': env['other_rec'], 'seconds': 30}]))
    unreadable = client.get(f'/api/chats/{inaccessible}')
    assert unreadable.status_code == 404 and unreadable.get_json()['code'] == 'chat_not_found'
    renamed = client.patch(f'/api/chats/{inaccessible}', json={'title': 'Still mine'})
    assert renamed.status_code == 404
    deleted = client.delete(f'/api/chats/{inaccessible}')
    assert deleted.status_code == 200 and deleted.get_json()['deleted'] is True


def test_update_chat_validation_and_effects(env):
    client = _client(env['user'])
    recording_chat = _make_chat(env['user'], recording_id=env['rec'], title='Original')
    ask_chat = _make_chat(env['user'], 'ask', title='Ask', filters={})
    other_chat = _make_chat(env['other'], recording_id=env['other_rec'])
    with app.app_context():
        old = datetime.utcnow() - timedelta(hours=2)
        for cid in (recording_chat, ask_chat):
            chat = db.session.get(AmbroseChat, cid)
            chat.last_activity_at = old
            chat.updated_at = old
        db.session.commit()

    def state():
        return _chat_state(recording_chat), _chat_state(ask_chat)

    before = state()
    missing_body = client.patch(f'/api/chats/{recording_chat}')
    assert missing_body.status_code == 400
    assert missing_body.get_json()['code'] == 'no_data_provided'
    empty = client.patch(f'/api/chats/{recording_chat}', json={})
    assert empty.status_code == 400 and empty.get_json()['code'] == 'no_data_provided'
    unknown = client.patch(f'/api/chats/{recording_chat}', json={'foo': 1})
    assert unknown.status_code == 400 and unknown.get_json()['code'] == 'invalid_parameter'

    bad_requests = [
        (recording_chat, {'title': ''}, 400, 'invalid_title'),
        (recording_chat, {'title': '   '}, 400, 'invalid_title'),
        (recording_chat, {'title': 'x' * 121}, 400, 'invalid_title'),
        (recording_chat, {'title': 5}, 400, 'invalid_title'),
        (recording_chat, {'title': None}, 400, 'invalid_title'),
        (recording_chat, {'pinned': 'true'}, 400, 'invalid_parameter'),
        (recording_chat, {'pinned': 1}, 400, 'invalid_parameter'),
        (recording_chat, {'pinned': None}, 400, 'invalid_parameter'),
        (recording_chat, {'title': 'Would change', 'pinned': 'no'}, 400, 'invalid_parameter'),
        (recording_chat, {'filters': {}}, 400, 'invalid_parameter'),
        (ask_chat, {'filters': {'filter_date_from': 'nope'}}, 400, 'invalid_filter_date'),
        (other_chat, {'title': 'Stolen'}, 404, 'chat_not_found'),
    ]
    for chat_id, payload, status, code in bad_requests:
        response = client.patch(f'/api/chats/{chat_id}', json=payload)
        assert response.status_code == status, (payload, response.get_json())
        assert response.get_json()['code'] == code, (payload, response.get_json())
    assert state() == before
    with app.app_context():
        assert db.session.get(AmbroseChat, other_chat).title is None

    response = client.patch(f'/api/chats/{recording_chat}', json={
        'title': '  Renamed  ', 'pinned': True})
    assert response.status_code == 200
    payload = response.get_json()['chat']
    assert payload['title'] == 'Renamed' and payload['title_source'] == 'user'
    assert payload['pinned'] is True
    after = _chat_state(recording_chat)
    assert after['last_activity_at'] == before[0]['last_activity_at']
    assert after['updated_at'] >= before[0]['updated_at']

    pinned_off = client.patch(f'/api/chats/{recording_chat}', json={'pinned': False})
    assert pinned_off.status_code == 200 and pinned_off.get_json()['chat']['pinned'] is False
    assert _chat_state(recording_chat)['last_activity_at'] == before[0]['last_activity_at']

    ask_filters = client.patch(f'/api/chats/{ask_chat}', json={
        'filters': {'filter_speakers': ['Dana'], 'filter_recording_ids': [env['rec']]}})
    assert ask_filters.status_code == 200
    stored = ask_filters.get_json()['chat']['filters']
    assert stored['filter_recording_ids'] == [env['rec']]

    _add_message(ask_chat, 1, 'user', 'non-empty')
    not_empty = client.patch(f'/api/chats/{ask_chat}', json={'filters': {}})
    assert not_empty.status_code == 409
    assert not_empty.get_json()['code'] == 'chat_not_empty'


def test_delete_chat_removes_messages_and_audits_without_content(env):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'], title='Secret title')
    _add_message(chat_id, 1, 'user', 'SECRET QUESTION')
    _add_message(chat_id, 2, 'assistant', 'SECRET ANSWER')
    foreign = _make_chat(env['other'], recording_id=env['other_rec'])
    inaccessible = _make_chat(env['user'], recording_id=env['other_rec'])

    missing = client.delete('/api/chats/987654321')
    assert missing.status_code == 404 and missing.get_json()['code'] == 'chat_not_found'
    assert client.delete(f'/api/chats/{foreign}').status_code == 404
    allowed = client.delete(f'/api/chats/{inaccessible}')
    assert allowed.status_code == 200 and allowed.get_json()['deleted'] is True

    with app.app_context():
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0
    response = client.delete(f'/api/chats/{chat_id}')
    assert response.status_code == 200
    assert response.get_json() == {'deleted': True, 'id': chat_id}
    with app.app_context():
        assert db.session.get(AmbroseChat, chat_id) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=chat_id).count() == 0
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'chat.deleted').all()
        assert len(rows) == 1
        details = rows[0].details if isinstance(rows[0].details, dict) else json.loads(rows[0].details)
        assert details == {'kind': 'recording', 'message_count': 2}
        assert 'SECRET' not in json.dumps(details)
        assert rows[0].actor_user_id == env['user']
    retry = client.delete(f'/api/chats/{chat_id}')
    assert retry.status_code == 404 and retry.get_json()['code'] == 'chat_not_found'


def test_send_message_validation_and_preconditions(env, monkeypatch):
    client = _client(env['user'])
    calls = _fake_answer_events(monkeypatch)
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    url = f'/api/chats/{chat_id}/messages'
    valid = {'message': 'What did we decide?', 'client_message_id': 'client-id-0001'}
    stale_inaccessible = _make_chat(env['user'], recording_id=env['other_rec'])
    with app.app_context():
        row = db.session.get(AmbroseChat, stale_inaccessible)
        row.stale_at = datetime.utcnow()
        row.stale_reason = 'edit'
        db.session.commit()
    response = client.post(f'/api/chats/{stale_inaccessible}/messages', json=valid)
    assert response.status_code == 404 and response.get_json()['code'] == 'recording_not_found'

    assert client.post(url).status_code == 400
    assert client.post(url).get_json()['code'] == 'no_data_provided'
    assert client.post(url, data='[]', content_type='application/json').get_json()['code'] == 'body_must_be_object'
    for key in ('message_history', 'conversation_memory', 'filters'):
        response = client.post(url, json=dict(valid, **{key: [] if key == 'message_history' else None}))
        assert response.status_code == 400 and response.get_json()['code'] == 'history_not_allowed'
    for key in ('recording_id', 'mode', 'unknown'):
        response = client.post(url, json=dict(valid, **{key: 'x'}))
        assert response.status_code == 400 and response.get_json()['code'] == 'invalid_parameter'
    for raw in (None, '', '   ', 5, [], {}):
        response = client.post(url, json=dict(valid, message=raw))
        assert response.status_code == 400
        assert response.get_json()['code'] == 'no_message_provided'
    nul = client.post(url, json=dict(valid, message='bad\u0000text'))
    assert nul.status_code == 400 and nul.get_json()['code'] == 'message_contains_nul'
    long = client.post(url, json=dict(valid, message='x' * 10001))
    assert long.status_code == 400 and long.get_json()['code'] == 'message_too_long'
    for cid in (None, 5, 'short', 'x' * 65, ['a' * 8]):
        response = client.post(url, json=dict(valid, client_message_id=cid))
        assert response.status_code == 400
        assert response.get_json()['code'] == 'invalid_client_message_id'
    assert calls == []
    assert _messages_for(chat_id) == []

    foreign = _make_chat(env['other'], recording_id=env['other_rec'])
    response = client.post(f'/api/chats/{foreign}/messages', json=valid)
    assert response.status_code == 404 and response.get_json()['code'] == 'chat_not_found'
    inaccessible = _make_chat(env['user'], recording_id=env['other_rec'])
    response = client.post(f'/api/chats/{inaccessible}/messages', json=valid)
    assert response.status_code == 404 and response.get_json()['code'] == 'recording_not_found'

    stale_id = _make_chat(env['user'], recording_id=env['rec'])
    with app.app_context():
        stale = db.session.get(AmbroseChat, stale_id)
        stale.stale_at = datetime.utcnow()
        stale.stale_reason = 'trim'
        db.session.commit()
    # A changed transcript never blocks the chat.
    response = client.post(f'/api/chats/{stale_id}/messages', json=valid)
    assert response.status_code == 200 and _sse(response)[-1]['status'] == 'complete'
    assert len(calls) == 1
    calls.clear()

    failed_id = _make_chat(env['user'], recording_id=env['failed_rec'])
    response = client.post(f'/api/chats/{failed_id}/messages', json=valid)
    assert response.status_code == 400 and response.get_json()['code'] == 'chat_blocked_transcription_failed'
    blank_id = _make_chat(env['user'], recording_id=env['blank_rec'])
    response = client.post(f'/api/chats/{blank_id}/messages', json=valid)
    assert response.status_code == 400 and response.get_json()['code'] == 'no_transcription_for_recording'

    monkeypatch.setattr(chats_api.llm_config, 'is_configured', lambda role: False)
    response = client.post(url, json=valid)
    assert response.status_code == 503 and response.get_json()['code'] == 'chat_client_not_configured'
    ask_id = _make_chat(env['user'], 'ask', filters={})
    response = client.post(f'/api/chats/{ask_id}/messages', json=valid)
    assert response.status_code == 503 and response.get_json()['code'] == 'chat_openrouter_not_configured'
    monkeypatch.setattr(chats_api.llm_config, 'is_configured', lambda role: True)

    active_id = _make_chat(env['user'], recording_id=env['rec'])
    _add_message(active_id, 1, 'assistant', 'partial', status='streaming')
    response = client.post(f'/api/chats/{active_id}/messages', json=valid)
    assert response.status_code == 409 and response.get_json()['code'] == 'turn_in_progress'
    assert len(_messages_for(active_id)) == 1

    assert calls == []
    assert _messages_for(chat_id) == []


def test_send_message_first_message_cap_is_checked_inside_transaction(env, monkeypatch):
    client = _client(env['user'])
    calls = _fake_answer_events(monkeypatch)
    occupied = _make_chat(env['user'], recording_id=env['rec'])
    draft = _make_chat(env['user'], recording_id=env['rec'])
    _add_message(occupied, 1, 'user', 'occupied')
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
    response = client.post(f'/api/chats/{draft}/messages', json={
        'message': 'First message?', 'client_message_id': 'client-id-0001'})
    assert response.status_code == 409
    assert response.get_json()['code'] == 'chat_limit_reached'
    assert calls == []
    assert _messages_for(draft) == []
    assert _chat_state(draft)['last_activity_at'] == _chat_state(draft)['created_at']

    # A chat that already has messages may still receive another turn.
    ok = client.post(f'/api/chats/{occupied}/messages', json={
        'message': 'Follow up?', 'client_message_id': 'client-id-0002'})
    assert ok.status_code == 200
    assert ok.mimetype == 'text/event-stream'
    assert len(calls) == 1
    leading = [m['chat'] for m in _sse(ok) if 'chat' in m][0]
    assert leading['seq'] == 2 and leading['assistant_seq'] == 3


def test_send_recording_stream_events_history_persistence_and_replay(env, monkeypatch):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    _add_message(chat_id, 1, 'user', 'earlier q')
    _add_message(chat_id, 2, 'assistant', 'earlier a', sources_json=json.dumps([
        {'n': 1, 'kind': 'segment', 'segment_index': 2, 'start_time': 1.0,
         'end_time': 2.0, 'speaker': 'Dana', 'verified': True}]))
    _add_message(chat_id, 3, 'assistant', 'failed answer', status='failed',
                 error_code='chat_error')
    _add_message(chat_id, 4, 'assistant', '   ', status='complete')
    with app.app_context():
        chat = db.session.get(AmbroseChat, chat_id)
        chat.citation_next = 3
        db.session.commit()
        old_activity = chat.last_activity_at

    events = [
        {'agent_step': {'id': 's1', 'name': 'search', 'status': 'running'}},
        {'source': {'marker': '[S1 "pricing"]', 'segment_index': 1,
                    'start_time': 1.0, 'end_time': 2.0, 'speaker': 'Dana',
                    'verified': True, 'quote': 'SECRET QUOTE'}},
        {'delta': 'We agreed [S1 "pricing"].'},
        {'agent_step': {'id': 's1', 'status': 'done'}},
        {'agent_summary': {'label': '1 step', 'line': 'searched', 'steps': 1}},
        {'search_mode': 'keyword'},
        {'end_of_stream': True},
    ]
    calls = []
    target_ids = []

    def factory(request):
        calls.append(request)
        target_ids.append(request.target.id)
        return iter(events)

    monkeypatch.setattr(chats_api, 'answer_events', factory)
    response = client.post(f'/api/chats/{chat_id}/messages', json={
        'message': '  What   did we decide?  ', 'client_message_id': 'client-id-0001'})
    assert response.status_code == 200
    assert response.mimetype == 'text/event-stream'
    payloads = _sse(response)

    assert len(calls) == 1
    request = calls[0]
    assert request.surface == 'saved_recording'
    assert target_ids == [env['rec']]
    assert request.question == 'What   did we decide?'
    assert request.filters is None and request.mode is None
    assert request.history == [
        {'role': 'user', 'content': 'earlier q'},
        {'role': 'assistant', 'content': 'earlier a', 'sources': [
            {'n': 1, 'segment_index': 2, 'start_time': 1.0, 'speaker': 'Dana'}]},
    ]

    leading = payloads[0]['chat']
    assert leading['title'] == 'What did we decide?'
    assert leading['title_source'] == 'auto'
    assert leading['seq'] == 5 and leading['assistant_seq'] == 6
    assert leading['user_message_id'] and leading['assistant_message_id']
    assert payloads[1:1 + len(events)] == events
    saved = payloads[-1]
    assert saved == {
        'saved': True, 'assistant_message_id': leading['assistant_message_id'],
        'status': 'complete', 'seq': 6}

    user_state = _message_state(leading['user_message_id'])
    assistant_state = _message_state(leading['assistant_message_id'])
    assert user_state['content'] == 'What   did we decide?'
    assert user_state['status'] == 'complete' and user_state['client_message_id'] == 'client-id-0001'
    assert assistant_state['content'] == 'We agreed [S1 "pricing"].'
    assert assistant_state['status'] == 'complete' and assistant_state['error_code'] is None
    assert assistant_state['keyword_search'] is True
    assert assistant_state['steps_label'] == '1 step'
    assert assistant_state['activity_summary'] == 'searched'
    assert assistant_state['agent_step_count'] == 1
    assert assistant_state['finished_at'] is not None
    assert json.loads(assistant_state['steps_json'])[0]['status'] == 'done'
    stored_sources = json.loads(assistant_state['sources_json'])
    assert stored_sources[0]['n'] == 3
    assert stored_sources[0]['segment_index'] == 1
    assert stored_sources[0]['marker'] == '[S1 "pricing"]'
    assert 'SECRET QUOTE' not in assistant_state['sources_json']
    chat_state = _chat_state(chat_id)
    assert chat_state['title'] == 'What did we decide?'
    assert chat_state['title_source'] == 'auto'
    assert chat_state['citation_next'] == 4
    assert chat_state['last_activity_at'] > old_activity
    assert chat_state['updated_at'] >= chat_state['last_activity_at']

    # Duplicate client_message_id replays without another model call.
    replay = client.post(f'/api/chats/{chat_id}/messages', json={
        'message': 'A different question?', 'client_message_id': 'client-id-0001'})
    assert replay.status_code == 200 and replay.is_json
    replay_body = replay.get_json()
    assert replay_body['replayed'] is True
    assert [m['role'] for m in replay_body['messages']] == ['user', 'assistant']
    assert replay_body['messages'][0]['content'] == 'What   did we decide?'
    assert replay_body['messages'][1]['content'] == 'We agreed [S1 "pricing"].'
    assert replay_body['chat']['id'] == chat_id
    assert len(calls) == 1

    # A duplicate is checked before the active-stream refusal and shows a partial.
    with app.app_context():
        assistant = db.session.get(AmbroseChatMessage, leading['assistant_message_id'])
        assistant.status = 'streaming'
        assistant.content = 'partial answer'
        assistant.finished_at = None
        db.session.commit()
    replay_partial = client.post(f'/api/chats/{chat_id}/messages', json={
        'message': 'Retry?', 'client_message_id': 'client-id-0001'})
    assert replay_partial.status_code == 200 and replay_partial.is_json
    assert replay_partial.get_json()['messages'][1]['status'] == 'streaming'
    assert replay_partial.get_json()['messages'][1]['content'] == 'partial answer'
    assert len(calls) == 1


def test_send_response_close_before_stream_finalizes_interrupted(env, monkeypatch):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    upstream_closed = {'value': False}

    class Upstream:
        def __iter__(self):
            yield {'delta': 'never read'}
            yield {'end_of_stream': True}

        def close(self):
            upstream_closed['value'] = True

    monkeypatch.setattr(chats_api, 'answer_events', lambda request: Upstream())
    response = client.post(f'/api/chats/{chat_id}/messages', json={
        'message': 'Will close early', 'client_message_id': 'client-id-close'}, buffered=False)
    assert response.status_code == 200
    rows = _messages_for(chat_id)
    assert len(rows) == 2
    assert _message_state(rows[1])['status'] == 'streaming'
    response.close()
    assistant = _message_state(rows[1])
    assert assistant['status'] == 'interrupted'
    assert assistant['finished_at'] is not None
    assert assistant['content'] == ''
    assert upstream_closed['value'] is True


def test_send_auto_title_cap_and_user_title_preserved(env, monkeypatch):
    client = _client(env['user'])
    _fake_answer_events(monkeypatch)
    auto_id = _make_chat(env['user'], recording_id=env['rec'])
    question = '  ' + ' '.join(['word'] * 40) + '  '
    response = client.post(f'/api/chats/{auto_id}/messages', json={
        'message': question, 'client_message_id': 'client-id-0001'})
    assert response.status_code == 200
    title = _chat_state(auto_id)['title']
    assert title and len(title) <= chats.AUTO_TITLE_MAX and '  ' not in title
    assert len(title) == chats.AUTO_TITLE_MAX
    assert _chat_state(auto_id)['title_source'] == 'auto'

    customer = _make_chat(env['user'], recording_id=env['rec'], title='Custom title')
    response = client.post(f'/api/chats/{customer}/messages', json={
        'message': 'Another question', 'client_message_id': 'client-id-0002'})
    assert response.status_code == 200
    assert _chat_state(customer)['title'] == 'Custom title'
    assert _chat_state(customer)['title_source'] == 'user'


def test_send_ask_history_filters_memory_and_compaction(env, monkeypatch):
    client = _client(env['user'])
    ask_id = _make_chat(env['user'], 'ask', title='Saved ask', title_source='auto',
                        filters={'filter_speakers': ['Dana'],
                                 'filter_recording_ids': [env['rec']]})
    _add_message(ask_id, 1, 'user', 'old question')
    _add_message(ask_id, 2, 'assistant', 'old answer', activity_summary='old search',
                 sources_json=json.dumps([
                     {'n': 1, 'kind': 'library', 'recording_id': env['rec'], 'seconds': 5}]))
    _add_message(ask_id, 3, 'user', 'newer question')
    _add_message(ask_id, 4, 'assistant', 'newer answer', activity_summary='new search',
                 sources_json=json.dumps([
                     {'n': 2, 'kind': 'segment', 'segment_index': 4, 'start_time': 7.0,
                      'speaker': 'Dana'}]))
    with app.app_context():
        ask = db.session.get(AmbroseChat, ask_id)
        ask.memory = 'old memory'
        ask.memory_start_seq = 2
        ask.context_usage = 10
        db.session.commit()

    events = [
        {'context_usage': 64},
        {'delta': 'Ask answer'},
        {'context_compacted': {'memory': 'm' * 25000, 'keep_last': 2}},
        {'conversation_memory': 'final memory'},
        {'end_of_stream': True},
    ]
    calls = _fake_answer_events(monkeypatch, events=events)
    response = client.post(f'/api/chats/{ask_id}/messages', json={
        'message': 'Latest question?', 'client_message_id': 'ask-client-0001'})
    assert response.status_code == 200 and response.mimetype == 'text/event-stream'
    payloads = _sse(response)
    assert payloads[0]['chat']['title'] == 'Saved ask'
    assert payloads[-1]['saved'] is True and payloads[-1]['status'] == 'complete'

    assert len(calls) == 1
    request = calls[0]
    assert request.surface == 'saved_ask' and request.target is None
    assert request.question == 'Latest question?'
    assert request.filters == {
        'filter_tags': [], 'filter_folders': [], 'filter_speakers': ['Dana'],
        'filter_recording_ids': [env['rec']], 'filter_date_from': None,
        'filter_date_to': None, 'conversation_memory': 'old memory',
    }
    assert request.history == [
        {'role': 'assistant', 'content': 'old answer', 'activity': 'old search',
         'sources': [{'n': 1, 'recording_id': env['rec']}]},
        {'role': 'user', 'content': 'newer question'},
        {'role': 'assistant', 'content': 'newer answer', 'activity': 'new search',
         'sources': [{'n': 2, 'segment_index': 4, 'start_time': 7.0, 'speaker': 'Dana'}]},
    ]
    state = _chat_state(ask_id)
    assert state['context_usage'] == 64
    assert state['memory'] == 'final memory'
    assert state['memory_start_seq'] == 3
    assert state['title'] == 'Saved ask'
    assistant_id = payloads[-1]['assistant_message_id']
    assistant = _message_state(assistant_id)
    assert assistant['content'] == 'Ask answer' and assistant['status'] == 'complete'
    assert assistant['sources_json'] == '[]'
    assert assistant['seq'] == 6


def test_saved_ask_message_keeps_stored_speaker_filter(env, monkeypatch):
    client = _client(env['user'])
    suffix = secrets.token_hex(4)
    alice_content = f'SAVEDASKALICE_{suffix}'
    bob_content = f'SAVEDASKBOB_{suffix}'
    with app.app_context():
        alice = Recording(user_id=env['user'], title=f'Alice call {suffix}',
                          status='COMPLETED', transcription=TRANSCRIPT, participants='Alice')
        bob = Recording(user_id=env['user'], title=f'Bob call {suffix}',
                        status='COMPLETED', transcription=TRANSCRIPT, participants='Bob')
        db.session.add_all([alice, bob])
        db.session.flush()
        alice_chunk = TranscriptChunk(
            recording_id=alice.id, user_id=env['user'], chunk_index=0,
            content=alice_content, start_time=0.0, end_time=4.0, speaker_name='Alice')
        bob_chunk = TranscriptChunk(
            recording_id=bob.id, user_id=env['user'], chunk_index=0,
            content=bob_content, start_time=0.0, end_time=4.0, speaker_name='Bob')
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

    monkeypatch.setattr(legacy_module, 'EMBEDDINGS_AVAILABLE', True)
    monkeypatch.setattr(legacy_module, 'semantic_search_chunks_many', search_se)
    monkeypatch.setattr(legacy_module, 'call_chat_completion', llm)
    try:
        chat_id = _make_chat(env['user'], 'ask', title='Filtered ask',
                             filters={'filter_speakers': ['Alice']})
        response = client.post(f'/api/chats/{chat_id}/messages', json={
            'message': 'What did Alice say?', 'client_message_id': 'filtered-ask-0001'})
        assert response.status_code == 200 and response.mimetype == 'text/event-stream'
        payloads = _sse(response)
        assert search_filters
        assert all(f.get('speaker_names') == ['Alice'] for f in search_filters), search_filters
        prompt = captured['system_prompt']
        assert alice_content in prompt
        assert bob_content not in prompt and 'Bob call' not in prompt
        assert any(f'/recordings/{alice_rec}' in event.get('delta', '') for event in payloads)
        assert all(f'/recordings/{bob_rec}' not in event.get('delta', '') for event in payloads)
        rows = _messages_for(chat_id)
        assistant = _message_state(rows[1])
        stored_sources = json.loads(assistant['sources_json'])
        assert [source['recording_id'] for source in stored_sources] == [alice_rec]
    finally:
        with app.app_context():
            db.session.rollback()
            AmbroseChatRecording.query.filter(
                AmbroseChatRecording.recording_id.in_([alice_rec, bob_rec])).delete(
                synchronize_session=False)
            TranscriptChunk.query.filter(
                TranscriptChunk.id.in_([alice_chunk_id, bob_chunk_id])).delete(
                synchronize_session=False)
            Recording.query.filter(
                Recording.id.in_([alice_rec, bob_rec])).delete(synchronize_session=False)
            db.session.commit()


def test_send_error_before_stream_finalizes_failed_and_returns_json(env, monkeypatch):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    _fake_answer_events(monkeypatch, error=RuntimeError('connection refused secret'))
    response = client.post(f'/api/chats/{chat_id}/messages', json={
        'message': 'Will fail?', 'client_message_id': 'client-id-0001'})
    assert response.status_code == 503
    assert response.is_json
    assert response.get_json()['code'] == 'llm_connection_failed'
    assert 'secret' not in response.get_data(as_text=True)
    messages = _messages_for(chat_id)
    assert len(messages) == 2
    user_state = _message_state(messages[0])
    assistant_state = _message_state(messages[1])
    assert user_state['role'] == 'user' and user_state['status'] == 'complete'
    assert assistant_state['role'] == 'assistant'
    assert assistant_state['status'] == 'failed'
    assert assistant_state['error_code'] == 'llm_connection_failed'
    assert assistant_state['finished_at'] is not None
    assert 'secret' not in json.dumps(assistant_state, default=str)

    generic_chat = _make_chat(env['user'], recording_id=env['rec'])
    _fake_answer_events(monkeypatch, error=ValueError('raw provider detail'))
    response = client.post(f'/api/chats/{generic_chat}/messages', json={
        'message': 'Will fail too?', 'client_message_id': 'client-id-0002'})
    assert response.status_code == 500 and response.is_json
    messages = _messages_for(generic_chat)
    assistant_state = _message_state(messages[1])
    assert assistant_state['status'] == 'failed'
    assert assistant_state['error_code'] == 'chat_error'
    assert 'raw provider detail' not in json.dumps(assistant_state, default=str)


def test_stop_message_validation_and_flags(env):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    streaming_id = _add_message(chat_id, 1, 'assistant', 'partial', status='streaming')
    terminal_id = _add_message(chat_id, 2, 'assistant', 'done', status='complete')
    user_id = _add_message(chat_id, 3, 'user', 'question')
    other_chat = _make_chat(env['other'], recording_id=env['other_rec'])
    foreign_msg = _add_message(other_chat, 1, 'assistant', 'other', status='streaming')
    url = f'/api/chats/{chat_id}/stop'

    assert client.post(url).status_code == 400
    assert client.post(url).get_json()['code'] == 'no_data_provided'
    for payload, code in [
        ({}, 'invalid_message'),
        ({'message_id': None}, 'invalid_message'),
        ({'message_id': 'abc'}, 'invalid_message'),
        ({'message_id': True}, 'invalid_message'),
        ({'message_id': 999999}, 'invalid_message'),
        ({'message_id': user_id}, 'invalid_message'),
        ({'message_id': foreign_msg}, 'invalid_message'),
        ({'message_id': streaming_id, 'extra': 1}, 'invalid_parameter'),
    ]:
        response = client.post(url, json=payload)
        assert response.status_code == 400, (payload, response.get_json())
        assert response.get_json()['code'] == code, (payload, response.get_json())
    assert _message_state(streaming_id)['stop_requested'] is False

    assert client.post('/api/chats/987654321/stop', json={'message_id': streaming_id}).status_code == 404
    assert client.post(f'/api/chats/{other_chat}/stop', json={'message_id': foreign_msg}).status_code == 404

    terminal = client.post(url, json={'message_id': terminal_id})
    assert terminal.status_code == 202
    assert terminal.get_json() == {'stopping': False, 'status': 'complete'}

    with app.app_context():
        old = datetime.utcnow() - timedelta(minutes=1)
        db.session.get(AmbroseChatMessage, streaming_id).updated_at = old
        db.session.commit()
        old_updated = db.session.get(AmbroseChatMessage, streaming_id).updated_at
    stopping = client.post(url, json={'message_id': streaming_id})
    assert stopping.status_code == 202
    assert stopping.get_json() == {
        'stopping': True, 'message_id': streaming_id, 'status': 'streaming'}
    # The time of the row is left alone: it shows that the process still runs.
    state = _message_state(streaming_id)
    assert state['stop_requested'] is True and state['updated_at'] == old_updated


def test_import_chat_sanitizes_sources_and_audits(env):
    client = _client(env['user'])
    with app.app_context():
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0
    assistant_content = ('We agreed [S3 "pricing is fixed"]. '
                         'See [Sales @ 01:00](/recordings/7?t=60).')
    payload = {
        'chats': [{
            'recording_id': env['rec'],
            'messages': [
                {'role': 'user', 'content': '  What did we decide?  ',
                 'html': '<b>ignored</b>', 'client_message_id': 'should-drop'},
                {'role': 'assistant', 'content': '  ' + assistant_content + '  ',
                 'activity': '  searched  ', 'html': '<i>x</i>',
                 'client_message_id': 'drop-too',
                 'sources': [
                     {'n': 4, 'kind': 'segment', 'segment_index': 3,
                      'start_time': 10.0, 'end_time': 12.0, 'speaker': 'Dana',
                      'verified': True, 'quote': 'pricing is fixed',
                      'marker': '[S3 "pricing is fixed"]', 'html': '<b>x</b>',
                      'unknown': 1, 'client_message_id': 'drop'},
                     {'n': 5, 'kind': 'segment', 'segment_index': 9,
                      'start_time': 20.0, 'speaker': 'Dana', 'verified': False,
                      'marker': '[S9 "not in content"]'},
                     {'n': 1, 'kind': 'library', 'recording_id': env['rec'],
                      'seconds': 60, 'title': 'injected', 'quote': 'injected',
                      'marker': 'injected', 'html': '<b>x</b>'},
                     {'n': 0, 'kind': 'library', 'recording_id': env['rec']},
                     {'n': 6, 'kind': 'library', 'recording_id': 'bad'},
                     {'n': 7, 'kind': 'unknown', 'segment_index': 3},
                 ]},
            ],
        }],
    }
    response = client.post('/api/chats/import', json=payload)
    assert response.status_code == 200
    body = response.get_json()
    assert body['imported'] == 1 and body['skipped'] == 0 and body['errors'] == []
    assert len(body['chats']) == 1
    summary = body['chats'][0]
    assert summary['kind'] == 'recording' and summary['recording_id'] == env['rec']
    assert summary['title'] == 'What did we decide?'
    assert summary['title_source'] == 'auto' and summary['message_count'] == 2
    chat_id = summary['id']

    state = _chat_state(chat_id)
    assert state['citation_next'] == 5
    assert state['created_at'] is not None and state['last_activity_at'] is not None
    messages = _messages_for(chat_id)
    assert len(messages) == 2
    user_msg = _message_state(messages[0])
    assistant_msg = _message_state(messages[1])
    assert user_msg['seq'] == 1 and user_msg['role'] == 'user'
    assert user_msg['content'] == 'What did we decide?'
    assert user_msg['status'] == 'complete' and user_msg['client_message_id'] is None
    assert assistant_msg['seq'] == 2 and assistant_msg['role'] == 'assistant'
    assert assistant_msg['content'] == assistant_content
    assert assistant_msg['status'] == 'complete'
    assert assistant_msg['activity_summary'] == 'searched'
    assert assistant_msg['client_message_id'] is None
    assert assistant_msg['sources_json'] is not None
    sources = json.loads(assistant_msg['sources_json'])
    assert len(sources) == 2
    assert sources[0] == {
        'n': 4, 'kind': 'segment', 'segment_index': 3, 'start_time': 10.0,
        'end_time': 12.0, 'speaker': 'Dana', 'verified': True,
        'marker': '[S3 "pricing is fixed"]'}
    assert sources[1] == {
        'n': 1, 'kind': 'library', 'recording_id': env['rec'], 'seconds': 60}
    for source in sources:
        assert 'html' not in source and 'title' not in source
        assert 'client_message_id' not in source

    with app.app_context():
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'chat.imported').all()
        assert len(rows) == 1
        details = rows[0].details if isinstance(rows[0].details, dict) else json.loads(rows[0].details)
        assert details == {'count': 1, 'messages': 2, 'skipped': 0}
        assert 'pricing' not in json.dumps(details)


def test_ask_chat_folder_filter_stored_while_folders_disabled(env):
    from src.models import SystemSetting
    with app.app_context():
        previous = SystemSetting.get_setting('enable_folders', False)
        SystemSetting.set_setting('enable_folders', 'false', setting_type='boolean')
    try:
        client = _client(env['user'])
        response = client.post('/api/chats', json={
            'kind': 'ask', 'filters': {'filter_folders': [42]}})
        assert response.status_code == 201
        chat = response.get_json()['chat']
        assert chat['filters']['filter_folders'] == [42]
        with app.app_context():
            stored = json.loads(_chat_state(chat['id'])['filters_json'])
        assert stored['filter_folders'] == [42]
        patched = client.patch(f"/api/chats/{chat['id']}", json={
            'filters': {'filter_folders': [42, 43]}})
        assert patched.status_code == 200
        assert patched.get_json()['chat']['filters']['filter_folders'] == [42, 43]
        with app.app_context():
            SystemSetting.set_setting('enable_folders', 'true', setting_type='boolean')
        reopened = client.get(f"/api/chats/{chat['id']}")
        assert reopened.status_code == 200
        assert reopened.get_json()['chat']['filters']['filter_folders'] == [42, 43]
    finally:
        with app.app_context():
            SystemSetting.set_setting(
                'enable_folders', 'true' if previous else 'false', setting_type='boolean')


def test_import_partial_skip_caps_and_validation(env, monkeypatch):
    client = _client(env['user'])
    valid_chat = {
        'recording_id': env['rec'],
        'messages': [
            {'role': 'user', 'content': 'First?'},
            {'role': 'assistant', 'content': 'First answer'},
        ],
    }
    with app.app_context():
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0
    payload = {'chats': [
        valid_chat,
        {'recording_id': env['other_rec'], 'messages': valid_chat['messages']},
        {'recording_id': env['rec'], 'messages': [{'role': 'user', 'content': 'only'}]},
        {'recording_id': env['rec'], 'messages': [
            {'role': 'user', 'content': 'missing answer'}]},
        {'recording_id': env['rec'], 'messages': [
            {'role': 'assistant', 'content': 'wrong order'},
            {'role': 'user', 'content': 'wrong order'}]},
        {'recording_id': env['rec'], 'messages': [
            {'role': 'user', 'content': '   '},
            {'role': 'assistant', 'content': 'blank'}]},
        {'recording_id': env['rec'], 'messages': [
            {'role': 'user', 'content': 'x' * 100001},
            {'role': 'assistant', 'content': 'y'}]},
    ]}
    response = client.post('/api/chats/import', json=payload)
    assert response.status_code == 200
    body = response.get_json()
    assert body['imported'] == 1 and body['skipped'] == 6
    assert body['errors'] == [
        {'index': 1, 'code': 'recording_not_found'},
        {'index': 2, 'code': 'invalid_parameter'},
        {'index': 3, 'code': 'invalid_parameter'},
        {'index': 4, 'code': 'invalid_parameter'},
        {'index': 5, 'code': 'invalid_parameter'},
        {'index': 6, 'code': 'invalid_parameter'},
    ]
    assert len(body['chats']) == 1
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 1
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'chat.imported').all()
        assert len(rows) == 1
        details = rows[0].details if isinstance(rows[0].details, dict) else json.loads(rows[0].details)
        assert details == {'count': 1, 'messages': 2, 'skipped': 6}

    malformed_requests = [
        ({}, 'invalid_parameter'),
        ({'chats': []}, 'invalid_parameter'),
        ({'chats': 'not-a-list'}, 'invalid_parameter'),
        ({'chats': [1]}, 'invalid_parameter'),
        ({'chats': [dict(valid_chat, title='No title')]}, 'invalid_parameter'),
        ({'chats': [valid_chat], 'extra': 1}, 'invalid_parameter'),
        ({'chats': [valid_chat] * 21}, 'invalid_parameter'),
        ({'chats': [dict(valid_chat, recording_id='bad')]}, None),
        ({'chats': [{'recording_id': 0, 'messages': valid_chat['messages']}]}, None),
        ({'chats': [{'recording_id': env['rec'], 'messages': 'bad'}]}, None),
    ]
    for request_payload, top_code in malformed_requests:
        response = client.post('/api/chats/import', json=request_payload)
        if top_code is None:
            assert response.status_code == 200
            assert response.get_json()['skipped'] == 1
            assert response.get_json()['errors'] == [{'index': 0, 'code': 'invalid_parameter'}]
        else:
            assert response.status_code == 400, request_payload
            assert response.get_json()['code'] == top_code

    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
    capped = client.post('/api/chats/import', json={'chats': [valid_chat]})
    assert capped.status_code == 200
    capped_body = capped.get_json()
    assert capped_body['imported'] == 0 and capped_body['skipped'] == 1
    assert capped_body['errors'] == [{'index': 0, 'code': 'chat_limit_reached'}]
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 1


def test_import_skips_not_authorized_refusal(env, monkeypatch):
    import src.services.recording_access as recording_access
    monkeypatch.setattr(
        recording_access, 'authorized',
        lambda *args, **kwargs: (
            None, recording_access.AccessRefusal('permission_denied', 403)))
    client = _client(env['user'])
    response = client.post('/api/chats/import', json={'chats': [{
        'recording_id': env['rec'],
        'messages': [
            {'role': 'user', 'content': 'Not allowed?'},
            {'role': 'assistant', 'content': 'Refused answer.'},
        ],
    }]})
    assert response.status_code == 200
    body = response.get_json()
    assert body['imported'] == 0 and body['skipped'] == 1
    assert body['chats'] == []
    assert body['errors'] == [{'index': 0, 'code': 'not_authorized'}]
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 0


def test_import_shared_recording_viewer_succeeds(env, monkeypatch):
    monkeypatch.setattr('src.services.recording_access.sharing_enabled', lambda: True)
    client = _client(env['user'])
    response = client.post('/api/chats/import', json={'chats': [{
        'recording_id': env['shared_rec'],
        'messages': [
            {'role': 'user', 'content': 'Shared question?'},
            {'role': 'assistant', 'content': 'Shared answer.'},
        ],
    }]})
    assert response.status_code == 200
    body = response.get_json()
    assert body['imported'] == 1 and body['skipped'] == 0
    assert body['errors'] == []
    assert len(body['chats']) == 1
    assert body['chats'][0]['recording_id'] == env['shared_rec']
    with app.app_context():
        assert AmbroseChat.query.filter_by(user_id=env['user']).count() == 1


def test_shared_recording_viewer_can_create_chat(env, monkeypatch):
    monkeypatch.setattr('src.services.recording_access.sharing_enabled', lambda: True)
    client = _client(env['user'])
    response = client.post('/api/chats', json={
        'kind': 'recording', 'recording_id': env['shared_rec']})
    assert response.status_code == 201
    chat = response.get_json()['chat']
    assert chat['recording_id'] == env['shared_rec']
    listed = client.get(f'/api/chats?recording_id={env["shared_rec"]}')
    assert listed.status_code == 200
    assert [item['id'] for item in listed.get_json()['chats']] == []


def test_send_malformed_stored_ask_filters_refused_without_messages(env, monkeypatch):
    client = _client(env['user'])
    calls = _fake_answer_events(monkeypatch)
    chat_id = _make_chat(env['user'], 'ask', filters={})
    url = f'/api/chats/{chat_id}/messages'
    cases = [
        (json.dumps({'filter_date_from': 'not-a-date'}), 'invalid_filter_date'),
        (json.dumps({'filter_speakers': [1]}), 'invalid_speaker_names'),
        (json.dumps({'filter_recording_ids': ['bad']}), 'invalid_recording_ids_list'),
        (json.dumps({'filter_tags': 'not-a-list'}), 'invalid_tag_ids'),
    ]
    for raw_filters, expected_code in cases:
        with app.app_context():
            chat = db.session.get(AmbroseChat, chat_id)
            chat.filters_json = raw_filters
            db.session.commit()
        response = client.post(url, json={
            'message': 'Question?', 'client_message_id': 'client-id-0001'})
        assert response.status_code == 400, (raw_filters, response.get_json())
        assert response.get_json()['code'] == expected_code
        assert _messages_for(chat_id) == []
        assert _chat_state(chat_id)['title'] is None
    assert calls == []


@pytest.mark.parametrize('error_name', ['integrity', 'operational'])
@pytest.mark.parametrize('active', [True, False])
def test_send_sqlite_commit_race_with_or_without_active_stream(env, monkeypatch, error_name, active):
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError, OperationalError
    from sqlalchemy.orm import Session as OrmSession

    client = _client(env['user'])
    calls = _fake_answer_events(monkeypatch)
    chat_id = _make_chat(env['user'], recording_id=env['rec'])
    seed_id = _add_message(chat_id, 1, 'assistant', 'seed', status='complete')
    url = f'/api/chats/{chat_id}/messages'
    original_commit = OrmSession.commit
    commits = {'count': 0}

    def fail_first_commit(self):
        commits['count'] += 1
        if commits['count'] == 1:
            if active:
                with db.engine.begin() as connection:
                    connection.execute(text(
                        "UPDATE ambrose_chat_message SET status='streaming' WHERE id=:message_id"),
                        {'message_id': seed_id})
            if error_name == 'integrity':
                raise IntegrityError('INSERT', {}, Exception('duplicate client_message_id'))
            raise OperationalError('UPDATE', {}, Exception('database is locked'))
        return original_commit(self)

    monkeypatch.setattr(OrmSession, 'commit', fail_first_commit)
    response = client.post(url, json={
        'message': 'Concurrent question?', 'client_message_id': 'client-id-0001'})
    if active:
        assert response.status_code == 409
        assert response.get_json()['code'] == 'turn_in_progress'
        assert calls == []
        assert _messages_for(chat_id) == [seed_id]
    else:
        # The second try stores the question.
        assert response.status_code == 200
        assert _sse(response)[-1]['status'] == 'complete'
        assert len(calls) == 1 and len(_messages_for(chat_id)) == 3


def test_stop_owner_chat_when_recording_is_inaccessible(env):
    client = _client(env['user'])
    chat_id = _make_chat(env['user'], recording_id=env['other_rec'])
    streaming_id = _add_message(chat_id, 1, 'assistant', 'partial', status='streaming')
    response = client.post(f'/api/chats/{chat_id}/stop', json={'message_id': streaming_id})
    assert response.status_code == 202
    assert response.get_json() == {
        'stopping': True, 'message_id': streaming_id, 'status': 'streaming'}
    assert _message_state(streaming_id)['stop_requested'] is True


def test_import_source_n_bounds_and_citation_next(env):
    from src.utils.request_body import DB_INT_MAX
    client = _client(env['user'])
    payload = {'chats': [
        {
            'recording_id': env['rec'],
            'messages': [
                {'role': 'user', 'content': 'Allowed maximum bound'},
                {'role': 'assistant', 'content': 'Answer one',
                 'sources': [
                     {'n': DB_INT_MAX - 1, 'kind': 'library', 'recording_id': env['rec']},
                     {'n': DB_INT_MAX, 'kind': 'library', 'recording_id': env['rec']},
                     {'n': DB_INT_MAX + 1, 'kind': 'library', 'recording_id': env['rec']},
                 ]},
            ],
        },
        {
            'recording_id': env['rec'],
            'messages': [
                {'role': 'user', 'content': 'Over bound only'},
                {'role': 'assistant', 'content': 'Answer two',
                 'sources': [
                     {'n': DB_INT_MAX, 'kind': 'segment', 'segment_index': 1},
                     {'n': DB_INT_MAX + 999, 'kind': 'library', 'recording_id': env['rec']},
                 ]},
            ],
        },
    ]}
    response = client.post('/api/chats/import', json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body['imported'] == 2 and body['skipped'] == 0 and body['errors'] == []
    max_chat, over_chat = body['chats']
    max_messages = _messages_for(max_chat['id'])
    stored_max = json.loads(_message_state(max_messages[1])['sources_json'])
    assert stored_max == [{
        'n': DB_INT_MAX - 1, 'kind': 'library', 'recording_id': env['rec'], 'seconds': None}]
    over_messages = _messages_for(over_chat['id'])
    stored_over = json.loads(_message_state(over_messages[1])['sources_json'])
    assert stored_over == []
    assert _chat_state(max_chat['id'])['citation_next'] == DB_INT_MAX
    assert _chat_state(over_chat['id'])['citation_next'] == 1


def test_import_commit_failure_rolls_back_and_audits_other_chats(env, monkeypatch, caplog):
    from sqlalchemy.orm import Session as OrmSession

    caplog.set_level(logging.ERROR, logger='src.services.ambrose_chat_import')
    client = _client(env['user'])
    with app.app_context():
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0
    payload = {'chats': [
        {
            'recording_id': env['rec'],
            'messages': [
                {'role': 'user', 'content': 'Failed question content'},
                {'role': 'assistant', 'content': 'Failed answer content'},
            ],
        },
        {
            'recording_id': env['rec'],
            'messages': [
                {'role': 'user', 'content': 'Imported question'},
                {'role': 'assistant', 'content': 'Imported answer'},
            ],
        },
    ]}
    original_commit = OrmSession.commit
    commits = {'count': 0}

    def fail_first_commit(self):
        commits['count'] += 1
        if commits['count'] == 1:
            raise RuntimeError('secret commit detail')
        return original_commit(self)

    monkeypatch.setattr(OrmSession, 'commit', fail_first_commit)
    response = client.post('/api/chats/import', json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body['imported'] == 1 and body['skipped'] == 1
    assert body['errors'] == [{'index': 0, 'code': 'unexpected_error'}]
    assert len(body['chats']) == 1
    assert body['chats'][0]['title'] == 'Imported question'
    assert commits['count'] >= 1

    with app.app_context():
        chats = AmbroseChat.query.filter_by(user_id=env['user']).all()
        assert [chat.title for chat in chats] == ['Imported question']
        assert AmbroseChatMessage.query.filter(
            AmbroseChatMessage.content.like('Failed%')).count() == 0
        imported_id = body['chats'][0]['id']
        assert len(_messages_for(imported_id)) == 2
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'chat.imported').all()
        assert len(rows) == 1
        details = rows[0].details if isinstance(rows[0].details, dict) else json.loads(rows[0].details)
        assert details == {'count': 1, 'messages': 2, 'skipped': 1}
    messages = [record.getMessage() for record in caplog.records]
    assert any(message.endswith('RuntimeError') and f'user {env["user"]}' in message
               for message in messages)
    assert 'secret commit detail' not in caplog.text


def test_import_audit_failure_is_logged_by_type_only(env, monkeypatch, caplog):
    from src.services import audit as audit_service

    caplog.set_level(logging.ERROR, logger='src.services.ambrose_chat_import')
    client = _client(env['user'])
    with app.app_context():
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0

    def fail_audit(*args, **kwargs):
        raise RuntimeError('secret audit detail')

    monkeypatch.setattr(audit_service, 'record_in_tx', fail_audit)
    response = client.post('/api/chats/import', json={'chats': [{
        'recording_id': env['rec'],
        'messages': [
            {'role': 'user', 'content': 'Audit failure question'},
            {'role': 'assistant', 'content': 'Audit failure answer'},
        ],
    }]})
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body['imported'] == 1 and body['skipped'] == 0 and body['errors'] == []
    chat_id = body['chats'][0]['id']
    with app.app_context():
        assert db.session.get(AmbroseChat, chat_id) is not None
        assert len(_messages_for(chat_id)) == 2
        assert AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'chat.imported').count() == 0
    messages = [record.getMessage() for record in caplog.records]
    assert 'Saved Ambrose chat import audit failed: RuntimeError' in messages
    assert 'secret audit detail' not in caplog.text


def test_saved_chat_routes_absent_from_api_v1_and_openapi():
    saved_rules = [rule for rule in app.url_map.iter_rules()
                   if rule.rule == '/api/chats' or rule.rule.startswith('/api/chats/')]
    assert saved_rules
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith('/api/v1'):
            assert '/chats' not in rule.rule, rule.rule
    with app.test_request_context():
        from src.api.api_v1 import _openapi_with_scopes
        spec = _openapi_with_scopes()
    assert not [path for path in spec['paths'] if 'chats' in path]
