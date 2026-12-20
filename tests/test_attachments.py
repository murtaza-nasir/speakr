"""Recording files, their access boundary and the actual bytes charged."""

import io
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest

from src.api import attachments
from src.app import app, db
from src.models import InternalShare, Recording, RecordingAttachment, Share, SystemSetting, User
from src.services import storage_quota
from src.services.storage import StorageService
from src.services.storage.factory import StorageSettings
from src.utils import system_settings
from tests.support import login_client

MB = 1024 * 1024


@pytest.fixture
def files(world, tmp_path, monkeypatch):
    storage = StorageService(StorageSettings(
        backend='local', local_root=str(tmp_path), key_prefix='custom', staging_dir=str(tmp_path / '_staging'),
        presign_ttl_seconds=60, presign_public_ttl_seconds=60, s3_bucket_name='bucket'))
    monkeypatch.setattr(attachments, 'get_storage_service', lambda: storage)
    keys = ('enable_attachments', 'max_attachment_size_mb', 'max_attachments_per_recording',
            'allowed_attachment_extensions', 'enable_internal_sharing', 'enable_public_sharing',
            'allow_public_attachments')
    with app.app_context():
        saved = {row.key: row.value for row in SystemSetting.query.filter(SystemSetting.key.in_(keys))}
        for key in keys:
            monkeypatch.delenv(system_settings.setting(key).env, raising=False)
            system_settings.save(key, None)
        # Attachments are off on a new install: these tests turn them on, as an
        # administrator does in System Settings.
        system_settings.save('enable_attachments', 'true')
    world.update(storage=storage, owner_client=login_client(app, world['owner']),
                 other_client=login_client(app, world['admin']), detail=f"/api/recordings/{world['rec']}")
    world['url'] = world['detail'] + '/attachments'
    yield world
    with app.app_context():
        db.session.rollback()
        Share.query.filter_by(user_id=world['owner']).delete()
        for model in (RecordingAttachment, InternalShare):
            model.query.filter_by(recording_id=world['rec']).delete()
        db.session.commit()
        for key in keys:
            system_settings.save(key, saved.get(key))


def upload(files, data=b'content', name='slides.pdf', client=None):
    return (client or files['owner_client']).post(
        files['url'], data={'file': (io.BytesIO(data), name, 'text/html')})


def test_round_trip_and_detail_etag(files):
    c = files['owner_client']
    detail = c.get(files['detail'])
    assert detail.json['attachments'] == []
    for _ in range(2):
        response = upload(files, name=r'C:\\fakepath\\合同.pdf')
        assert response.status_code == 201
        item = response.json
        assert item == {'id': item['id'], 'filename': '合同.pdf', 'file_size': 7}
    changed = c.get(files['detail'], headers={'If-None-Match': detail.headers['ETag']})
    first, second = changed.json['attachments']
    assert first['id'] != second['id']
    with app.app_context():
        row = db.session.get(RecordingAttachment, first['id'])
        assert row.locator.startswith('local://custom/') and '合同' not in row.locator
        assert storage_quota.storage_used(files['owner']) == 14
    url = files['url'] + '/' + first['id']
    with c.get(url) as download:
        assert download.data == b'content'
        assert download.mimetype == 'application/octet-stream'
        assert download.headers['Content-Disposition'] == (
            "attachment; filename=\"attachment.pdf\"; filename*=UTF-8''" + quote("合同.pdf"))
        assert download.headers['X-Content-Type-Options'] == 'nosniff'
        assert download.cache_control.no_store
    assert c.delete(url).status_code == 204
    assert c.get(url).status_code == 404
    assert c.get(files['detail']).json['attachments'] == [second]
    with app.app_context():
        assert storage_quota.storage_used(files['owner']) == 7
        assert not files['storage'].exists(row.locator)


def test_web_edits_that_replace_the_open_recording_keep_its_materials(files):
    owner = files['owner_client']
    item = upload(files).json
    saved = owner.post('/save', json={'id': files['rec'], 'notes': 'Follow up'})
    edited = owner.post(f"/recording/{files['rec']}/update_speakers",
                        json={'speaker_map': {'SPEAKER_00': {'name': 'Jordan'}}})
    for response in (saved, edited):
        assert response.status_code == 200
        recording = response.json['recording']
        assert recording['is_owner'] and recording['notes'] == 'Follow up'
        assert recording['attachments'] == [item]


