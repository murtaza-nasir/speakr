"""An email address names the account with that address and nobody else.

A person could register the email address of somebody else as username and
receive what was shared with that address (GHSA-4rqg-4c27-rph8). New usernames
with an @ must be the account's own email address, and a typed email address
never finds an account by its username.

SHARED-DB: every row made here is removed afterwards.
"""

import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.api.groups as groups_module
import src.api.shares as shares_module
import src.app as app_module
from src.app import app, db
from src.models import (Group, GroupMembership, InternalShare, Recording, ShareAuditLog, SharedRecordingState,
                        SystemSetting, User)
from src.services import user_lookup

app.config['WTF_CSRF_ENABLED'] = False
PASSWORD = 'Correct#Horse42'
SETTINGS = ('user_search_scope', 'allow_registration')


class World:
    pass


@pytest.fixture
def world(monkeypatch):
    for module in (app_module, shares_module, groups_module):
        monkeypatch.setattr(module, 'ENABLE_INTERNAL_SHARING', True, raising=False)
    monkeypatch.delenv('USER_SEARCH_SCOPE', raising=False)
    monkeypatch.delenv('REGISTRATION_ALLOWED_DOMAINS', raising=False)
    w = World()
    w.tok = uuid.uuid4().hex[:6]
    w.bob_email = f'b{w.tok}@corp.com'
    with app.app_context():
        rows = {key: SystemSetting.query.filter_by(key=key).first() for key in SETTINGS}
        saved = {key: None if row is None else (row.value, row.setting_type) for key, row in rows.items()}
        SystemSetting.set_setting('allow_registration', 'true', None, 'boolean')

        def add(username, email, **kw):
            user = User(username=username, email=email, password='x', **kw)
            db.session.add(user)
            db.session.commit()
            return user.id
        w.add = add
        w.owner = add(f'o{w.tok}', f'o{w.tok}@corp.com')
        w.bob = add(f'bob{w.tok}', w.bob_email)
        w.admin = add(f'a{w.tok}', f'a{w.tok}@corp.com', is_admin=True)
        # An account from before the rule, with Bob's address as username
        w.other = add(w.bob_email, f'x{w.tok}@evil.com')
        recording = Recording(user_id=w.owner, title='t', audio_path='/tmp/x.mp3', status='COMPLETED')
        group = Group(name=f'g{w.tok}')
        db.session.add_all([recording, group])
        db.session.commit()
        w.rec, w.group = recording.id, group.id
        db.session.add(GroupMembership(group_id=w.group, user_id=w.owner, role='admin'))
        db.session.commit()
    yield w
    with app.app_context():
        db.session.rollback()
        for model in (ShareAuditLog, SharedRecordingState, InternalShare):
            model.query.filter_by(recording_id=w.rec).delete(synchronize_session=False)
        Recording.query.filter_by(id=w.rec).delete(synchronize_session=False)
        GroupMembership.query.filter_by(group_id=w.group).delete(synchronize_session=False)
        Group.query.filter_by(id=w.group).delete(synchronize_session=False)
        User.query.filter(User.email.contains(w.tok)).delete(synchronize_session=False)
        for key, old in saved.items():
            if old is None:
                SystemSetting.query.filter_by(key=key).delete(synchronize_session=False)
            else:
                SystemSetting.set_setting(key, old[0], None, old[1])
        db.session.commit()


def _client(user_id):
    client = app.test_client()
    with client.session_transaction() as s:
        s['_user_id'] = str(user_id)
        s['_fresh'] = True
    return client


def _level(value):
    with app.app_context():
        SystemSetting.set_setting('user_search_scope', value, None, 'string')


def _shared_with(w):
    with app.app_context():
        return {s.shared_with_user_id for s in InternalShare.query.filter_by(recording_id=w.rec)}


def _search(w, query, user=None):
    return [row['id'] for row in _client(user or w.owner).get('/api/users/search', query_string={'q': query}).get_json()]


@pytest.mark.parametrize('level', ('everyone', 'groups', 'exact'))
@pytest.mark.parametrize('change_case', (False, True))
def test_share_by_email_reaches_the_owner_of_the_address(world, level, change_case):
    _level(level)
    typed = world.bob_email.upper() if change_case else world.bob_email
    response = _client(world.owner).post(f'/api/recordings/{world.rec}/share-internal', json={'identifier': typed})
    assert response.status_code == 201
    assert _shared_with(world) == {world.bob}


