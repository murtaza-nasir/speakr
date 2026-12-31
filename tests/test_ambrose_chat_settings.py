"""Saved Ambrose chat settings, gates, account preference, and cleanup hooks."""

import json
import secrets
from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.app import app, db
from src.config import startup
from src.models import (AmbroseChat, AmbroseChatMessage, AuditEvent, InternalShare,
                        Recording, SystemSetting, User)
from src.services import ambrose_chats as chats
from src.services import audit  # noqa: F401  (registry and tx recording)
from src.utils import system_settings

SETTING_KEYS = (
    'enable_persistent_chats',
    'chat_history_days',
    'max_chats_per_recording',
    'max_ask_chats_per_user',
)
ENV_NAMES = (
    'ENABLE_PERSISTENT_CHATS',
    'CHAT_HISTORY_DAYS',
    'MAX_CHATS_PER_RECORDING',
    'MAX_ASK_CHATS_PER_USER',
)


@pytest.fixture(autouse=True)
def clean_setting_rows(monkeypatch):
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', False)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    with app.app_context():
        before = {}
        for key in SETTING_KEYS:
            row = SystemSetting.query.filter_by(key=key).first()
            before[key] = None if row is None else (row.value, row.description, row.setting_type)
    yield
    with app.app_context():
        for key, previous in before.items():
            row = SystemSetting.query.filter_by(key=key).first()
            if previous is None:
                if row is not None:
                    db.session.delete(row)
            else:
                SystemSetting.set_setting(key, previous[0], previous[1], previous[2])
        db.session.commit()