def test_only_owner_writes_and_every_read_checks_the_recording(files):
    owner, other = files['owner_client'], files['other_client']
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    assert other.get(url).status_code == 404
    assert other.delete(url).status_code == 404
    assert upload(files, client=other).status_code == 404
    with app.app_context():
        system_settings.save('enable_internal_sharing', 'true')
        db.session.add(InternalShare(recording_id=files['rec'], owner_id=files['owner'],
                                     shared_with_user_id=files['admin'], can_edit=True))
        other_rec = Recording(user_id=files['owner'], title='Other recording')
        db.session.add(other_rec)
        db.session.commit()
        wrong = f"/api/recordings/{other_rec.id}/attachments/{item['id']}"
    assert owner.get(wrong).status_code == owner.delete(wrong).status_code == 404
    assert other.get(files['detail']).json['attachments'] == [item]
    with other.get(url) as response:
        assert response.data == b'content'
    assert other.delete(url).status_code == 403
    assert upload(files, client=other).status_code == 403
    with app.app_context():
        system_settings.save('enable_internal_sharing', 'false')
    assert other.get(url).status_code == 404


def test_switch_hides_existing_files_and_blocks_direct_requests(files):
    c = files['owner_client']
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    admin = files['other_client']
    assert c.post('/admin/settings', json={'key': 'enable_attachments', 'value': False}).status_code == 403
    assert admin.post('/admin/settings', json={'key': 'enable_attachments', 'value': False}).status_code == 200
    assert 'attachments' not in c.get(files['detail']).json
    assert c.get(url).status_code == upload(files).status_code == 404
    assert admin.post('/admin/settings', json={'key': 'enable_attachments', 'value': True}).status_code == 200
    assert c.get(files['detail']).json['attachments'] == [item]


def test_attachments_are_off_until_an_administrator_turns_them_on(files, tmp_path):
    owner = files['owner_client']
    assert system_settings.setting('enable_attachments').default is False
    with app.app_context():
        system_settings.save('enable_attachments', None)
        assert system_settings.get('enable_attachments') is False
    # No list in the recording, so the page draws no file control
    assert 'attachments' not in owner.get(files['detail']).json
    assert owner.get('/api/config').json['enable_attachments'] is False
    assert upload(files).status_code == 404
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    assert not owner.get('/api/permissions/can-share-publicly').json['can_share_attachments']
    assert _link(files, share_attachments=True).status_code == 403


def test_the_owner_still_removes_a_stored_file_while_attachments_are_off(files):
    owner, other = files['owner_client'], files['other_client']
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    with app.app_context():
        row = db.session.get(RecordingAttachment, item['id'])
        locator = row.locator
        system_settings.save('enable_attachments', 'false')
        assert storage_quota.storage_used(files['owner']) == 7
    # Download and upload stay blocked; only the owner's delete answers
    assert owner.get(url).status_code == upload(files).status_code == 404
    assert other.delete(url).status_code == 404
    assert owner.delete(files['url'] + '/' + '0' * 32).status_code == 404
    assert owner.delete(url).status_code == 204
    with app.app_context():
        assert db.session.get(RecordingAttachment, item['id']) is None
        assert not files['storage'].exists(locator)
        assert storage_quota.storage_used(files['owner']) == 0


