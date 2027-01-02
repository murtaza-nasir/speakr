"""Saved Ambrose chats: schema, service, limits, citations, retention."""

import secrets
from datetime import datetime, timedelta

import pytest

from src.app import app
from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage, Recording, User
from src.services import ambrose_chat_import as chat_import
from src.services import ambrose_chats as chats
from tests.ambrose_chat_support import run_cap_race


@pytest.fixture
def case():
    with app.app_context():
        tag = secrets.token_hex(4)
        user = User(username=f'chats_{tag}', email=f'chats_{tag}@local.test', password='x')
        other = User(username=f'chats_o_{tag}', email=f'chats_o_{tag}@local.test', password='x')
        db.session.add_all([user, other])
        db.session.flush()
        rec = Recording(user_id=user.id, title='Meeting', status='COMPLETED', transcription='[]')
        db.session.add(rec)
        db.session.commit()
        ids = user.id, other.id, rec.id
    yield ids
    with app.app_context():
        uids = [ids[0], ids[1]]
        for chat in AmbroseChat.query.filter(AmbroseChat.user_id.in_(uids)).all():
            AmbroseChatMessage.query.filter_by(chat_id=chat.id).delete()
            db.session.delete(chat)
        db.session.commit()
        rec = db.session.get(Recording, ids[2])
        if rec:
            db.session.delete(rec)
        for uid in uids:
            u = db.session.get(User, uid)
            if u:
                db.session.delete(u)
        db.session.commit()


def _add_message(chat_id, seq, role, content='', status='complete', **extra):
    msg = AmbroseChatMessage(chat_id=chat_id, seq=seq, role=role, content=content, status=status, **extra)
    db.session.add(msg)
    db.session.commit()
    return msg


def _sender(user_id, chat_id, label):
    def send():
        with app.app_context():
            user = db.session.get(User, user_id)
            try:
                return chats.begin_turn(
                    user, chat_id, f'Question {label}?', f'client-{label}-0001')
            except Exception:
                db.session.rollback()
                raise
    return send


@pytest.mark.parametrize('kind', ['ask', 'recording'])
def test_concurrent_first_sends_respect_cap(case, monkeypatch, kind):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1 if kind == 'recording' else 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 1 if kind == 'ask' else 0)
    with app.app_context():
        user = db.session.get(User, uid)
        recording_id = rid if kind == 'recording' else None
        filters = {} if kind == 'ask' else None
        first = chats.create_chat(user, kind, recording_id=recording_id, filters=filters)
        second = chats.create_chat(user, kind, recording_id=recording_id, filters=filters)
        chat_ids = (first.id, second.id)
    results, errors = run_cap_race(
        monkeypatch,
        _sender(uid, chat_ids[0], 'first'),
        _sender(uid, chat_ids[1], 'second'),
    )
    assert len(results) == 1 and len(errors) == 1, (results, errors)
    assert isinstance(next(iter(results.values())), chats.Turn)
    loser = next(iter(errors.values()))
    assert isinstance(loser, chats.ChatError)
    assert loser.code == 'chat_limit_reached' and loser.status == 409
    with app.app_context():
        counts = {chat_id: AmbroseChatMessage.query.filter_by(
            chat_id=chat_id).count() for chat_id in chat_ids}
        assert sorted(counts.values()) == [0, 2]


def test_concurrent_imports_respect_recording_cap(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)

    def importer(label):
        def run():
            with app.app_context():
                user = db.session.get(User, uid)
                try:
                    return chat_import.import_chats(user, [{
                        'recording_id': rid,
                        'messages': [
                            {'role': 'user', 'content': f'Question {label}?'},
                            {'role': 'assistant', 'content': f'Answer {label}.'},
                        ],
                    }])
                except Exception:
                    db.session.rollback()
                    raise
        return run

    results, errors = run_cap_race(
        monkeypatch, importer('first'), importer('second'))
    assert not errors, errors
    bodies = list(results.values())
    assert sorted(body['imported'] for body in bodies) == [0, 1]
    refused = next(body for body in bodies if body['imported'] == 0)
    assert refused['errors'] == [{'index': 0, 'code': 'chat_limit_reached'}]
    with app.app_context():
        chats_with_messages = [
            chat.id for chat in AmbroseChat.query.filter_by(
                user_id=uid, recording_id=rid, kind='recording').all()
            if AmbroseChatMessage.query.filter_by(chat_id=chat.id).first() is not None]
        assert len(chats_with_messages) == 1