@pytest.fixture
def people():
    with app.app_context():
        tag = secrets.token_hex(4)
        admin = User(username=f'chats_admin_{tag}', email=f'chats_admin_{tag}@local.test',
                     password='x', is_admin=True)
        user = User(username=f'chats_user_{tag}', email=f'chats_user_{tag}@local.test', password='x')
        other = User(username=f'chats_other_{tag}', email=f'chats_other_{tag}@local.test', password='x')
        db.session.add_all([admin, user, other])
        db.session.flush()
        rec = Recording(user_id=user.id, title='Meeting', status='COMPLETED', transcription='[]')
        db.session.add(rec)
        db.session.commit()
        ids = admin.id, user.id, other.id, rec.id
    yield ids
    admin_id, user_id, other_id, rec_id = ids
    uids = [admin_id, user_id, other_id]
    with app.app_context():
        for chat in AmbroseChat.query.filter(AmbroseChat.user_id.in_(uids)).all():
            AmbroseChatMessage.query.filter_by(chat_id=chat.id).delete()
            db.session.delete(chat)
        AuditEvent.query.filter(
            (AuditEvent.actor_user_id.in_(uids)) | (AuditEvent.target_user_id.in_(uids))).delete(
                synchronize_session=False)
        db.session.commit()
        rec = db.session.get(Recording, rec_id)
        if rec is not None:
            db.session.delete(rec)
        db.session.commit()
        for uid in uids:
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def _client(user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['_fresh'] = True
    return client


def _details(row):
    return row.details if isinstance(row.details, dict) else json.loads(row.details)


def _chat_with_message(user, kind, content, recording_id=None):
    chat = chats.create_chat(
        user, kind, recording_id=recording_id if kind == 'recording' else None,
        filters={} if kind == 'ask' else None)
    db.session.add(AmbroseChatMessage(
        chat_id=chat.id, seq=1, role='user', content=content, status='complete'))
    db.session.commit()
    return chat.id


def test_non_negative_integer_settings_accept_zero_and_reject_negatives(people):
    admin_client = _client(people[0])
    for key in ('chat_history_days', 'max_chats_per_recording', 'max_ask_chats_per_user'):
        accepted = admin_client.post('/admin/settings', json={'key': key, 'value': 0})
        assert accepted.status_code == 200, (key, accepted.get_json())
        with app.app_context():
            assert system_settings.get(key) == 0
        rejected = admin_client.post('/admin/settings', json={'key': key, 'value': -1})
        assert rejected.status_code == 400
        assert rejected.get_json()['code'] == 'non_negative_integer_required'
        invalid = admin_client.post('/admin/settings', json={'key': key, 'value': 'not-a-number'})
        assert invalid.status_code == 400
        assert invalid.get_json()['code'] == 'invalid_integer_value'
        with app.app_context():
            assert system_settings.get(key) == 0

    assert admin_client.post('/admin/settings', json={
        'key': 'enable_persistent_chats', 'value': 'true'}).status_code == 200
    with app.app_context():
        assert system_settings.get('enable_persistent_chats') is True
    assert admin_client.post('/admin/settings', json={
        'key': 'enable_persistent_chats', 'value': 'false'}).status_code == 200
    with app.app_context():
        assert system_settings.get('enable_persistent_chats') is False

    with app.app_context():
        with pytest.raises(system_settings.SettingValueError) as error:
            system_settings.clean('chat_history_days', '-1')
        assert error.value.code == 'non_negative_integer_required'


def test_turning_off_chat_history_deletes_only_own_chats_and_audits_counts(people):
    _, user_id, other_id, rec_id = people
    with app.app_context():
        system_settings.save('enable_persistent_chats', 'true')
        system_settings.save('max_chats_per_recording', '0')
        system_settings.save('max_ask_chats_per_user', '0')
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        recording_chat = chats.create_chat(user, 'recording', recording_id=rec_id)
        ask_chat = chats.create_chat(user, 'ask', filters={})
        other_chat = chats.create_chat(other, 'ask', filters={})
        db.session.add_all([
            AmbroseChatMessage(chat_id=recording_chat.id, seq=1, role='user',
                               content='secret recording question', status='complete'),
            AmbroseChatMessage(chat_id=ask_chat.id, seq=1, role='user',
                               content='secret ask question', status='complete'),
            AmbroseChatMessage(chat_id=other_chat.id, seq=1, role='user',
                               content='other question', status='complete'),
        ])
        db.session.commit()
        recording_chat_id = recording_chat.id
        ask_chat_id = ask_chat.id
        other_chat_id = other_chat.id
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0

    client = _client(user_id)
    response = client.post('/account', data={
        'preferences_form': '1', 'ui_language': 'en', 'keep_chat_history_shown': '1'})
    assert response.status_code in (200, 302)

    with app.app_context():
        assert db.session.get(User, user_id).keep_chat_history is False
        assert db.session.get(AmbroseChat, recording_chat_id) is None
        assert db.session.get(AmbroseChat, ask_chat_id) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=recording_chat_id).count() == 0
        assert AmbroseChatMessage.query.filter_by(chat_id=ask_chat_id).count() == 0
        assert db.session.get(AmbroseChat, other_chat_id) is not None
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'auth.chat_history.changed').all()
        assert len(rows) == 1
        assert _details(rows[0]) == {'enabled': False, 'count': 2}
        assert 'secret' not in json.dumps(_details(rows[0]))

    # A form without the marker leaves the preference alone; turning it back
    # on audits {enabled: true, count: 0} and deletes nothing.
    client.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
    with app.app_context():
        assert db.session.get(User, user_id).keep_chat_history is False
        assert AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'auth.chat_history.changed').count() == 1
    client.post('/account', data={
        'preferences_form': '1', 'ui_language': 'en',
        'keep_chat_history_shown': '1', 'keep_chat_history': 'on'})
    with app.app_context():
        assert db.session.get(User, user_id).keep_chat_history is True
        assert db.session.get(AmbroseChat, other_chat_id) is not None
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'auth.chat_history.changed').order_by(
                AuditEvent.id).all()
        assert [_details(row) for row in rows] == [
            {'enabled': False, 'count': 2}, {'enabled': True, 'count': 0}]