def test_a_recording_takes_a_limited_number_of_files(files, tmp_path):
    owner = files['owner_client']
    assert system_settings.setting('max_attachments_per_recording').default == 20
    assert owner.get('/api/config').json['max_attachments_per_recording'] == 20
    with app.app_context():
        system_settings.save('max_attachments_per_recording', '2')
    first = upload(files, name='one.pdf').json
    assert upload(files, name='two.pdf').status_code == 201
    stored = sorted(p for p in tmp_path.rglob('*') if p.is_file())
    # A full recording is refused before anything is written to the storage
    with patch.object(files['storage'], 'save_fileobj', wraps=files['storage'].save_fileobj) as written:
        refused = upload(files, name='three.pdf')
    assert written.call_count == 0
    assert refused.status_code == 409
    assert refused.json['code'] == 'too_many_attachments' and refused.json['max_files'] == 2
    assert '2' in refused.json['error']
    # Nothing was stored for the refused file
    assert sorted(p for p in tmp_path.rglob('*') if p.is_file()) == stored
    assert len(owner.get(files['detail']).json['attachments']) == 2
    # Room again after a file is removed, and after the limit is raised
    assert owner.delete(files['url'] + '/' + first['id']).status_code == 204
    assert upload(files, name='three.pdf').status_code == 201
    assert upload(files, name='four.pdf').status_code == 409
    with app.app_context():
        system_settings.save('max_attachments_per_recording', '3')
    assert upload(files, name='four.pdf').status_code == 201
    # A lowered limit keeps the files that are already attached
    with app.app_context():
        system_settings.save('max_attachments_per_recording', '1')
    assert len(owner.get(files['detail']).json['attachments']) == 3
    assert upload(files, name='five.pdf').status_code == 409


def test_the_limit_holds_when_another_upload_finished_during_the_storage_write(files, tmp_path):
    storage = files['storage']
    save = storage.save_fileobj
    with app.app_context():
        system_settings.save('max_attachments_per_recording', '1')

    def while_uploading(*args, **kwargs):
        stored = save(*args, **kwargs)
        # Another upload of the same owner was committed after the first count.
        with app.app_context():
            db.session.add(RecordingAttachment(recording_id=files['rec'], filename='other.pdf',
                                               file_size=3, locator='local://custom/other'))
            db.session.commit()
        return stored

    with patch.object(storage, 'save_fileobj', side_effect=while_uploading):
        assert upload(files).status_code == 409
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    assert [a['filename'] for a in files['owner_client'].get(files['detail']).json['attachments']] == ['other.pdf']


def test_the_request_is_refused_before_a_body_past_the_ceiling_is_read(files):
    """The size limit is for the file; the request (the file and its multipart
    envelope) has a ceiling of the limit plus 64 KiB, set before the form is
    read. A body past the ceiling is refused whole, also when its file part
    alone is within the limit."""
    with app.app_context():
        system_settings.save('max_attachment_size_mb', '1')
    owner = files['owner_client']
    within = owner.post(files['url'], data={'file': (io.BytesIO(b'x' * MB), 'slides.pdf'), 'note': 'y' * 1024})
    assert within.status_code == 201
    past = owner.post(files['url'], data={'file': (io.BytesIO(b'x' * MB), 'slides.pdf'), 'note': 'y' * (80 * 1024)})
    assert past.status_code == 413
    assert past.json['code'] == 'file_too_large_max' and past.json['max_size_mb'] == 1
    assert len(owner.get(files['detail']).json['attachments']) == 1
    # Only uploads have the ceiling: other requests keep the limit of the app
    with app.test_request_context(files['url'], method='POST'):
        app.preprocess_request()
        from flask import request
        assert request.max_content_length == MB + 64 * 1024
    with app.test_request_context(files['url'] + '/abc', method='DELETE'):
        app.preprocess_request()
        from flask import request
        assert request.max_content_length == app.config['MAX_CONTENT_LENGTH']


def test_limit_counts_file_bytes_and_honors_changes(files):
    assert upload(files, b'x' * (10 * MB)).status_code == 201
    assert upload(files, b'x' * (10 * MB + 1)).status_code == 413
    with app.app_context():
        system_settings.save('max_attachment_size_mb', '1')
    for size in (MB + 1, 2 * MB):
        response = upload(files, b'x' * size)
        assert response.status_code == 413 and response.json['max_size_mb'] == 1
    assert upload(files, b'').status_code == 400
    assert upload(files, name='../..').status_code == 400
    assert files['owner_client'].post(files['url']).status_code == 400
    assert len(files['owner_client'].get(files['detail']).json['attachments']) == 1


def test_quota_and_rollback_leave_no_object(files, tmp_path):
    with app.app_context():
        db.session.get(User, files['owner']).storage_quota_mb = 1
        db.session.commit()
    assert upload(files, b'x' * (MB + 1)).status_code == 507
    with patch.object(storage_quota, 'reserve_room', side_effect=storage_quota.StorageQuotaExceeded(MB, MB)):
        assert upload(files).status_code == 507
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    assert files['owner_client'].get(files['detail']).json['attachments'] == []


