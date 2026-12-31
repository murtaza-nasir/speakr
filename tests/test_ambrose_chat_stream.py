"""ChatTurnRecorder: streaming persistence, stop, caps, memory, and metadata."""

import json
import secrets
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.app import app
from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage, Recording, User
from src.services import ambrose_chat_stream as stream_mod
from src.services import ambrose_chats as chats
from src.services.ambrose_chat_stream import ChatTurnRecorder

TRANSCRIPT = json.dumps([{'start': 0.0, 'end': 4.0, 'text': 'We discussed pricing.'}])


@pytest.fixture
def world():
    with app.app_context():
        tag = secrets.token_hex(4)
        user = User(username=f'stream_{tag}', email=f'stream_{tag}@local.test',
                    password='x', keep_chat_history=True)
        db.session.add(user)
        db.session.flush()
        rec = Recording(user_id=user.id, title='Meeting', status='COMPLETED',
                        transcription=TRANSCRIPT)
        db.session.add(rec)
        db.session.commit()
        ids = {'user': user.id, 'recording': rec.id}
    yield ids
    with app.app_context():
        db.session.rollback()
        chat_ids = [row.id for row in AmbroseChat.query.filter_by(user_id=ids['user']).all()]
        if chat_ids:
            AmbroseChatMessage.query.filter(
                AmbroseChatMessage.chat_id.in_(chat_ids)).delete(synchronize_session=False)
            AmbroseChat.query.filter(
                AmbroseChat.id.in_(chat_ids)).delete(synchronize_session=False)
        Recording.query.filter_by(id=ids['recording']).delete(synchronize_session=False)
        User.query.filter_by(id=ids['user']).delete(synchronize_session=False)
        db.session.commit()


class FakeEvents:
    """An upstream event iterator that remembers being closed."""

    def __init__(self, events):
        self._events = list(events)
        self.closed = False

    def __iter__(self):
        try:
            for event in self._events:
                if isinstance(event, BaseException):
                    raise event
                yield event
        finally:
            self.closed = True

    def close(self):
        self.closed = True


def _old_stamp():
    return datetime.utcnow() - timedelta(minutes=5)


def _make_chat(world, kind='recording', title='Saved', title_source='auto',
               citation_next=1, **fields):
    with app.app_context():
        old = _old_stamp()
        chat = AmbroseChat(
            user_id=world['user'], kind=kind,
            recording_id=world['recording'] if kind == 'recording' else None,
            title=title, title_source=title_source, citation_next=citation_next,
            created_at=old, updated_at=old, last_activity_at=old, **fields)
        db.session.add(chat)
        db.session.commit()
        return chat.id


def _add_turn(chat_id, user_seq=1, assistant_seq=2, user_content='question',
              assistant_content='', assistant_status='streaming', stop_requested=False,
              user_status='complete', client_message_id=None, sources_json=None):
    with app.app_context():
        old = _old_stamp()
        user = AmbroseChatMessage(
            chat_id=chat_id, seq=user_seq, role='user', content=user_content,
            status=user_status, client_message_id=client_message_id,
            created_at=old, updated_at=old, finished_at=old)
        assistant = AmbroseChatMessage(
            chat_id=chat_id, seq=assistant_seq, role='assistant',
            content=assistant_content, status=assistant_status, thinking='',
            keyword_search=False, stop_requested=stop_requested,
            sources_json=sources_json, created_at=old, updated_at=old)
        db.session.add_all([user, assistant])
        db.session.commit()
        return user.id, assistant.id


def _add_row(chat_id, seq, role, content='', status='complete', **extra):
    with app.app_context():
        row = AmbroseChatMessage(
            chat_id=chat_id, seq=seq, role=role, content=content, status=status, **extra)
        db.session.add(row)
        db.session.commit()
        return row.id


def _read_chat(chat_id):
    with app.app_context():
        chat = db.session.get(AmbroseChat, chat_id)
        if chat is None:
            return None
        return SimpleNamespace(
            id=chat.id, title=chat.title, title_source=chat.title_source,
            citation_next=chat.citation_next, context_usage=chat.context_usage,
            memory=chat.memory, memory_start_seq=chat.memory_start_seq,
            stale_at=chat.stale_at, stale_reason=chat.stale_reason,
            last_activity_at=chat.last_activity_at, updated_at=chat.updated_at,
            created_at=chat.created_at)