def test_account_preference_deletes_leftover_chats_while_persistence_is_off(people):
    _, user_id, _, _ = people
    with app.app_context():
        chat_id = _chat_with_message(db.session.get(User, user_id), 'ask', 'Left over')
        system_settings.save('enable_persistent_chats', 'false')
        start = db.session.query(db.func.max(AuditEvent.id)).scalar() or 0
    client = _client(user_id)
    client.post('/account', data={
        'preferences_form': '1', 'ui_language': 'en', 'keep_chat_history_shown': '1'})
    with app.app_context():
        assert db.session.get(User, user_id).keep_chat_history is False
        assert db.session.get(AmbroseChat, chat_id) is None
        rows = AuditEvent.query.filter(
            AuditEvent.id > start, AuditEvent.event == 'auth.chat_history.changed').all()
        assert [_details(row) for row in rows] == [{'enabled': False, 'count': 1}]


def test_route_gate_codes_and_chat_history_config(people, monkeypatch):
    _, user_id, _, _ = people
    with app.app_context():
        user = db.session.get(User, user_id)
        monkeypatch.setattr(chats, 'history_days', lambda: 90)
        monkeypatch.setattr(chats, 'admin_enabled', lambda: False)
        with pytest.raises(chats.ChatError) as error:
            chats.require_enabled(user)
        assert (error.value.code, error.value.status) == ('persistent_chats_disabled', 403)
        assert chats.chat_history_config(user) == {
            'adminEnabled': False, 'userEnabled': True, 'enabled': False,
            'days': 90, 'userId': user_id}

        monkeypatch.setattr(chats, 'admin_enabled', lambda: True)
        monkeypatch.setattr(chats, 'history_days', lambda: 7)
        user.keep_chat_history = False
        with pytest.raises(chats.ChatError) as error:
            chats.require_enabled(user)
        assert (error.value.code, error.value.status) == ('chat_history_disabled', 403)
        assert chats.chat_history_config(user) == {
            'adminEnabled': True, 'userEnabled': False, 'enabled': False,
            'days': 7, 'userId': user_id}

        user.keep_chat_history = True
        chats.require_enabled(user)
        assert chats.chat_history_config(user)['enabled'] is True


def test_startup_recovery_and_prune_hooks(people):
    _, user_id, _, _ = people
    with app.app_context():
        system_settings.save('max_ask_chats_per_user', '0')
        user = db.session.get(User, user_id)
        chat = chats.create_chat(user, 'ask', filters={})
        stale = datetime.utcnow() - timedelta(minutes=31)
        message = AmbroseChatMessage(
            chat_id=chat.id, seq=1, role='assistant', content='partial answer',
            status='streaming', created_at=stale, updated_at=stale)
        db.session.add(message)
        db.session.commit()
        chat_id = chat.id
        message_id = message.id

    assert startup.recover_stale_chat_streams(app) >= 1
    with app.app_context():
        recovered = db.session.get(AmbroseChatMessage, message_id)
        assert recovered.status == 'interrupted'
        assert recovered.finished_at is not None

    with app.app_context():
        system_settings.save('chat_history_days', '90')
        old = datetime.utcnow() - timedelta(days=91)
        db.session.get(AmbroseChat, chat_id).last_activity_at = old
        db.session.commit()

    result = startup.prune_saved_chats(app)
    assert result['chats'] >= 1 and result['messages'] >= 1
    with app.app_context():
        assert db.session.get(AmbroseChat, chat_id) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=chat_id).count() == 0


def test_edit_hook_marks_only_transcription_changes_stale(people):
    _, user_id, _, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        chat_id = _chat_with_message(user, 'recording', 'Question about the meeting', rec_id)
        ask_id = _chat_with_message(user, 'ask', 'Ask question about meetings')

        rec = db.session.get(Recording, rec_id)
        rec.title = 'Renamed meeting'
        db.session.commit()
        chat = db.session.get(AmbroseChat, chat_id)
        assert chat.stale_at is None and chat.stale_reason is None

        rec = db.session.get(Recording, rec_id)
        rec.transcription = json.dumps([{'speaker': 'A', 'sentence': 'Updated transcript'}])
        db.session.commit()
        chat = db.session.get(AmbroseChat, chat_id)
        assert chat.stale_at is not None
        assert chat.stale_reason == 'edit'
        ask_chat = db.session.get(AmbroseChat, ask_id)
        assert ask_chat.stale_at is None and ask_chat.stale_reason is None