def test_upload_rechecks_the_destination_after_slow_storage_io(files, tmp_path):
    storage = files['storage']
    save = storage.save_fileobj

    def while_uploading(*args, **kwargs):
        stored = save(*args, **kwargs)
        # Another transaction changed the recording after the initial check.
        with app.app_context():
            db.session.get(Recording, files['rec']).user_id = files['admin']
            db.session.commit()
        return stored

    with patch.object(storage, 'save_fileobj', side_effect=while_uploading):
        assert upload(files).status_code == 404
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    assert files['other_client'].get(files['detail']).json['attachments'] == []


def test_storage_errors_do_not_publish_partial_files_or_forget_failed_deletions(files, tmp_path):
    storage = files['storage']
    save = storage.save_fileobj

    def interrupted(*args, **kwargs):
        save(*args, **kwargs)
        raise OSError('storage error')

    with patch.object(storage, 'save_fileobj', side_effect=interrupted):
        assert upload(files).status_code == 500
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    item = upload(files).json
    owner = files['owner_client']
    with patch.object(storage, 'delete', side_effect=OSError('storage error')):
        assert owner.delete(files['url'] + '/' + item['id']).status_code == 500
    assert owner.get(files['detail']).json['attachments'] == [item]
    with app.app_context():
        row = db.session.get(RecordingAttachment, item['id'])
        assert row is not None and storage.exists(row.locator)


def test_a_failed_commit_of_a_removal_keeps_the_row_and_its_stored_object(files):
    owner = files['owner_client']
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    with app.app_context():
        locator = db.session.get(RecordingAttachment, item['id']).locator
    deleted = []
    storage = files['storage']
    remove = storage.delete

    def tracked(value, **kwargs):
        deleted.append(value)
        return remove(value, **kwargs)

    with patch.object(storage, 'delete', side_effect=tracked), \
         patch.object(db.session, 'commit', side_effect=RuntimeError('database error')):
        assert owner.delete(url).status_code == 500
    # The object was not touched, and the row still points at it
    assert deleted == []
    assert storage.exists(locator)
    assert owner.get(files['detail']).json['attachments'] == [item]
    with owner.get(url) as download:
        assert download.data == b'content'
    assert owner.delete(url).status_code == 204
    assert not storage.exists(locator)


def test_s3_download_is_proxied_and_the_temporary_copy_is_removed(files):
    storage = files['storage']
    storage.settings.backend = 's3'
    client = storage.s3._client = Mock()
    client.head_object.return_value = {'ContentLength': 7}
    client.download_file.side_effect = lambda bucket, key, name: Path(name).write_bytes(b'content')
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    with files['owner_client'].get(url) as response:
        assert response.data == b'content'
        assert response.headers['Content-Disposition'].startswith('attachment;')
    client.generate_presigned_url.assert_not_called()
    bucket, key, path = client.download_file.call_args.args
    assert bucket == 'bucket' and key.startswith('custom/')
    assert not Path(path).exists()
    assert files['owner_client'].delete(url).status_code == 204
    client.delete_object.assert_called_once_with(Bucket=bucket, Key=key)


def _link(files, **flags):
    return files['owner_client'].post(f"/api/recording/{files['rec']}/share", json=flags,
                                      base_url='https://localhost')


def _public_data(visitor, url):
    page = visitor.get(url)
    assert page.status_code == 200
    return json.loads(re.search(r'id="share-data">(.*?)</script>', page.text, re.S).group(1))