def _read_message(message_id):
    with app.app_context():
        message = db.session.get(AmbroseChatMessage, message_id)
        if message is None:
            return None
        return SimpleNamespace(
            id=message.id, chat_id=message.chat_id, seq=message.seq,
            role=message.role, content=message.content, status=message.status,
            error_code=message.error_code, thinking=message.thinking,
            steps_json=message.steps_json, steps_label=message.steps_label,
            activity_summary=message.activity_summary,
            agent_step_count=message.agent_step_count,
            keyword_search=message.keyword_search, sources_json=message.sources_json,
            stop_requested=message.stop_requested, client_message_id=message.client_message_id,
            created_at=message.created_at, updated_at=message.updated_at,
            finished_at=message.finished_at)


def _messages(chat_id):
    with app.app_context():
        return [row.id for row in AmbroseChatMessage.query.filter_by(
            chat_id=chat_id).order_by(AmbroseChatMessage.seq.asc()).all()]


def _recorder(world, chat_id, assistant_id, kind='recording', **kwargs):
    options = {
        'prior_citation_next': kwargs.pop('prior_citation_next', 1),
        'user_seq': kwargs.pop('user_seq', 1),
        'assistant_seq': kwargs.pop('assistant_seq', 2),
        'title': kwargs.pop('title', 'Saved'),
        'title_source': kwargs.pop('title_source', 'auto'),
    }
    if 'user_message_id' in kwargs:
        options['user_message_id'] = kwargs.pop('user_message_id')
    options.update(kwargs)
    return ChatTurnRecorder(app, chat_id, assistant_id, world['user'], kind, **options)


def _collect(recorder, events):
    return list(recorder.wrap(events))


def test_normal_stream_persists_content_steps_sources_and_saved_event(world):
    chat_id = _make_chat(world, title='Saved', title_source='auto', citation_next=1)
    user_id, assistant_id = _add_turn(chat_id)
    old_chat = _read_chat(chat_id)

    events = [
        {'agent_step': {'id': 's1', 'name': 'search', 'tool': 'search',
                        'label': 'L' * 200, 'detail': 'D' * 400, 'status': 'running'}},
        {'agent_step': {'id': 's1', 'status': 'done'}},
        {'agent_step': {'id': 's2', 'name': 'read', 'status': 'running'}},
        {'agent_step': {'id': 7, 'name': 'numeric-id'}},
        {'agent_step': {'name': 'missing-id'}},
        {'thinking': 't' * 70000},
        {'search_mode': 'keyword', 'degraded_reason': 'embedding_api_unavailable'},
        {'source': {'marker': '[S1 "pricing"]', 'segment_index': 1,
                    'start_time': 1.5, 'end_time': 2.5, 'speaker': 'Dana',
                    'verified': True, 'quote': 'SECRET QUOTE'}},
        {'delta': 'See [S1 "pricing"] and [S2 "second"].'},
        {'source': {'marker': '[S2 "second"]', 'segment_index': None}},
        {'delta': ' Then [Meeting @ 1:00](/recordings/9?t=60).'},
        {'agent_summary': {'label': 'L' * 150, 'line': 'line ' * 80, 'steps': 3}},
        {'end_of_stream': True, 'truncated': False},
    ]
    fake = FakeEvents(events)
    recorder = _recorder(world, chat_id, assistant_id)
    out = _collect(recorder, fake)

    assert out[0] == {'chat': {
        'id': chat_id, 'title': 'Saved', 'title_source': 'auto',
        'seq': 1, 'assistant_seq': 2, 'user_message_id': user_id,
        'assistant_message_id': assistant_id}}
    assert out[1:1 + len(events)] == events
    assert out[-1] == {
        'saved': True, 'assistant_message_id': assistant_id,
        'status': 'complete', 'seq': 2}
    assert len(out) == len(events) + 2
    assert fake.closed is True

    assistant = _read_message(assistant_id)
    assert assistant.status == 'complete' and assistant.error_code is None
    assert assistant.content == (
        'See [S1 "pricing"] and [S2 "second"]. Then [Meeting @ 1:00](/recordings/9?t=60).')
    assert len(assistant.thinking) == stream_mod.MAX_THINKING_CHARS == 64000
    assert assistant.keyword_search is True
    assert assistant.steps_label == 'L' * stream_mod.MAX_STEPS_LABEL
    assert len(assistant.activity_summary) == stream_mod.MAX_ACTIVITY_SUMMARY == 240
    assert assistant.agent_step_count == 3
    assert assistant.finished_at is not None
    steps = json.loads(assistant.steps_json)
    assert [step['id'] for step in steps] == ['s1', 's2', 7]
    assert steps[0]['status'] == 'done' and steps[0]['label'] == 'L' * 160
    assert steps[0]['detail'] == 'D' * 300
    assert steps[1]['status'] == 'done'
    sources = json.loads(assistant.sources_json)
    assert [entry['n'] for entry in sources] == [1, 2, 3]
    assert sources[0] == {
        'n': 1, 'kind': 'segment', 'segment_index': 1, 'start_time': 1.5,
        'end_time': 2.5, 'speaker': 'Dana', 'verified': True,
        'quote_hash': chats.quote_hash('pricing')}
    assert sources[1] == {
        'n': 2, 'kind': 'segment', 'segment_index': None, 'start_time': None,
        'end_time': None, 'speaker': None, 'verified': False,
        'quote_hash': chats.quote_hash('second')}
    assert sources[2] == {
        'n': 3, 'kind': 'library', 'recording_id': 9, 'seconds': 60}
    assert 'SECRET QUOTE' not in assistant.sources_json
    assert '"quote"' not in assistant.sources_json
    assert '"marker"' not in assistant.sources_json

    chat = _read_chat(chat_id)
    assert chat.citation_next == 4
    assert chat.title == 'Saved' and chat.title_source == 'auto'
    assert chat.last_activity_at == old_chat.last_activity_at
    assert chat.updated_at > old_chat.updated_at


