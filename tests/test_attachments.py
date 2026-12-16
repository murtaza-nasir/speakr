"""Recording files, their access boundary and the actual bytes charged."""

import io
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import quote

import pytest

from src.api import attachments
from src.app import app, db
from src.models import InternalShare, Recording, RecordingAttachment, SystemSetting, User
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
    keys = ('enable_attachments', 'max_attachment_size_mb', 'enable_internal_sharing')
    with app.app_context():
        saved = {row.key: row.value for row in SystemSetting.query.filter(SystemSetting.key.in_(keys))}
        for key in keys:
            monkeypatch.delenv(system_settings.setting(key).env, raising=False)
            system_settings.save(key, None)
    world.update(storage=storage, owner_client=login_client(app, world['owner']),
                 other_client=login_client(app, world['admin']), detail=f"/api/recordings/{world['rec']}")
    world['url'] = world['detail'] + '/attachments'
    yield world
    with app.app_context():
        db.session.rollback()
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
    assert c.get(url).status_code == c.delete(url).status_code == upload(files).status_code == 404
    assert admin.post('/admin/settings', json={'key': 'enable_attachments', 'value': True}).status_code == 200
    assert c.get(files['detail']).json['attachments'] == [item]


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