def test_links_opt_in_independently_of_notes_and_recheck_every_download(files):
    owner, visitor = files['owner_client'], app.test_client()
    link = _link(files, share_notes=False).json['share']
    assert link['share_attachments'] is False
    item = upload(files, name='private.pdf').json
    page = f"/share/{link['public_id']}"
    download = f"/share/attachments/{link['public_id']}/{item['id']}"
    update = f"/api/share/{link['id']}"
    assert 'private.pdf' not in visitor.get(page).text
    assert visitor.get(download).status_code == 404
    assert owner.put(update, json={'share_attachments': 'maybe'}).status_code == 400
    assert owner.put(update, json={'share_attachments': True}).status_code == 200
    data = _public_data(visitor, page)
    assert data['attachments'] == [item] and data['notes'] is None
    assert owner.put(update, json={'share_summary': False}).json['share']['share_attachments']
    with visitor.get(download) as response:
        assert response.data == b'content'
        assert response.headers['Content-Disposition'].startswith('attachment;')
        assert response.cache_control.no_store
    assert owner.put(update, json={'share_attachments': 'false'}).status_code == 200
    assert visitor.get(download).status_code == 404
    assert _link(files, share_attachments=True).json['share']['id'] == link['id']
    assert owner.delete(update).status_code == 200
    assert visitor.get(download).status_code == 404


@pytest.mark.parametrize('switch', ['allow_public_attachments', 'enable_attachments'])
def test_admin_restricts_even_an_existing_link(files, switch):
    visitor = app.test_client()
    link = _link(files, share_attachments=True).json['share']
    item = upload(files, name='later.pdf').json
    page = f"/share/{link['public_id']}"
    url = f"/share/attachments/{link['public_id']}/{item['id']}"
    assert _public_data(visitor, page)['attachments'] == [item]
    with app.app_context():
        system_settings.save(switch, 'false')
    assert 'later.pdf' not in visitor.get(page).text
    assert visitor.get(url).status_code == 404
    assert _link(files, force_new=True, share_attachments=True).status_code == 403
    c = files['owner_client']
    assert not c.get('/api/permissions/can-share-publicly').json['can_share_attachments']
    assert c.put(f"/api/share/{link['id']}", json={'share_attachments': True}).status_code == 403
    assert c.post(f"/api/v1/recordings/{files['rec']}/share", json={'share_attachments': True},
                  base_url='https://localhost').status_code == 403
    if switch == 'allow_public_attachments':
        with c.get(files['url'] + '/' + item['id']) as response:
            assert response.data == b'content'


@pytest.mark.parametrize('reason', ['expired', 'permission', 'sharing_off', 'another_recording'])
def test_public_download_needs_an_active_link_for_this_recording(files, reason):
    item = upload(files).json
    link = _link(files, share_attachments=True).json['share']
    with app.app_context():
        share = db.session.get(Share, link['id'])
        if reason == 'expired':
            share.expires_at = datetime.utcnow() - timedelta(seconds=1)
        elif reason == 'permission':
            share.user.can_share_publicly = False
        elif reason == 'sharing_off':
            system_settings.save('enable_public_sharing', 'false')
        else:
            share.recording = Recording(user_id=files['owner'], title='Other')
        db.session.commit()
    url = f"/share/attachments/{link['public_id']}/{item['id']}"
    assert app.test_client().get(url).status_code == 404


def test_download_without_caller_authorization_is_not_exposed(files, caplog):
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    with app.test_request_context(url):
        with caplog.at_level(logging.WARNING):
            response, status = attachments._download(files['rec'], item['id'])
    assert status == 404
    assert response.get_json()['code'] == 'not_found'
    assert 'without caller authorization' in caplog.text
    # The routes still gate, and an authorized caller still downloads.
    assert files['other_client'].get(url).status_code == 404
    with files['owner_client'].get(url) as download:
        assert download.data == b'content'


def test_cleanup_failure_after_the_reserve_is_logged_with_the_locator(files, caplog):
    storage = files['storage']
    orphans = []

    def failing_delete(locator, **kwargs):
        orphans.append(locator)
        raise OSError('storage error')

    with patch.object(storage_quota, 'reserve_room',
                      side_effect=storage_quota.StorageQuotaExceeded(MB, MB)), \
            patch.object(storage, 'delete', side_effect=failing_delete):
        with caplog.at_level(logging.WARNING):
            response = upload(files)
    assert response.status_code == 507
    assert orphans
    assert 'orphaned' in caplog.text and orphans[0] in caplog.text


