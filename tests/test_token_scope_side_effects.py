"""A scoped token does not share or delete by a side effect of another action.

Without the share scope: no share comes into being, neither at once nor when a
recording completes later. Without the delete scope: no recording and no voice
data goes, also not by a retention period set on a tag.
"""

import json
import secrets
import uuid

import pytest

from src.app import app, db
from src.models import (APIToken, Folder, Group, GroupMembership, ProcessingJob, Recording, RecordingTag, Speaker,
                        Tag, User)
from src.utils.token_auth import hash_token
from tests.support import make_user

pytestmark = pytest.mark.usefixtures('disable_csrf', 'folders_on')


@pytest.fixture(autouse=True)
def _sharing_on(monkeypatch):
    import src.api.folders as folders
    import src.app as app_module
    monkeypatch.setattr(app_module, 'ENABLE_INTERNAL_SHARING', True, raising=False)
    monkeypatch.setattr(folders, 'ENABLE_INTERNAL_SHARING', True, raising=False)
    monkeypatch.setenv('ENABLE_INTERNAL_SHARING', 'true')


@pytest.fixture
def owner():
    """A group administrator with one more member in the group."""
    with app.app_context():
        user, member = make_user('scope'), make_user('member')
        group = Group(name=f'g_{uuid.uuid4().hex[:8]}')
        db.session.add(group)
        db.session.flush()
        db.session.add_all([GroupMembership(group_id=group.id, user_id=user.id, role='admin'),
                            GroupMembership(group_id=group.id, user_id=member.id, role='member')])
        db.session.commit()
        return user.id, group.id


def _call(uid, scopes, method, path, **kwargs):
    plain = 'tok-' + secrets.token_urlsafe(16)
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name='t',
                                scopes=json.dumps(sorted(scopes))))
        db.session.commit()
    return app.test_client().open(f'/api/v1{path}', method=method,
                                  headers={'Authorization': f'Bearer {plain}'}, **kwargs)


def _add(model, **fields):
    with app.app_context():
        row = model(**fields)
        db.session.add(row)
        db.session.commit()
        return row.id


def _recording(uid, **fields):
    fields.setdefault('status', 'COMPLETED')
    return _add(Recording, user_id=uid, title='private', original_filename='a.mp3',
                audio_path='local://recordings/none.mp3', mime_type='audio/mpeg', **fields)


def _needs(response, scope):
    body = response.get_json()
    assert response.status_code == 403, body
    assert body['code'] == 'insufficient_scope' and body['required_scopes'] == [scope]


@pytest.mark.parametrize('field', ['auto_share_on_apply', 'share_with_group_lead'])
@pytest.mark.parametrize('kind', ['tags', 'folders'])
def test_turning_on_sharing_needs_share_also_without_recordings(owner, kind, field):
    uid, group = owner
    model = Tag if kind == 'tags' else Folder
    source = _add(model, name=uuid.uuid4().hex[:8], user_id=uid, group_id=group,
                  auto_share_on_apply=False, share_with_group_lead=False)
    _needs(_call(uid, ['read', 'write'], 'PUT', f'/{kind}/{source}', json={field: True}), 'share')
    with app.app_context():
        assert not getattr(db.session.get(model, source), field)
    assert _call(uid, ['read', 'write'], 'PUT', f'/{kind}/{source}', json={'color': '#112233'}).status_code == 200
    assert _call(uid, ['write', 'share'], 'PUT', f'/{kind}/{source}', json={field: True}).status_code == 200
    # Narrower or equal sharing needs nothing more
    assert _call(uid, ['write'], 'PUT', f'/{kind}/{source}', json={field: True}).status_code == 200
    assert _call(uid, ['write'], 'PUT', f'/{kind}/{source}', json={field: False}).status_code == 200


@pytest.mark.parametrize('kind', ['tags', 'folders'])
def test_sharing_with_leads_only_after_everyone_is_narrower(owner, kind):
    uid, group = owner
    model = Tag if kind == 'tags' else Folder
    source = _add(model, name=uuid.uuid4().hex[:8], user_id=uid, group_id=group,
                  auto_share_on_apply=True, share_with_group_lead=False)
    r = _call(uid, ['write'], 'PUT', f'/{kind}/{source}',
              json={'auto_share_on_apply': False, 'share_with_group_lead': True})
    assert r.status_code == 200, r.get_json()


@pytest.mark.parametrize('kind', ['folder', 'tag'])
def test_a_merge_that_shares_needs_share(owner, kind, monkeypatch):
    uid, group = owner
    source = _add(Folder if kind == 'folder' else Tag, name=uuid.uuid4().hex[:8], user_id=uid, group_id=group,
                  auto_share_on_apply=True)
    first = _recording(uid, folder_id=source if kind == 'folder' else None)
    second = _recording(uid)
    if kind == 'tag':
        with app.app_context():
            db.session.add(RecordingTag(recording_id=first, tag_id=source, order=1))
            db.session.commit()
    monkeypatch.setattr('src.services.recording_merge._validate_sources',
                        lambda user, ids, storage, **kw: [db.session.get(Recording, i) for i in ids])
    with app.app_context():
        count = Recording.query.filter_by(user_id=uid).count()
    body = {'recording_ids': [first, second]}
    _needs(_call(uid, ['read', 'write'], 'POST', '/recordings/merge', json=body), 'share')
    with app.app_context():
        assert Recording.query.filter_by(user_id=uid).count() == count
    assert _call(uid, ['write', 'share'], 'POST', '/recordings/merge', json=body).status_code == 200


