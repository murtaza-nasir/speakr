"""An edit in the browser does not replace a newer text unnoticed
(src/services/edit_conflicts.py)."""

import json
import secrets
from datetime import datetime

import pytest

from src.app import app
from src.database import db
from src.models import InternalShare, Recording, SharedRecordingState, User
from src.services.edit_conflicts import version_of

SEGMENTS = [{'speaker': 'Dana', 'sentence': 'Hello there everyone.', 'start_time': 0.0, 'end_time': 2.0}]


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr('src.app.ENABLE_INTERNAL_SHARING', True, raising=False)
    app.config['WTF_CSRF_ENABLED'] = False
    with app.app_context():
        s = secrets.token_hex(4)
        users = [User(username=f'tc_{n}_{s}', email=f'tc_{n}_{s}@local.test', password='x') for n in 'om']
        db.session.add_all(users)
        db.session.flush()
        rec = Recording(user_id=users[0].id, title='Meeting', status='COMPLETED', participants='Dana',
                        transcription=json.dumps(SEGMENTS), transcription_translation='Hallo zusammen.',
                        summary='First summary', notes='First notes', meeting_date=datetime(2026, 9, 1))
        db.session.add(rec)
        db.session.flush()
        db.session.add(InternalShare(recording_id=rec.id, owner_id=users[0].id, shared_with_user_id=users[1].id,
                                     can_edit=False))
        db.session.commit()
        ids = (rec.id, users[0].id, users[1].id)
    clients = []
    for uid in ids[1:]:
        client = app.test_client()
        with client.session_transaction() as session:
            session['_user_id'], session['_fresh'] = str(uid), True
        clients.append(client)
    yield ids[0], clients[0], clients[1]
    with app.app_context():
        InternalShare.query.filter_by(recording_id=ids[0]).delete()
        db.session.commit()
        db.session.delete(db.session.get(Recording, ids[0]))
        db.session.commit()
        for uid in ids[1:]:
            db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _stored(rid, **changes):
    with app.app_context():
        rec = db.session.get(Recording, rid)
        for field, value in changes.items():
            setattr(rec, field, value)
        db.session.commit()
        return {f: getattr(rec, f) for f in ('title', 'summary', 'notes', 'transcription', 'transcription_translation')}


def _versions(client, rid):
    return client.get(f'/api/recordings/{rid}').get_json()['text_versions']


@pytest.mark.parametrize('field', ['summary', 'notes'])
def test_a_newer_summary_or_note_is_not_replaced(case, field):
    rid, owner, _member = case
    base = _versions(owner, rid)[field]
    _stored(rid, **{field: 'Newer'})
    body = {'id': rid, 'title': 'Other title', field: 'Mine', 'base_versions': {field: base}}
    refused = owner.post('/save', json=body)
    assert refused.status_code == 409 and refused.get_json()['code'] == 'text_changed'
    # Nothing of the request is stored
    now = _stored(rid)
    assert now[field] == 'Newer' and now['title'] == 'Meeting'
    # The version of the answer saves over it, once the user agreed
    body['base_versions'] = refused.get_json()['versions']
    saved = owner.post('/save', json=body)
    assert saved.status_code == 200 and _stored(rid)[field] == 'Mine'
    assert saved.get_json()['recording']['text_versions'] == _versions(owner, rid)


def test_a_chain_of_saves_and_a_repeated_save(case):
    rid, owner, _member = case
    base = _versions(owner, rid)['summary']
    for text in ('One', 'Two'):
        reply = owner.post('/save', json={'id': rid, 'summary': text, 'base_versions': {'summary': base}})
        assert reply.status_code == 200
        first, base = base, reply.get_json()['recording']['text_versions']['summary']
    # The reply was lost and the page sends the same text again
    again = owner.post('/save', json={'id': rid, 'summary': 'Two', 'base_versions': {'summary': first}})
    assert again.status_code == 200


@pytest.mark.parametrize('field', ['transcription', 'transcription_translation'])
def test_a_newer_transcript_or_translation_is_not_replaced(case, field):
    rid, owner, _member = case
    base = _versions(owner, rid)[field]
    _stored(rid, **{field: 'Newer text'})
    url = f'/recording/{rid}/update_transcription'
    refused = owner.post(url, json={field: 'Mine', 'base_versions': {field: base}})
    assert refused.status_code == 409 and _stored(rid)[field] == 'Newer text'
    saved = owner.post(url, json={field: 'Mine', 'base_versions': refused.get_json()['versions']})
    assert saved.status_code == 200 and _stored(rid)[field] == 'Mine'


def test_a_newer_transcript_is_not_replaced_with_speaker_names(case):
    rid, owner, _member = case
    base = _versions(owner, rid)['transcription']
    url = f'/recording/{rid}/update_transcript'
    body = {'transcript_data': [{**SEGMENTS[0], 'sentence': 'Mine.'}], 'base_versions': {'transcription': base}}
    newer = json.dumps([{**SEGMENTS[0], 'sentence': 'Newer.'}])
    _stored(rid, transcription=newer)
    refused = owner.post(url, json=body)
    assert refused.status_code == 409 and _stored(rid)['transcription'] == newer
    body['base_versions'] = refused.get_json()['versions']
    assert owner.post(url, json=body).status_code == 200
    assert 'Mine.' in _stored(rid)['transcription']