def test_upload_with_none_filename_is_a_400_not_a_crash(files, monkeypatch):
    from types import SimpleNamespace

    from werkzeug.datastructures import FileStorage, ImmutableMultiDict

    fake_files = ImmutableMultiDict({'file': FileStorage(stream=io.BytesIO(b'content'), filename=None)})
    monkeypatch.setattr(attachments, 'request', SimpleNamespace(files=fake_files, method='POST'))
    with app.app_context():
        monkeypatch.setattr(attachments, 'current_user', db.session.get(User, files['owner']))
    owner_client = files['owner_client']
    owner_client.get(files['detail'])
    cookie = f"session={owner_client.get_cookie('session').value}"
    with app.test_request_context(files['url'], method='POST', headers={'Cookie': cookie}):
        response, status = attachments.upload_attachment(files['rec'])
    assert status == 400
    assert response.get_json()['code'] == 'no_file_selected'


def test_delete_restore_failure_logs_the_locator(files, caplog):
    item = upload(files).json
    url = files['url'] + '/' + item['id']
    with app.app_context():
        locator = db.session.get(RecordingAttachment, item['id']).locator
    storage = files['storage']
    real_commit = db.session.commit
    commits = []

    def flaky_commit(*args, **kwargs):
        commits.append(1)
        if len(commits) == 1:
            return real_commit(*args, **kwargs)
        raise RuntimeError('database error')

    with patch.object(storage, 'delete', side_effect=OSError('storage error')), \
            patch.object(db.session, 'commit', side_effect=flaky_commit):
        with caplog.at_level(logging.ERROR):
            response = files['owner_client'].delete(url)
    assert response.status_code == 500
    assert locator in caplog.text and 'could not be restored' in caplog.text
    # The row could not be put back, but the object is still there to retry.
    with app.app_context():
        assert db.session.get(RecordingAttachment, item['id']) is None
    assert storage.exists(locator)


def test_upload_answers_404_when_the_recording_disappears_during_the_storage_write(files, tmp_path):
    storage = files['storage']
    save = storage.save_fileobj

    def while_uploading(*args, **kwargs):
        stored = save(*args, **kwargs)
        with app.app_context():
            db.session.delete(db.session.get(Recording, files['rec']))
            db.session.commit()
        return stored

    with patch.object(storage, 'save_fileobj', side_effect=while_uploading):
        assert upload(files).status_code == 404
    assert not any(p.is_file() for p in tmp_path.rglob('*'))


def test_an_empty_extension_list_keeps_every_file(files):
    assert upload(files, name='agenda').status_code == 201
    assert upload(files, name='tool.exe', data=b'exe').status_code == 201


def test_a_list_allows_only_the_final_extension(files, tmp_path):
    owner = files['owner_client']
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', 'pdf, txt')
    kept = upload(files, name='合同.PDF', data=b'pdf').json
    assert kept['filename'] == '合同.PDF'
    assert upload(files, name='notes.txt.', data=b'txt').status_code == 201
    assert upload(files, name='virus.exe.pdf', data=b'pdf-exe').status_code == 201
    refused = {
        'slides.docx': 'attachment_extension_not_allowed',
        'virus.pdf.exe': 'attachment_extension_not_allowed',
        'malware.exe.': 'attachment_extension_not_allowed',
        'agenda': 'attachment_extension_not_allowed',
        'notes.tar.gz': 'attachment_extension_not_allowed',
        'empty.exe': 'attachment_extension_not_allowed',
    }
    for name, code in refused.items():
        response = upload(files, data=b'', name=name)
        assert response.status_code == 400, name
        assert response.json['code'] == code, name
        assert 'pdf, txt' in response.json['error']
    with app.app_context():
        assert storage_quota.storage_used(files['owner']) == len(b'pdf') + len(b'txt') + len(b'pdf-exe')
    names = {item['filename'] for item in owner.get(files['detail']).json['attachments']}
    assert names == {'合同.PDF', 'notes.txt', 'virus.exe.pdf'}
    # A stored file stays available after its extension leaves the list.
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', 'txt')
    url = files['url'] + '/' + kept['id']
    with owner.get(url) as download:
        assert download.data == b'pdf'
    assert upload(files, name='more.pdf').status_code == 400
    assert owner.delete(url).status_code == 204
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', 'gz')
    assert upload(files, name='notes.tar.gz', data=b'gz').status_code == 201