def test_transcription_reprocess_marks_recording_chats_stale(people, monkeypatch):
    from src.services.job_queue import job_queue
    from src.services.reprocessing import queue_transcription_reprocess

    _, user_id, _, rec_id = people
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.audio_path = 'local://meeting.wav'
        rec.transcription = json.dumps([{'speaker': 'A', 'sentence': 'Old transcript'}])
        rec.summary = 'Old summary'
        rec.status = 'COMPLETED'
        db.session.commit()
        user = db.session.get(User, user_id)
        chat_id = _chat_with_message(user, 'recording', 'Old question', rec_id)
        ask_id = _chat_with_message(user, 'ask', 'Ask question about old meetings')

        storage = MagicMock()
        storage.exists.return_value = True
        monkeypatch.setattr('src.services.storage.get_storage_service', lambda: storage)
        monkeypatch.setattr(
            'src.services.transcription_defaults.resolve_transcription_params',
            lambda recording, overrides: {'language': 'en'})
        monkeypatch.setattr(job_queue, 'enqueue', lambda **kwargs: 99)

        assert queue_transcription_reprocess(db.session.get(Recording, rec_id), user) == 99
        rec = db.session.get(Recording, rec_id)
        assert rec.status == 'QUEUED'
        assert rec.transcription is None and rec.summary is None
        chat = db.session.get(AmbroseChat, chat_id)
        assert chat.stale_at is not None
        assert chat.stale_reason == 'transcription'
        ask_chat = db.session.get(AmbroseChat, ask_id)
        assert ask_chat.stale_at is None and ask_chat.stale_reason is None


def test_trim_marks_recording_chats_stale(people, monkeypatch, tmp_path):
    from src.services import recording_trim as trim

    _, user_id, _, rec_id = people
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.audio_path = 'local://original.wav'
        rec.audio_duration_seconds = 10.0
        rec.transcription = json.dumps([
            {'start_time': 0.0, 'end_time': 2.0, 'sentence': 'Before'},
            {'start_time': 2.0, 'end_time': 8.0, 'sentence': 'Kept'},
        ])
        rec.status = 'COMPLETED'
        db.session.commit()
        user = db.session.get(User, user_id)
        chat_id = _chat_with_message(user, 'recording', 'Question about the trim', rec_id)
        ask_id = _chat_with_message(user, 'ask', 'Ask question about trims')

        storage = MagicMock()
        storage.exists.return_value = True
        storage.materialize.return_value = nullcontext(
            SimpleNamespace(local_path='/fake/original.wav'))
        storage.build_recording_key.return_value = 'local://trimmed.wav'
        storage.upload_local_file.return_value = SimpleNamespace(
            locator='local://trimmed.wav')
        monkeypatch.setitem(app.config, 'UPLOAD_FOLDER', str(tmp_path))
        monkeypatch.setattr(trim, 'get_storage_service', lambda: storage)

        def fake_cut(source, destination, start, end):
            with open(destination, 'wb') as handle:
                handle.write(b'audio')
            return end - start

        monkeypatch.setattr(trim, '_cut_audio', fake_cut)
        monkeypatch.setattr(
            'src.api.recordings.reindex_recording_chunks_async', lambda recording_id: None)
        monkeypatch.setattr('src.file_exporter.export_recording', lambda recording_id: None)

        result = trim.run_trim_job(db.session.get(Recording, rec_id), {
            'start': 2.0,
            'end': 8.0,
            'source_audio_path': 'local://original.wav',
            'user_id': user_id,
        })
        assert result == {'summary_queued': False}
        db.session.expire_all()
        assert db.session.get(Recording, rec_id).audio_path == 'local://trimmed.wav'
        chat = db.session.get(AmbroseChat, chat_id)
        assert chat.stale_at is not None
        assert chat.stale_reason == 'trim'
        ask_chat = db.session.get(AmbroseChat, ask_id)
        assert ask_chat.stale_at is None and ask_chat.stale_reason is None