def test_chat_lock_leaves_user_columns_unchanged(case):
    uid, _, _ = case
    with app.app_context():
        user = db.session.get(User, uid)
        user.storage_quota_mb = 7
        user.name = 'Lock Test'
        db.session.commit()
        db.session.expire_all()
        user = db.session.get(User, uid)
        columns = [column.name for column in User.__table__.columns]
        before = {name: getattr(user, name) for name in columns}
        chats._lock_user(user)
        db.session.commit()
        db.session.expire_all()
        after_user = db.session.get(User, uid)
        after = {name: getattr(after_user, name) for name in columns}
    assert after == before


def test_schema_creation_is_repeatable(case):
    with app.app_context():
        from src.init_db import _add_ambrose_chat_schema
        _add_ambrose_chat_schema(db.engine, app)
        _add_ambrose_chat_schema(db.engine, app)


def test_create_list_search_and_rename(case, monkeypatch):
    uid, other_id, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        c1 = chats.create_chat(user, 'recording', recording_id=rid)
        c2 = chats.create_chat(user, 'recording', recording_id=rid, title='Pricing review')
        _add_message(c1.id, 1, 'user', 'What did we decide about 100% pricing?')
        _add_message(c2.id, 1, 'user', 'Other question')
        assert c1.title is None and c2.title_source == 'user'
        items, total = chats.list_chats(user, kind='recording', recording_id=rid)
        assert total == 2 and len(items) == 2
        found, total = chats.list_chats(user, kind='recording', q='100%')
        assert total == 1 and found[0].id == c1.id
        found, total = chats.list_chats(user, kind='recording', q='_')
        assert total == 0
        chats.update_chat(user, c1.id, {'title': 'Renamed'})
        assert chats.get_chat(user, c1.id).title == 'Renamed'
        with pytest.raises(chats.ChatNotFound):
            chats.get_chat(db.session.get(User, other_id), c1.id)
        with pytest.raises(chats.ChatError) as error:
            chats.update_chat(user, c1.id, {'title': '   '})
        assert error.value.code == 'invalid_title'


def test_recording_ids_with_chats_ignores_empty_ask_and_disabled_chats(case, monkeypatch):
    uid, other_id, rid = case
    monkeypatch.setattr(chats, 'admin_enabled', lambda: True)
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        other = db.session.get(User, other_id)
        empty = chats.create_chat(user, 'recording', recording_id=rid)
        full = chats.create_chat(user, 'recording', recording_id=rid)
        _add_message(full.id, 1, 'user', 'saved question')
        ask = chats.create_chat(user, 'ask', filters={})
        _add_message(ask.id, 1, 'user', 'ask question')
        foreign = chats.create_chat(other, 'recording', recording_id=rid)
        _add_message(foreign.id, 1, 'user', 'foreign question')
        assert chats.recording_ids_with_chats(user, [rid]) == {rid}
        assert chats.recording_ids_with_chats(other, [rid]) == {rid}
        assert chats.recording_ids_with_chats(user, []) == set()
        assert chats.recording_ids_with_chats(user, [0, True, 'x']) == set()
        monkeypatch.setattr(chats, 'admin_enabled', lambda: False)
        assert chats.recording_ids_with_chats(user, [rid]) == set()
        monkeypatch.setattr(chats, 'admin_enabled', lambda: True)
        user.keep_chat_history = False
        db.session.commit()
        assert chats.recording_ids_with_chats(user, [rid]) == set()


def test_session_limits_only_count_non_empty_chats(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 1)
    with app.app_context():
        user = db.session.get(User, uid)
        empty = chats.create_chat(user, 'recording', recording_id=rid)
        c2 = chats.create_chat(user, 'recording', recording_id=rid)
        _add_message(c2.id, 1, 'user', 'occupied')
        with pytest.raises(chats.ChatError) as error:
            chats.create_chat(user, 'recording', recording_id=rid)
        assert error.value.code == 'chat_limit_reached' and error.value.status == 409
        assert empty.id is not None
        ask = chats.create_chat(user, 'ask', filters={})
        _add_message(ask.id, 1, 'user', 'ask')
        with pytest.raises(chats.ChatError):
            chats.create_chat(user, 'ask')