def test_an_unreadable_extension_list_blocks_every_new_file(files, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(system_settings, '_warned_env_values', set())
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'doc, docx; zip, ../bat')
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', None)
        assert system_settings.get('allowed_attachment_extensions') == 'doc, docx; zip, ../bat'
        # The start of Speakr names the invalid entry in the log.
        with caplog.at_level(logging.WARNING, logger=app.logger.name):
            assert system_settings.warn_unreadable_env(app.logger) is True
    warnings = [r.getMessage() for r in caplog.records if 'ALLOWED_ATTACHMENT_EXTENSIONS' in r.getMessage()]
    assert len(warnings) == 1
    assert "has invalid entries: '../bat'. Every new attachment is refused" in warnings[0]
    caplog.clear()
    # Every name is refused, also one whose extension is a valid entry.
    with caplog.at_level(logging.WARNING):
        for name in ('notes.doc', 'notes.zip', 'notes.bat', 'agenda'):
            refused = upload(files, name=name, data=b'doc')
            assert refused.status_code == 400, name
            assert refused.json['code'] == 'attachment_extensions_invalid', name
            assert refused.json['code'] != 'attachment_extension_not_allowed'
        config = files['owner_client'].get('/api/config').json
    # No request logs the warning again.
    assert not [r for r in caplog.records if 'ALLOWED_ATTACHMENT_EXTENSIONS' in r.getMessage()]
    assert not any(p.is_file() for p in tmp_path.rglob('*'))
    with app.app_context():
        assert storage_quota.storage_used(files['owner']) == 0
    assert config['allowed_attachment_extensions'] is None
    listed = next(row for row in files['other_client'].get('/admin/settings').json
                  if row['key'] == 'allowed_attachment_extensions')
    assert listed['value'] == 'doc, docx; zip, ../bat'
    # A saved list applies in place of the unreadable .env value.
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', 'doc')
    assert upload(files, name='notes.doc', data=b'doc').status_code == 201
    assert upload(files, name='notes.zip', data=b'zip').json['code'] == 'attachment_extension_not_allowed'
    assert files['owner_client'].get('/api/config').json['allowed_attachment_extensions'] == 'doc'


def test_a_list_from_env_with_any_separator_is_applied(files, monkeypatch):
    with app.app_context():
        system_settings.save('allowed_attachment_extensions', None)
    for value in ('pdf txt', 'pdf; txt', '.pdf, .txt,', 'PDF\ntxt'):
        monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', value)
        assert files['owner_client'].get('/api/config').json['allowed_attachment_extensions'] == 'pdf,txt', value
        assert upload(files, name='a.txt', data=b't').status_code == 201, value
        refused = upload(files, name='a.docx', data=b'd')
        assert refused.status_code == 400 and refused.json['code'] == 'attachment_extension_not_allowed', value
        assert 'pdf, txt' in refused.json['error']
    # Separators without an entry allow every extension, as an empty value does.
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', ', ;')
    assert files['owner_client'].get('/api/config').json['allowed_attachment_extensions'] == ''
    assert upload(files, name='a.docx', data=b'd').status_code == 201
    assert upload(files, name='agenda', data=b'd').status_code == 201


def test_startup_logs_an_invalid_extension_list_once(files, monkeypatch, caplog):
    """run_startup_tasks is where the warning is logged."""
    from src.config import startup
    monkeypatch.setattr(system_settings, '_warned_env_values', set())
    monkeypatch.setenv('SPEAKR_SKIP_BACKGROUND_TASKS', 'true')
    monkeypatch.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'pdf, *.docx')
    limit = app.config.get('MAX_CONTENT_LENGTH')
    try:
        with caplog.at_level(logging.WARNING, logger=app.logger.name):
            startup.run_startup_tasks(app)
            startup.run_startup_tasks(app)
    finally:
        app.config['MAX_CONTENT_LENGTH'] = limit
    lines = [r.getMessage() for r in caplog.records if 'ALLOWED_ATTACHMENT_EXTENSIONS' in r.getMessage()]
    assert len(lines) == 1 and "invalid entries: '*.docx'" in lines[0]