def test_share_revocation_deletes_only_recipient_recording_chats(people):
    from src.api.shares import revoke_share

    _, user_id, other_id, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        share = InternalShare(
            recording_id=rec_id, owner_id=user_id, shared_with_user_id=other_id,
            can_edit=False, can_reshare=False, source_type='manual')
        db.session.add(share)
        db.session.commit()
        share_id = share.id

        owner_recording = _chat_with_message(user, 'recording', 'Owner question', rec_id)
        recipient_recording = _chat_with_message(
            other, 'recording', 'Recipient question', rec_id)
        recipient_ask = _chat_with_message(other, 'ask', 'Recipient ask question')

        revoke_share(db.session.get(InternalShare, share_id))
        db.session.commit()

        assert db.session.get(AmbroseChat, recipient_recording) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=recipient_recording).count() == 0
        assert db.session.get(AmbroseChat, owner_recording) is not None
        assert db.session.get(AmbroseChat, recipient_ask) is not None
        assert AmbroseChatMessage.query.filter_by(chat_id=owner_recording).count() == 1
        assert AmbroseChatMessage.query.filter_by(chat_id=recipient_ask).count() == 1


def test_direct_share_deletion_removes_only_recipient_recording_chats(people):
    _, user_id, other_id, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        share = InternalShare(
            recording_id=rec_id, owner_id=user_id, shared_with_user_id=other_id,
            can_edit=False, can_reshare=False, source_type='manual')
        db.session.add(share)
        db.session.commit()
        share_id = share.id

        owner_recording = _chat_with_message(user, 'recording', 'Owner question', rec_id)
        recipient_recording = _chat_with_message(
            other, 'recording', 'Recipient question', rec_id)
        recipient_ask = _chat_with_message(other, 'ask', 'Recipient ask question')

        # No revoke_share call: the ORM delete alone must remove the chats.
        db.session.delete(db.session.get(InternalShare, share_id))
        db.session.commit()

        assert db.session.get(InternalShare, share_id) is None
        assert db.session.get(AmbroseChat, recipient_recording) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=recipient_recording).count() == 0
        assert db.session.get(AmbroseChat, owner_recording) is not None
        assert db.session.get(AmbroseChat, recipient_ask) is not None


def test_group_limit_revoked_removes_recipient_chats_and_lifting_does_not_restore(people):
    from src.services.auto_shares import REVOKED, limit_member

    _, user_id, other_id, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        owner_recording = _chat_with_message(user, 'recording', 'Owner question', rec_id)
        recipient_recording = _chat_with_message(
            other, 'recording', 'Recipient question', rec_id)
        recipient_ask = _chat_with_message(other, 'ask', 'Recipient ask question')

        limit_member(rec_id, other_id, REVOKED)
        db.session.commit()

        assert db.session.get(AmbroseChat, recipient_recording) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=recipient_recording).count() == 0
        assert db.session.get(AmbroseChat, owner_recording) is not None
        assert db.session.get(AmbroseChat, recipient_ask) is not None

        limit_member(rec_id, other_id, None)
        db.session.commit()
        assert db.session.get(AmbroseChat, recipient_recording) is None