def test_delete_removes_messages_and_stale_and_prune(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        c = chats.create_chat(user, 'recording', recording_id=rid)
        cid = c.id
        _add_message(cid, 1, 'user', 'hello')
        assert chats.mark_stale(rid, 'trim') == 1
        first = db.session.get(AmbroseChat, cid).stale_at
        assert chats.mark_stale(rid, 'edit') == 1
        db.session.expire_all()
        assert db.session.get(AmbroseChat, cid).stale_reason == 'edit'
        assert db.session.get(AmbroseChat, cid).stale_at > first
        old = datetime.utcnow() - timedelta(days=91)
        db.session.get(AmbroseChat, cid).last_activity_at = old
        c2 = chats.create_chat(user, 'recording', recording_id=rid)
        c2id = c2.id
        _add_message(c2id, 1, 'user', 'recent')
        monkeypatch.setattr(chats, 'history_days', lambda: 90)
        result = chats.prune()
        assert result['chats'] == 1
        assert db.session.get(AmbroseChat, cid) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=cid).count() == 0
        chats.delete_chat(user, c2id)
        assert db.session.get(AmbroseChat, c2id) is None


def test_mark_stale_never_touches_ask_chats(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        recording_chat = chats.create_chat(user, 'recording', recording_id=rid)
        ask_chat = chats.create_chat(user, 'ask', filters={})
        _add_message(recording_chat.id, 1, 'user', 'recording question')
        _add_message(ask_chat.id, 1, 'user', 'ask question')
        for reason in ('trim', 'transcription', 'edit'):
            chats.mark_stale(rid, reason)
            db.session.expire_all()
            assert db.session.get(AmbroseChat, ask_chat.id).stale_at is None
            assert db.session.get(AmbroseChat, ask_chat.id).stale_reason is None
        assert db.session.get(AmbroseChat, recording_chat.id).stale_reason == 'edit'


def test_citation_sources_keep_their_marker_and_continue_numbers(case):
    with app.app_context():
        content = 'We agreed [S3 "pricing is fixed"]. See [Sales @ 01:00](/recordings/7?t=60).'
        observed = [{'marker': '[S3 "pricing is fixed"]', 'segment_index': 3, 'start_time': 10.0,
                     'end_time': 12.0, 'speaker': 'Dana', 'verified': True}]
        stored, next_n = chats.number_citation_sources(content, observed, prior_next=4)
        assert next_n == 6
        assert [s['n'] for s in stored] == [4, 5]
        assert stored[0] == {'n': 4, 'kind': 'segment', **observed[0]}
        assert stored[1] == {'n': 5, 'kind': 'library', 'recording_id': 7, 'seconds': 60}


def test_citation_order_is_single_pass_and_skips_unknown_markers(case):
    with app.app_context():
        observed = [
            {'marker': '[S3 "fixed"]', 'segment_index': 3, 'start_time': 10.0,
             'end_time': 12.0, 'speaker': 'Dana', 'verified': False},
        ]
        content = ('See [Sales @ 1:02](/recordings/9), then [S3 "fixed"], '
                   'unobserved [S8 "none"], and [Sales again](/recordings/9?t=5).')
        stored, next_n = chats.number_citation_sources(content, observed, prior_next=1)
        assert [entry['n'] for entry in stored] == [1, 2]
        assert stored[0] == {'n': 1, 'kind': 'library', 'recording_id': 9, 'seconds': 62}
        assert stored[1]['kind'] == 'segment' and stored[1]['segment_index'] == 3
        assert next_n == 3


def test_long_runs_of_brackets_are_read_in_linear_time():
    import time
    started = time.monotonic()
    for piece in ('[', '[a', '[S1 "', '[x](/recordings/'):
        chats.number_citation_sources(piece * (200_000 // len(piece)), [])
    assert time.monotonic() - started < 10


def test_first_message_limit_and_filter_error(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        first = chats.create_chat(user, 'recording', recording_id=rid)
        draft = chats.create_chat(user, 'recording', recording_id=rid)
        _add_message(first.id, 1, 'user', 'occupied')
        monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 1)
        with pytest.raises(chats.ChatError) as error:
            chats.ensure_can_add_message(user, draft)
        assert error.value.code == 'chat_limit_reached' and error.value.status == 409
        with pytest.raises(chats.ChatError) as filters_error:
            chats.create_chat(user, 'ask', filters={'filter_date_from': 'not-a-date'})
        assert filters_error.value.code == 'invalid_filter_date'


def test_serialize_hides_stop_requested_after_stream(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        chat = chats.create_chat(user, 'recording', recording_id=rid)
        message = AmbroseChatMessage(chat_id=chat.id, seq=2, role='assistant', content='part',
                                     status='stopped', stop_requested=True)
        db.session.add(message)
        db.session.commit()
        assert 'stop_requested' not in chats.serialize_message(message, user)
        message.status = 'streaming'
        db.session.commit()
        assert chats.serialize_message(message, user)['stop_requested'] is True


def test_serialize_user_message_has_exact_minimal_keys(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        chat = chats.create_chat(user, 'recording', recording_id=rid)
        message = _add_message(chat.id, 1, 'user', 'hello', client_message_id='client-id-0001')
        payload = chats.serialize_message(message, user)
        assert set(payload) == {
            'id', 'seq', 'role', 'content', 'status', 'client_message_id',
            'created_at', 'finished_at',
        }
        assert payload['role'] == 'user' and payload['status'] == 'complete'
        assert payload['content'] == 'hello' and payload['client_message_id'] == 'client-id-0001'


def test_serialize_chats_returns_batched_counts_and_active_flags(case, monkeypatch):
    uid, _, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        active_chat = chats.create_chat(user, 'recording', recording_id=rid, title='Active')
        _add_message(active_chat.id, 1, 'user', 'q1')
        _add_message(active_chat.id, 2, 'assistant', 'a1')
        _add_message(active_chat.id, 3, 'assistant', 'partial', status='streaming')

        complete_chat = chats.create_chat(user, 'recording', recording_id=rid, title='Complete')
        _add_message(complete_chat.id, 1, 'user', 'q2')
        _add_message(complete_chat.id, 2, 'assistant', 'a2')

        user_streaming = chats.create_chat(user, 'recording', recording_id=rid, title='User stream')
        _add_message(user_streaming.id, 1, 'user', 'q3', status='streaming')

        empty_chat = chats.create_chat(user, 'recording', recording_id=rid, title='Empty')

        def fail_per_chat(*args, **kwargs):
            raise AssertionError('serialize_chats must batch counts and active queries')

        monkeypatch.setattr(chats, '_message_count', fail_per_chat)
        monkeypatch.setattr(chats, '_has_active_stream', fail_per_chat)
        summaries = chats.serialize_chats(
            [active_chat, complete_chat, user_streaming, empty_chat], user)
        by_id = {item['id']: item for item in summaries}
        assert [item['id'] for item in summaries] == [
            active_chat.id, complete_chat.id, user_streaming.id, empty_chat.id]
        assert (by_id[active_chat.id]['message_count'],
                by_id[active_chat.id]['has_active_stream']) == (3, True)
        assert (by_id[complete_chat.id]['message_count'],
                by_id[complete_chat.id]['has_active_stream']) == (2, False)
        assert (by_id[user_streaming.id]['message_count'],
                by_id[user_streaming.id]['has_active_stream']) == (1, False)
        assert (by_id[empty_chat.id]['message_count'],
                by_id[empty_chat.id]['has_active_stream']) == (0, False)


def test_delete_helpers_scope_chats_and_messages(case, monkeypatch):
    uid, other_id, rid = case
    monkeypatch.setattr(chats, 'max_chats_per_recording', lambda: 0)
    monkeypatch.setattr(chats, 'max_ask_chats_per_user', lambda: 0)
    with app.app_context():
        user = db.session.get(User, uid)
        other = db.session.get(User, other_id)
        owner_recording = chats.create_chat(user, 'recording', recording_id=rid)
        shared_recording = chats.create_chat(other, 'recording', recording_id=rid)
        owner_ask = chats.create_chat(user, 'ask', filters={})
        other_ask = chats.create_chat(other, 'ask', filters={})
        for chat in (owner_recording, shared_recording, owner_ask, other_ask):
            _add_message(chat.id, 1, 'user', f'message for {chat.id}')
        ids = {
            'owner_recording': owner_recording.id,
            'shared_recording': shared_recording.id,
            'owner_ask': owner_ask.id,
            'other_ask': other_ask.id,
        }

        assert chats.delete_for_recording_recipient(rid, other_id) == 1
        assert db.session.get(AmbroseChat, ids['shared_recording']) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=ids['shared_recording']).count() == 0
        for key in ('owner_recording', 'owner_ask', 'other_ask'):
            assert db.session.get(AmbroseChat, ids[key]) is not None

        assert chats.delete_for_recording(rid) == 1
        assert db.session.get(AmbroseChat, ids['owner_recording']) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=ids['owner_recording']).count() == 0
        for key in ('owner_ask', 'other_ask'):
            assert db.session.get(AmbroseChat, ids[key]) is not None

        assert chats.delete_for_user(uid) == 1
        assert db.session.get(AmbroseChat, ids['owner_ask']) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=ids['owner_ask']).count() == 0
        assert db.session.get(AmbroseChat, ids['other_ask']) is not None