def _failed_upload(uid):
    rid = _recording(uid, status='FAILED')
    return rid, _add(ProcessingJob, user_id=uid, recording_id=rid, job_type='transcribe', status='failed',
                     is_new_upload=True)


def test_deleting_a_failed_upload_needs_delete(owner):
    uid, _ = owner
    rid, job = _failed_upload(uid)
    _needs(_call(uid, ['read', 'process'], 'DELETE', f'/jobs/{job}'), 'delete')
    with app.app_context():
        assert db.session.get(Recording, rid) and db.session.get(ProcessingJob, job)
    assert _call(uid, ['process', 'delete'], 'DELETE', f'/jobs/{job}').status_code == 200
    with app.app_context():
        assert db.session.get(Recording, rid) is None


def test_a_job_that_keeps_its_recording_needs_process_only(owner):
    uid, _ = owner
    rid = _recording(uid)
    job = _add(ProcessingJob, user_id=uid, recording_id=rid, job_type='transcribe', status='completed',
               is_new_upload=True)
    assert _call(uid, ['process'], 'DELETE', f'/jobs/{job}').status_code == 200
    with app.app_context():
        assert db.session.get(Recording, rid)


@pytest.mark.parametrize('route', ['web', 'v1'])
def test_a_failed_upload_stays_while_users_may_not_delete(owner, route, monkeypatch):
    uid, _ = owner
    rid, job = _failed_upload(uid)
    monkeypatch.setattr('src.services.recording_deletion.users_can_delete', lambda: False)
    if route == 'v1':
        r = _call(uid, ['process', 'delete'], 'DELETE', f'/jobs/{job}')
    else:
        client = app.test_client()
        with app.app_context():
            login_id = db.session.get(User, uid).get_id()
        with client.session_transaction() as sess:
            sess['_user_id'], sess['_fresh'] = login_id, True
        r = client.delete(f'/api/recordings/jobs/{job}')
    assert r.status_code == 403 and r.get_json()['code'] == 'recording_delete_admin_only'
    with app.app_context():
        assert db.session.get(Recording, rid)


def test_retention_on_a_tag_needs_delete(owner):
    uid, _ = owner
    name = uuid.uuid4().hex[:8]
    _needs(_call(uid, ['read', 'write'], 'POST', '/tags', json={'name': name, 'retention_days': 1}), 'delete')
    with app.app_context():
        assert Tag.query.filter_by(user_id=uid, name=name).count() == 0
    made = _call(uid, ['write', 'delete'], 'POST', '/tags', json={'name': name, 'retention_days': 30})
    assert made.status_code == 201
    tag = made.get_json()['id']
    _needs(_call(uid, ['write'], 'PUT', f'/tags/{tag}', json={'retention_days': 7}), 'delete')
    with app.app_context():
        assert db.session.get(Tag, tag).retention_days == 30
    for longer in (30, 60, None, -1):
        assert _call(uid, ['write'], 'PUT', f'/tags/{tag}', json={'retention_days': longer}).status_code == 200
    # Now protected: the end of the protection needs the scope as well
    _needs(_call(uid, ['write'], 'PUT', f'/tags/{tag}', json={'protect_from_deletion': False}), 'delete')


def test_the_end_of_a_folder_protection_needs_delete(owner):
    uid, _ = owner
    folder = _add(Folder, name=uuid.uuid4().hex[:8], user_id=uid, protect_from_deletion=True)
    _needs(_call(uid, ['write'], 'PUT', f'/folders/{folder}', json={'protect_from_deletion': False}), 'delete')
    assert _call(uid, ['write', 'delete'], 'PUT', f'/folders/{folder}',
                 json={'protect_from_deletion': False}).status_code == 200


def test_voice_data_needs_delete(owner):
    uid, _ = owner
    a, b = (_add(Speaker, name=uuid.uuid4().hex[:8], user_id=uid) for _ in range(2))
    _needs(_call(uid, ['read', 'write'], 'POST', f'/speakers/{a}/clear-embeddings'), 'delete')
    _needs(_call(uid, ['read', 'write'], 'POST', '/speakers/merge', json={'target_id': a, 'source_ids': [b]}), 'delete')
    with app.app_context():
        assert db.session.get(Speaker, b)
    assert _call(uid, ['delete'], 'POST', f'/speakers/{a}/clear-embeddings').status_code == 200


# --- a tag or a folder on a recording: how long it is kept -----------------