def test_batch_share_by_email_reaches_the_owner_of_the_address(world):
    _level('exact')
    response = _client(world.owner).post(f'/api/recordings/{world.rec}/share-internal',
                                         json={'identifiers': [world.bob_email]})
    assert response.get_json()['shared_count'] == 1
    assert _shared_with(world) == {world.bob}


def test_group_member_by_email_is_the_owner_of_the_address(world):
    response = _client(world.owner).post(f'/api/admin/groups/{world.group}/members',
                                         json={'identifier': world.bob_email, 'role': 'member'})
    assert response.status_code == 201
    with app.app_context():
        members = {m.user_id for m in GroupMembership.query.filter_by(group_id=world.group)}
    assert members == {world.owner, world.bob}


@pytest.mark.parametrize('level', ('everyone', 'groups', 'exact'))
def test_search_for_the_address_lists_only_its_owner(world, level):
    _level(level)
    assert _search(world, world.bob_email) == [world.bob]


def test_part_of_the_address_does_not_list_the_imitation(world):
    _level('everyone')
    assert world.other not in _search(world, world.bob_email[:9])


def test_an_address_without_account_finds_nobody(world):
    """The username was taken before the owner of the address has an account."""
    _level('exact')
    with app.app_context():
        db.session.get(User, world.bob).email = f'new{world.tok}@corp.com'
        db.session.commit()
        assert user_lookup.find_user_exactly(world.bob_email) is None
    response = _client(world.owner).post(f'/api/recordings/{world.rec}/share-internal',
                                         json={'identifier': world.bob_email})
    assert response.status_code == 404
    assert _shared_with(world) == set()


@pytest.mark.parametrize('batch', (False, True))
def test_older_account_found_by_its_own_email_can_still_be_selected(world, batch):
    """The share window sends the id and the username of the selected person."""
    _level('exact')
    assert _search(world, f'x{world.tok}@evil.com') == [world.other]
    body = ({'user_ids': [world.other], 'identifiers': [world.bob_email]} if batch
            else {'user_id': world.other, 'identifier': world.bob_email})
    response = _client(world.owner).post(f'/api/recordings/{world.rec}/share-internal', json=body)
    assert response.status_code in (200, 201)
    assert _shared_with(world) == {world.other}


def test_own_email_as_username_and_a_plain_at_sign_keep_working(world):
    own = f'c{world.tok}@corp.com'
    with app.app_context():
        same, plain = world.add(own, own), world.add(f'@{world.tok}', f'd{world.tok}@corp.com')
        assert user_lookup.find_user_exactly(own).id == same
        assert user_lookup.find_user_exactly(f'@{world.tok}').id == plain
    _level('everyone')
    assert same in _search(world, own[:8])


def _register(w, username, email):
    response = app.test_client().post('/register', data={
        'username': username, 'email': email, 'password': PASSWORD, 'confirm_password': PASSWORD})
    with app.app_context():
        return response, User.find_by_email(email)


@pytest.mark.parametrize('form', ('e{t}@corp.com', '@{t}', 'e{t}＠corp.com', ' e{t}@corp.com'))
def test_registration_refuses_a_username_with_an_at_sign(world, form):
    response, user = _register(world, form.format(t=world.tok), f'reg{world.tok}@corp.com')
    assert user is None
    assert 'must be the email address of the account' in response.get_data(as_text=True)


def test_registration_accepts_the_own_email_and_a_plain_name(world):
    own = f'r{world.tok}@corp.com'
    assert _register(world, own.upper(), own)[1] is not None
    assert _register(world, f'plain{world.tok}', f'p{world.tok}@corp.com')[1] is not None


def test_admin_create_and_rename_follow_the_same_rule(world):
    client = _client(world.admin)
    body = {'username': f'n{world.tok}@corp.com', 'email': f'm{world.tok}@corp.com', 'password': PASSWORD}
    refused = client.post('/admin/users', json=body)
    assert refused.status_code == 400 and refused.get_json()["code"] == "username_not_email"
    assert client.post('/admin/users', json=dict(body, email=body['username'])).status_code in (200, 201)

    url = f'/admin/users/{world.bob}'
    assert client.put(url, json={'username': f'q{world.tok}@corp.com'}).status_code == 400
    assert client.put(url, json={'username': f'q{world.tok}@corp.com', 'email': f'q{world.tok}@corp.com'}).status_code == 200
    # An account from before the rule can still be edited with its name unchanged
    assert client.put(f'/admin/users/{world.other}', json={'username': world.bob_email, 'name': 'X'}).status_code == 200