def test_citation_numbers_continue_and_prior_defaults_to_chat_column(world):
    chat_id = _make_chat(world, citation_next=7)
    user_id, assistant_id = _add_turn(chat_id)
    events = [
        {'source': {'marker': '[S3 "fixed"]', 'segment_index': 3,
                    'start_time': 10.0, 'speaker': 'Dana', 'verified': True}},
        {'delta': 'Done [S3 "fixed"].'},
        {'end_of_stream': True},
    ]
    recorder = ChatTurnRecorder(
        app, chat_id, assistant_id, world['user'], 'recording',
        prior_citation_next=None, user_message_id=user_id, user_seq=1,
        assistant_seq=2, title='Saved', title_source='auto')
    out = _collect(recorder, FakeEvents(events))
    assert out[-1]['status'] == 'complete'
    sources = json.loads(_read_message(assistant_id).sources_json)
    assert sources[0]['n'] == 7
    assert sources[0]['segment_index'] == 3
    assert sources[0]['quote_hash'] == chats.quote_hash('fixed')
    assert _read_chat(chat_id).citation_next == 8


def test_partial_flush_on_pending_chars_and_interval(world, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(stream_mod, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    old_chat = _read_chat(chat_id)
    events = [
        {'delta': 'a' * 1999},
        {'delta': 'b'},
        {'delta': 'c'},
        {'end_of_stream': True},
    ]
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    gen = recorder.wrap(FakeEvents(events))

    leading = next(gen)
    assert 'chat' in leading
    assert _read_message(assistant_id).content == ''
    assert _read_message(assistant_id).status == 'streaming'

    first = next(gen)
    assert first == {'delta': 'a' * 1999}
    assert _read_message(assistant_id).content == ''
    assert _read_chat(chat_id).updated_at == old_chat.updated_at

    second = next(gen)
    assert second == {'delta': 'b'}
    assert _read_message(assistant_id).content == 'a' * 1999 + 'b'
    assert _read_message(assistant_id).status == 'streaming'
    assert _read_chat(chat_id).updated_at > old_chat.updated_at
    assert _read_chat(chat_id).last_activity_at == old_chat.last_activity_at

    clock[0] = 101.0
    third = next(gen)
    assert third == {'delta': 'c'}
    assert _read_message(assistant_id).content == 'a' * 1999 + 'bc'

    terminal = next(gen)
    assert terminal == {'end_of_stream': True}
    assert _read_message(assistant_id).status == 'streaming'
    assert _read_chat(chat_id).last_activity_at == old_chat.last_activity_at

    saved = next(gen)
    assert saved['saved'] is True and saved['status'] == 'complete'
    assistant = _read_message(assistant_id)
    assert assistant.status == 'complete'
    assert assistant.content == 'a' * 1999 + 'bc'
    assert assistant.finished_at is not None
    with pytest.raises(StopIteration):
        next(gen)


def test_content_cap_becomes_truncated_with_storage_limit(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    events = [
        {'delta': 'x' * 150000},
        {'delta': 'y' * 60000},
        {'end_of_stream': True},
    ]
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    out = _collect(recorder, FakeEvents(events))
    assert out[0]['chat']['assistant_seq'] == 2
    assert out[1] == events[0] and out[2] == events[1]
    assert out[-1] == {
        'saved': True, 'assistant_message_id': assistant_id,
        'status': 'truncated', 'seq': 2}
    assistant = _read_message(assistant_id)
    assert assistant.status == 'truncated'
    assert assistant.error_code == 'storage_limit'
    assert len(assistant.content) == stream_mod.MAX_CONTENT_CHARS == 200000
    assert assistant.content == 'x' * 150000 + 'y' * 50000


def test_provider_truncation_marks_truncated_only_when_content_exists(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    events = [
        {'delta': 'partial'},
        {'end_of_stream': True, 'finish_reason': 'length', 'truncated': True},
    ]
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    out = _collect(recorder, FakeEvents(events))
    assert out[-1]['status'] == 'truncated'
    assistant = _read_message(assistant_id)
    assert assistant.status == 'truncated' and assistant.error_code is None
    assert assistant.content == 'partial'
    assert 'warning' not in assistant.content.lower()

    empty_chat = _make_chat(world)
    _, empty_assistant = _add_turn(empty_chat)
    recorder = _recorder(world, empty_chat, empty_assistant, user_message_id=None)
    out = _collect(recorder, FakeEvents([
        {'end_of_stream': True, 'truncated': True}]))
    assert out[-1]['status'] == 'complete'
    assert _read_message(empty_assistant).status == 'complete'


def test_stop_requested_before_stream_and_during_stream(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id, stop_requested=True)
    fake = FakeEvents([{'delta': 'never'}])
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    out = _collect(recorder, fake)
    assert len(out) == 2 and 'chat' in out[0] and out[1]['saved'] is True
    assert out[1]['status'] == 'stopped'
    assert fake.closed is True
    assistant = _read_message(assistant_id)
    assert assistant.status == 'stopped' and assistant.content == ''
    assert assistant.finished_at is not None

    chat2 = _make_chat(world)
    old_chat2 = _read_chat(chat2)
    user2, assistant2 = _add_turn(chat2)
    fake2 = FakeEvents([
        {'delta': 'one'},
        {'delta': 'two'},
        {'end_of_stream': True},
    ])
    recorder2 = _recorder(world, chat2, assistant2, user_message_id=user2)
    gen = recorder2.wrap(fake2)
    assert 'chat' in next(gen)
    assert next(gen) == {'delta': 'one'}
    with app.app_context():
        row = db.session.get(AmbroseChatMessage, assistant2)
        row.stop_requested = True
        db.session.commit()
    saved = next(gen)
    assert saved['saved'] is True and saved['status'] == 'stopped'
    assert fake2.closed is True
    with pytest.raises(StopIteration):
        next(gen)
    assistant = _read_message(assistant2)
    assert assistant.status == 'stopped' and assistant.content == 'one'
    assert _read_chat(chat2).last_activity_at == old_chat2.last_activity_at


def test_client_abort_and_db_stop_at_finalize(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    fake = FakeEvents([{'delta': 'partial'}, {'delta': 'more'}])
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    gen = recorder.wrap(fake)
    assert 'chat' in next(gen)
    assert next(gen) == {'delta': 'partial'}
    gen.close()
    assert fake.closed is True
    assistant = _read_message(assistant_id)
    assert assistant.status == 'interrupted' and assistant.error_code is None
    assert assistant.content == 'partial' and assistant.finished_at is not None

    chat2 = _make_chat(world)
    user2, assistant2 = _add_turn(chat2)
    fake2 = FakeEvents([{'delta': 'keep'}])
    recorder2 = _recorder(world, chat2, assistant2, user_message_id=user2)
    gen2 = recorder2.wrap(fake2)
    assert 'chat' in next(gen2)
    assert next(gen2) == {'delta': 'keep'}
    with app.app_context():
        row = db.session.get(AmbroseChatMessage, assistant2)
        row.stop_requested = True
        db.session.commit()
    gen2.close()
    assistant = _read_message(assistant2)
    assert assistant.status == 'stopped' and assistant.content == 'keep'
    assert fake2.closed is True

    chat3 = _make_chat(world)
    _, assistant3 = _add_turn(chat3)
    fake3 = FakeEvents([{'delta': 'before pipe'}, BrokenPipeError()])
    recorder3 = _recorder(world, chat3, assistant3, user_message_id=None)
    out = _collect(recorder3, fake3)
    assert len(out) == 2 and out[1] == {'delta': 'before pipe'}
    assistant = _read_message(assistant3)
    assert assistant.status == 'interrupted' and assistant.content == 'before pipe'


def test_close_before_iteration_finalizes_interrupted(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    fake = FakeEvents([{'delta': 'never read'}])
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    gen = recorder.wrap(fake)
    assert fake.closed is False
    assert recorder.finalize_on_close() == 'interrupted'
    assert fake.closed is True
    assistant = _read_message(assistant_id)
    assert assistant.status == 'interrupted'
    assert assistant.content == ''
    assert assistant.finished_at is not None
    assert recorder.finalize_on_close() == 'interrupted'
    gen.close()
    assert _read_message(assistant_id).status == 'interrupted'


def test_error_events_and_upstream_exceptions_store_only_safe_codes(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    events = [
        {'delta': 'part'},
        {'error': 'provider said secret token text', 'code': 'llm_connection_failed'},
    ]
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    out = _collect(recorder, FakeEvents(events))
    assert out[1] == events[0] and out[2] == events[1]
    assert out[-1]['saved'] is True and out[-1]['status'] == 'failed'
    assistant = _read_message(assistant_id)
    assert assistant.status == 'failed'
    assert assistant.error_code == 'llm_connection_failed'
    assert assistant.content == 'part'
    assert 'secret' not in assistant.error_code
    assert 'secret' not in (assistant.content or '')
    assert 'secret' not in (assistant.sources_json or '')

    for raw_event, expected_code in (
        ({'error': 'raw secret', 'code': 'bad code <script>'}, 'chat_error'),
        ({'error': 'raw budget secret', 'budget_exceeded': True}, 'budget_exceeded'),
        ({'error': 'raw secret without code'}, 'chat_error'),
    ):
        other = _make_chat(world)
        _, other_assistant = _add_turn(other)
        rec = _recorder(world, other, other_assistant, user_message_id=None)
        _collect(rec, FakeEvents([raw_event]))
        state = _read_message(other_assistant)
        assert state.status == 'failed'
        assert state.error_code == expected_code
        assert 'secret' not in (state.sources_json or '')
        assert 'secret' not in (state.content or '')

    exception_chat = _make_chat(world)
    _, exception_assistant = _add_turn(exception_chat)
    rec = _recorder(world, exception_chat, exception_assistant, user_message_id=None)
    with pytest.raises(RuntimeError, match='secret'):
        _collect(rec, FakeEvents([
            {'delta': 'partial'},
            RuntimeError('connection refused secret'),
        ]))
    state = _read_message(exception_assistant)
    assert state.status == 'failed'
    assert state.error_code == 'llm_connection_failed'
    assert state.content == 'partial'
    assert 'secret' not in (state.content or '')

    generic_chat = _make_chat(world)
    _, generic_assistant = _add_turn(generic_chat)
    rec = _recorder(world, generic_chat, generic_assistant, user_message_id=None)
    with pytest.raises(ValueError):
        _collect(rec, FakeEvents([ValueError('provider detail secret')]))
    state = _read_message(generic_assistant)
    assert state.status == 'failed' and state.error_code == 'chat_error'

    pre_chat = _make_chat(world)
    _, pre_assistant = _add_turn(pre_chat)
    rec = _recorder(world, pre_chat, pre_assistant, user_message_id=None)
    assert rec.finalize_before_stream(RuntimeError('connection refused')) == 'failed'
    state = _read_message(pre_assistant)
    assert state.status == 'failed' and state.error_code == 'llm_connection_failed'
    assert state.finished_at is not None and state.content == ''
    assert rec.finalize_before_stream(ValueError('other')) == 'failed'
    assert _read_message(pre_assistant).error_code == 'llm_connection_failed'


def test_deleted_row_or_chat_stops_without_recreating(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    fake = FakeEvents([
        {'delta': 'one'},
        {'delta': 'two'},
        {'end_of_stream': True},
    ])
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    gen = recorder.wrap(fake)
    assert 'chat' in next(gen)
    assert next(gen) == {'delta': 'one'}
    with app.app_context():
        row = db.session.get(AmbroseChatMessage, assistant_id)
        db.session.delete(row)
        db.session.commit()
    with pytest.raises(StopIteration):
        next(gen)
    assert fake.closed is True
    assert _read_message(assistant_id) is None
    assert _messages(chat_id) == [user_id]

    chat2 = _make_chat(world)
    user2, assistant2 = _add_turn(chat2)
    fake2 = FakeEvents([
        {'delta': 'one'},
        {'delta': 'two'},
        {'end_of_stream': True},
    ])
    recorder2 = _recorder(world, chat2, assistant2, user_message_id=user2)
    gen2 = recorder2.wrap(fake2)
    assert 'chat' in next(gen2)
    assert next(gen2) == {'delta': 'one'}
    with app.app_context():
        chat_row = db.session.get(AmbroseChat, chat2)
        db.session.delete(chat_row)
        db.session.commit()
    with pytest.raises(StopIteration):
        next(gen2)
    assert fake2.closed is True
    assert _read_chat(chat2) is None
    with app.app_context():
        assert AmbroseChatMessage.query.filter_by(chat_id=chat2).count() == 0


def test_ask_context_memory_compaction_and_recording_ignores_ask_fields(world):
    chat_id = _make_chat(world, kind='ask', title='Saved ask')
    user_id, assistant_id = _add_turn(chat_id, user_seq=5, assistant_seq=6)
    recorder = ChatTurnRecorder(
        app, chat_id, assistant_id, world['user'], 'ask',
        prior_citation_next=1, user_message_id=user_id, user_seq=5,
        assistant_seq=6, title='Saved ask', title_source='auto',
        history_seqs=[1, 2, 3, 4])
    events = [
        {'context_usage': 42},
        {'context_usage': 101},
        {'context_usage': True},
        {'context_compacted': {'memory': 'm' * 30000, 'keep_last': 2}},
        {'conversation_memory': 'later memory'},
        {'delta': 'answer'},
        {'end_of_stream': True},
    ]
    out = _collect(recorder, FakeEvents(events))
    assert out[-1]['status'] == 'complete'
    state = _read_chat(chat_id)
    assert state.context_usage == 42
    assert state.memory == 'later memory'
    assert state.memory_start_seq == 3

    chat2 = _make_chat(world, kind='ask', title='Zero keep')
    user2, assistant2 = _add_turn(chat2, user_seq=5, assistant_seq=6)
    recorder2 = ChatTurnRecorder(
        app, chat2, assistant2, world['user'], 'ask',
        prior_citation_next=1, user_message_id=user2, user_seq=5,
        assistant_seq=6, title='Zero keep', title_source='auto',
        history_seqs=[2, 3, 4])
    _collect(recorder2, FakeEvents([
        {'context_usage': 'bad'},
        {'context_compacted': {'memory': 'folded', 'keep_last': 0}},
        {'conversation_memory': 'after'},
        {'end_of_stream': True},
    ]))
    state2 = _read_chat(chat2)
    assert state2.context_usage is None
    assert state2.memory == 'after'
    assert state2.memory_start_seq == 5

    chat3 = _make_chat(world, kind='ask', title='Existing memory',
                       memory='old', memory_start_seq=2)
    user3, assistant3 = _add_turn(chat3, user_seq=5, assistant_seq=6)
    recorder3 = ChatTurnRecorder(
        app, chat3, assistant3, world['user'], 'ask',
        prior_citation_next=1, user_message_id=user3, user_seq=5,
        assistant_seq=6, title='Existing memory', title_source='auto',
        history_seqs=[2, 3, 4])
    _collect(recorder3, FakeEvents([
        {'conversation_memory': 'new memory'},
        {'end_of_stream': True},
    ]))
    state3 = _read_chat(chat3)
    assert state3.memory == 'new memory' and state3.memory_start_seq == 2

    recording_chat = _make_chat(world, kind='recording', title='Recording')
    rec_user, rec_assistant = _add_turn(recording_chat)
    recorder4 = _recorder(world, recording_chat, rec_assistant,
                          user_message_id=rec_user)
    _collect(recorder4, FakeEvents([
        {'context_usage': 55},
        {'context_compacted': {'memory': 'm', 'keep_last': 1}},
        {'conversation_memory': 'x'},
        {'delta': 'ok'},
        {'end_of_stream': True},
    ]))
    state4 = _read_chat(recording_chat)
    assert state4.context_usage is None
    assert state4.memory is None
    assert state4.memory_start_seq is None
    assert _read_message(rec_assistant).status == 'complete'


def test_metadata_loading_from_db_and_metadata_dict(world):
    chat_id = _make_chat(world, title='Loaded', title_source='user',
                         citation_next=4)
    user_id, assistant_id = _add_turn(chat_id)
    fake = FakeEvents([
        {'source': {'marker': '[S1 "q"]', 'segment_index': 1}},
        {'delta': 'Answer [S1 "q"].'},
        {'end_of_stream': True},
    ])
    recorder = ChatTurnRecorder(
        app, chat_id, assistant_id, world['user'], 'recording')
    out = _collect(recorder, fake)
    assert out[0] == {'chat': {
        'id': chat_id, 'title': 'Loaded', 'title_source': 'user',
        'seq': 1, 'assistant_seq': 2, 'user_message_id': user_id,
        'assistant_message_id': assistant_id}}
    assert out[-1] == {
        'saved': True, 'assistant_message_id': assistant_id,
        'status': 'complete', 'seq': 2}
    sources = json.loads(_read_message(assistant_id).sources_json)
    assert sources[0]['n'] == 4
    assert _read_chat(chat_id).citation_next == 5

    meta_chat = _make_chat(world, title='DB title', title_source='auto',
                           citation_next=1)
    meta_user, meta_assistant = _add_turn(meta_chat)
    metadata = {
        'title': 'Metadata title',
        'title_source': 'user',
        'user_message_id': meta_user,
        'user_seq': 1,
        'assistant_seq': 2,
        'prior_citation_next': 9,
        'history_seqs': [1],
    }
    recorder2 = ChatTurnRecorder(
        app, meta_chat, meta_assistant, world['user'], 'recording',
        metadata=metadata)
    assert recorder2.prior_citation_next == 9
    assert recorder2.history_seqs == [1]
    out2 = _collect(recorder2, FakeEvents([
        {'source': {'marker': '[S1 "x"]', 'segment_index': 1}},
        {'delta': 'Meta [S1 "x"].'},
        {'end_of_stream': True},
    ]))
    assert out2[0]['chat']['title'] == 'Metadata title'
    assert out2[0]['chat']['title_source'] == 'user'
    sources = json.loads(_read_message(meta_assistant).sources_json)
    assert sources[0]['n'] == 9
    assert _read_chat(meta_chat).title == 'DB title'
    assert _read_chat(meta_chat).citation_next == 10


def test_steps_count_and_size_caps_keep_first_and_newest(world):
    chat_id = _make_chat(world)
    user_id, assistant_id = _add_turn(chat_id)
    events = []
    for index in range(130):
        events.append({'agent_step': {
            'id': f'step-{index}', 'name': 'n', 'label': 'L' * 160,
            'detail': 'D' * 300,
            'status': 'running' if index == 0 else 'done'}})
    events.append({'end_of_stream': True})
    recorder = _recorder(world, chat_id, assistant_id, user_message_id=user_id)
    _collect(recorder, FakeEvents(events))
    assistant = _read_message(assistant_id)
    steps = json.loads(assistant.steps_json)
    assert 1 <= len(steps) <= stream_mod.MAX_STEPS
    ids = [step['id'] for step in steps]
    assert ids[0] == 'step-0' and ids[-1] == 'step-129'
    assert len(assistant.steps_json.encode('utf-8')) <= stream_mod.MAX_STEPS_BYTES
    assert assistant.status == 'complete'