def _tagged(uid, *tags, **fields):
    rid = _recording(uid, **fields)
    with app.app_context():
        for order, tag in enumerate(tags, 1):
            db.session.add(RecordingTag(recording_id=rid, tag_id=tag, order=order, applied_by_owner=True))
        db.session.commit()
    return rid


def _on(rid):
    with app.app_context():
        r = db.session.get(Recording, rid)
        return {t.tag_id for t in r.tag_associations}, r.folder_id


def _both(uid, method, path, body, unchanged):
    """The request needs the delete scope, and a refusal changes nothing."""
    before = unchanged()
    _needs(_call(uid, ['read', 'write'], method, path, json=body), 'delete')
    assert unchanged() == before
    assert _call(uid, ['write', 'delete'], method, path, json=body).status_code == 200
    assert unchanged() != before


@pytest.mark.parametrize('how', ['post', 'put', 'batch'])
def test_a_tag_with_a_period_is_put_on_only_with_delete(owner, how):
    uid, _ = owner
    short = _add(Tag, name=uuid.uuid4().hex[:8], user_id=uid, retention_days=1)
    plain, protecting = (_add(Tag, name=uuid.uuid4().hex[:8], user_id=uid, **f)
                         for f in ({}, {'protect_from_deletion': True}))
    rid = _recording(uid)

    def request(tag):
        if how == 'batch':
            return 'PATCH', '/recordings/batch', {'recording_ids': [rid], 'updates': {'add_tag_ids': [tag]}}
        return how.upper(), f'/recordings/{rid}/tags', {'tag_ids': [tag]}
    method, path, body = request(plain)
    assert _call(uid, ['write'], method, path, json=body).status_code == 200
    _both(uid, *request(short), lambda: _on(rid))
    # On a protected recording the period deletes nothing
    kept = _tagged(uid, protecting)
    assert _call(uid, ['write'], 'POST', f'/recordings/{kept}/tags', json={'tag_ids': [short]}).status_code == 200


@pytest.mark.parametrize('how', ['delete', 'put', 'batch'])
def test_a_protecting_tag_is_taken_off_only_with_delete(owner, how):
    uid, _ = owner
    tag = _add(Tag, name=uuid.uuid4().hex[:8], user_id=uid, protect_from_deletion=True)
    rid = _tagged(uid, tag)
    _both(uid, *{'delete': ('DELETE', f'/recordings/{rid}/tags/{tag}', None),
                 'put': ('PUT', f'/recordings/{rid}/tags', {'tag_ids': []}),
                 'batch': ('PATCH', '/recordings/batch',
                           {'recording_ids': [rid], 'updates': {'remove_tag_ids': [tag]}})}[how], lambda: _on(rid))


@pytest.mark.parametrize('how', ['patch', 'batch'])
def test_a_recording_leaves_a_protecting_folder_only_with_delete(owner, how):
    uid, _ = owner
    protecting, plain = (_add(Folder, name=uuid.uuid4().hex[:8], user_id=uid, protect_from_deletion=p)
                         for p in (True, False))
    for target in (None, plain):
        rid = _recording(uid, folder_id=protecting)
        _both(uid, 'PATCH', *((f'/recordings/{rid}', {'folder_id': target}) if how == 'patch' else (
            '/recordings/batch', {'recording_ids': [rid], 'updates': {'folder_id': target}})), lambda: _on(rid))
    rid = _recording(uid, folder_id=plain)
    assert _call(uid, ['write'], 'PATCH', f'/recordings/{rid}', json={'folder_id': None}).status_code == 200


def test_ending_a_period_longer_than_the_global_one_needs_delete(owner, monkeypatch):
    from src.services import retention
    uid, _ = owner
    monkeypatch.setattr(retention, 'GLOBAL_RETENTION_DAYS', 30, raising=False)
    for days, needed in ((365, True), (7, False)):
        tag = _add(Tag, name=uuid.uuid4().hex[:8], user_id=uid, retention_days=days)
        r = _call(uid, ['write'], 'PUT', f'/tags/{tag}', json={'retention_days': None})
        if needed:
            _needs(r, 'delete')
        else:
            assert r.status_code == 200, r.get_json()


def test_a_merge_leaves_an_unusable_sharing_tag_behind_without_share(owner, monkeypatch):
    uid, _ = owner
    with app.app_context():
        other = make_user('other')
        group = Group(name=f'g_{uuid.uuid4().hex[:8]}')
        db.session.add(group)
        db.session.commit()
        db.session.add(GroupMembership(group_id=group.id, user_id=other.id, role='member'))
        db.session.commit()
        other_id, group_id = other.id, group.id
    tag = _add(Tag, name=uuid.uuid4().hex[:8], user_id=other_id, group_id=group_id, auto_share_on_apply=True)
    ids = [_tagged(uid, tag), _recording(uid)]
    monkeypatch.setattr('src.services.recording_merge._validate_sources',
                        lambda user, ids, storage, **kw: [db.session.get(Recording, i) for i in ids])
    r = _call(uid, ['write'], 'POST', '/recordings/merge', json={'recording_ids': ids})
    assert r.status_code == 200, r.get_json()