def test_a_request_without_versions_is_saved_as_before(case):
    rid, owner, _member = case
    _stored(rid, summary='Newer', transcription='Newer text')
    for versions in ({}, {'base_versions': None}, {'base_versions': 'x'}, {'base_versions': {'summary': 5}}):
        assert owner.post('/save', json={'id': rid, 'summary': f'Mine {versions}', **versions}).status_code == 200
        assert owner.post(f'/recording/{rid}/update_transcription',
                          json={'transcription': f'Mine {versions}', **versions}).status_code == 200


def test_the_versions_of_a_recipient(case):
    """Personal notes have their own version, and a refused edit of the
    summary says nothing about the stored one."""
    rid, _owner, member = case
    versions = _versions(member, rid)
    _stored(rid, notes='The owner writes', summary='Newer')
    mine = member.post('/save', json={'id': rid, 'notes': 'My own', 'base_versions': {'notes': versions['notes']}})
    assert mine.status_code == 200 and _stored(rid)['notes'] == 'The owner writes'
    refused = member.post('/save', json={'id': rid, 'summary': 'x', 'base_versions': {'summary': versions['summary']}})
    assert refused.status_code == 403 and 'versions' not in refused.get_json()


def test_notes_only_save_uses_conflict_check_and_returns_rendered_note(case):
    rid, owner, _member = case
    base = _versions(owner, rid)['notes']
    _stored(rid, notes='Newer owner notes')
    refused = owner.post('/save', json={'id': rid, 'notes': 'Exported **chat**',
                                        'base_versions': {'notes': base}})
    assert refused.status_code == 409
    assert refused.get_json()['code'] == 'text_changed'
    assert refused.get_json()['versions'] == {'notes': version_of('Newer owner notes')}
    assert _stored(rid)['notes'] == 'Newer owner notes'
    # The same text as currently stored is not a conflict, even with a stale version
    same = owner.post('/save', json={'id': rid, 'notes': 'Newer owner notes',
                                     'base_versions': {'notes': base}})
    assert same.status_code == 200 and _stored(rid)['notes'] == 'Newer owner notes'
    # Using the current version succeeds and returns the updated owner note
    saved = owner.post('/save', json={'id': rid, 'notes': 'Exported **chat**',
                                      'base_versions': refused.get_json()['versions']})
    assert saved.status_code == 200
    recording = saved.get_json()['recording']
    assert recording['notes'] == 'Exported **chat**'
    assert '<strong>chat</strong>' in recording['notes_html']
    assert recording['text_versions']['notes'] == version_of('Exported **chat**')
    assert recording['text_versions'] == _versions(owner, rid)


def test_recipient_personal_notes_conflict_is_isolated(case):
    rid, owner, member = case
    assert member.get(f'/api/recordings/{rid}').get_json()['can_edit'] is False
    base = _versions(member, rid)['notes']
    saved = member.post('/save', json={'id': rid, 'notes': 'My export',
                                       'base_versions': {'notes': base}})
    assert saved.status_code == 200
    recording = saved.get_json()['recording']
    assert recording['notes'] == 'My export' and recording['is_owner'] is False
    assert _stored(rid)['notes'] == 'First notes'
    assert _versions(owner, rid)['notes'] == version_of('First notes')
    # The owner changes notes; the recipient's own version is unaffected
    _stored(rid, notes='Owner changed')
    member_base = recording['text_versions']['notes']
    second = member.post('/save', json={'id': rid, 'notes': 'My second export',
                                        'base_versions': {'notes': member_base}})
    assert second.status_code == 200
    assert _stored(rid)['notes'] == 'Owner changed'
    # A stale recipient base version is refused with the recipient's current version
    with app.app_context():
        state = SharedRecordingState.query.filter_by(recording_id=rid).one()
        state.personal_notes = 'Newer personal'
        db.session.commit()
    refused = member.post('/save', json={'id': rid, 'notes': 'Stale export',
                                         'base_versions': {'notes': member_base}})
    assert refused.status_code == 409 and refused.get_json()['code'] == 'text_changed'
    assert refused.get_json()['versions'] == {'notes': version_of('Newer personal')}
    with app.app_context():
        assert SharedRecordingState.query.filter_by(recording_id=rid).one().personal_notes == 'Newer personal'
    assert _stored(rid)['notes'] == 'Owner changed'
    assert _versions(owner, rid)['notes'] == version_of('Owner changed')
    fixed = member.post('/save', json={'id': rid, 'notes': 'Fresh export',
                                       'base_versions': refused.get_json()['versions']})
    assert fixed.status_code == 200
    with app.app_context():
        assert SharedRecordingState.query.filter_by(recording_id=rid).one().personal_notes == 'Fresh export'
    assert _stored(rid)['notes'] == 'Owner changed'
    assert _versions(owner, rid)['notes'] == version_of('Owner changed')