def test_recording_deletion_removes_recording_chats_and_keeps_ask_chats(people, monkeypatch):
    from src.services.recording_deletion import delete_recording_completely

    _, user_id, other_id, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        owner_recording = _chat_with_message(user, 'recording', 'Owner question', rec_id)
        recipient_recording = _chat_with_message(
            other, 'recording', 'Recipient question', rec_id)
        owner_ask = _chat_with_message(user, 'ask', 'Owner ask question')

        monkeypatch.setattr(
            'src.services.webhook_dispatch.emit_webhook_event', lambda **kwargs: None)
        monkeypatch.setattr(
            'src.file_exporter.mark_export_as_deleted', lambda recording_id: None)
        delete_recording_completely(
            db.session.get(Recording, rec_id),
            storage=SimpleNamespace(delete=lambda *args, **kwargs: None),
            audit_reason='user')

        assert db.session.get(Recording, rec_id) is None
        for chat_id in (owner_recording, recipient_recording):
            assert db.session.get(AmbroseChat, chat_id) is None
            assert AmbroseChatMessage.query.filter_by(chat_id=chat_id).count() == 0
        assert db.session.get(AmbroseChat, owner_ask) is not None
        assert AmbroseChatMessage.query.filter_by(chat_id=owner_ask).count() == 1


def test_account_deletion_removes_chats_and_keeps_other_users(people, monkeypatch):
    admin_id, user_id, other_id, rec_id = people
    with app.app_context():
        user = db.session.get(User, user_id)
        other = db.session.get(User, other_id)
        target_recording = _chat_with_message(
            other, 'recording', 'Target recording question', rec_id)
        target_ask = _chat_with_message(other, 'ask', 'Target ask question')
        keeper_ask = _chat_with_message(user, 'ask', 'Keeper ask question')

    monkeypatch.setattr('src.services.storage.get_storage_service', lambda: MagicMock())
    response = _client(admin_id).delete(f'/admin/users/{other_id}')
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()['success'] is True

    with app.app_context():
        assert db.session.get(User, other_id) is None
        for chat_id in (target_recording, target_ask):
            assert db.session.get(AmbroseChat, chat_id) is None
            assert AmbroseChatMessage.query.filter_by(chat_id=chat_id).count() == 0
        assert db.session.get(AmbroseChat, keeper_ask) is not None
        assert AmbroseChatMessage.query.filter_by(chat_id=keeper_ask).count() == 1


def test_admin_disable_hides_chats_but_keeps_rows_until_retention(people):
    admin_id, user_id, _, rec_id = people
    with app.app_context():
        system_settings.save('enable_persistent_chats', 'true')
        system_settings.save('chat_history_days', '30')
        system_settings.save('max_chats_per_recording', '0')
        system_settings.save('max_ask_chats_per_user', '0')
        user = db.session.get(User, user_id)
        old_chat = _chat_with_message(user, 'recording', 'Old question', rec_id)
        recent_chat = _chat_with_message(user, 'recording', 'Recent question', rec_id)
        row = db.session.get(AmbroseChat, old_chat)
        row.last_activity_at = datetime.utcnow() - timedelta(days=31)
        db.session.commit()

    response = _client(admin_id).post(
        '/admin/settings', json={'key': 'enable_persistent_chats', 'value': 'false'})
    assert response.status_code == 200, response.get_json()

    blocked = _client(user_id).get('/api/chats')
    assert blocked.status_code == 403
    assert blocked.get_json()['code'] == 'persistent_chats_disabled'

    with app.app_context():
        assert db.session.get(AmbroseChat, old_chat) is not None
        assert db.session.get(AmbroseChat, recent_chat) is not None
        assert AmbroseChatMessage.query.filter_by(chat_id=old_chat).count() == 1
        assert AmbroseChatMessage.query.filter_by(chat_id=recent_chat).count() == 1

    result = startup.prune_saved_chats(app)
    assert result['chats'] >= 1
    with app.app_context():
        assert db.session.get(AmbroseChat, old_chat) is None
        assert AmbroseChatMessage.query.filter_by(chat_id=old_chat).count() == 0
        assert db.session.get(AmbroseChat, recent_chat) is not None
        assert AmbroseChatMessage.query.filter_by(chat_id=recent_chat).count() == 1
