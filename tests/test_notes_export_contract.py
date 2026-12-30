"""Backend contract for saving an exported recording chat as a note.

The chat export reuses /save with notes only (and optionally base_versions).
These tests lock the auto-export trigger and the notes limit at the endpoint.
"""

import secrets
from unittest.mock import patch

import pytest

from src.app import app
from src.database import db
from src.models import InternalShare, Recording, Share, SharedRecordingState, User


@pytest.fixture
def world(disable_csrf):
    with patch('src.app.ENABLE_INTERNAL_SHARING', True):
        with app.app_context():
            s = secrets.token_hex(4)
            owner = User(username=f'nx_{s}', email=f'nx_{s}@local.test', password='x')
            guest = User(username=f'nxg_{s}', email=f'nxg_{s}@local.test', password='x')
            db.session.add_all([owner, guest])
            db.session.commit()
            rec = Recording(user_id=owner.id, title='Meeting', status='COMPLETED', original_filename='m.wav',
                            notes='Owner notes', transcription='hello')
            db.session.add(rec)
            db.session.commit()
            db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=guest.id,
                                         can_edit=False))
            db.session.commit()
            ids = dict(owner=owner.id, guest=guest.id, rec=rec.id)
        yield ids
        with app.app_context():
            db.session.rollback()
            SharedRecordingState.query.filter_by(recording_id=ids['rec']).delete()
            InternalShare.query.filter_by(recording_id=ids['rec']).delete()
            Share.query.filter_by(recording_id=ids['rec']).delete()
            Recording.query.filter_by(id=ids['rec']).delete()
            User.query.filter(User.id.in_([ids['owner'], ids['guest']])).delete(synchronize_session=False)
            db.session.commit()


def _client(world, who):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'], session['_fresh'] = str(world[who]), True
    return client


def test_notes_only_save_does_not_trigger_file_export(world):
    owner = _client(world, 'owner')
    base = owner.get(f"/api/recordings/{world['rec']}").get_json()['text_versions']['notes']
    with patch('src.api.recordings.export_recording') as export:
        reply = owner.post('/save', json={'id': world['rec'], 'notes': 'Exported chat',
                                          'base_versions': {'notes': base}})
        assert reply.status_code == 200, reply.get_json()
        export.assert_not_called()
        # Another per-user field alongside notes still needs no edit permission
        second = owner.post('/save', json={'id': world['rec'], 'notes': 'Another export', 'is_inbox': False})
        assert second.status_code == 200
        export.assert_not_called()
        # A save containing an editable field still runs file auto-export
        assert owner.post('/save', json={'id': world['rec'], 'title': 'Renamed'}).status_code == 200
        export.assert_called_once_with(world['rec'])
        export.reset_mock()
        assert owner.post('/save', json={'id': world['rec'], 'summary': 'New summary'}).status_code == 200
        export.assert_called_once_with(world['rec'])


def test_notes_limit_counts_python_code_points(world):
    owner = _client(world, 'owner')
    astral = '\U0001F600'  # one Python code point, two UTF-16 units
    assert len(astral) == 1
    at_limit = astral * 200_000
    reply = owner.post('/save', json={'id': world['rec'], 'notes': at_limit})
    assert reply.status_code == 200, reply.get_json()
    assert reply.get_json()['recording']['notes'] == at_limit
    with app.app_context():
        stored = db.session.get(Recording, world['rec']).notes
    assert stored == at_limit and len(stored) == 200_000
    refused = owner.post('/save', json={'id': world['rec'], 'notes': astral * 200_001})
    assert refused.status_code == 400
    body = refused.get_json()
    assert body['code'] == 'invalid_parameter' and 'notes' in body['error']
    with app.app_context():
        assert db.session.get(Recording, world['rec']).notes == at_limit


@pytest.mark.parametrize('value', [123, True, ['text'], {'text': 'x'}])
def test_notes_must_be_a_string(world, value):
    owner = _client(world, 'owner')
    reply = owner.post('/save', json={'id': world['rec'], 'notes': value})
    assert reply.status_code == 400
    body = reply.get_json()
    assert body['code'] == 'invalid_parameter' and 'notes' in body['error']
    with app.app_context():
        assert db.session.get(Recording, world['rec']).notes == 'Owner notes'


def test_detail_says_whether_a_public_link_shows_the_notes(world):
    from datetime import datetime, timedelta

    def shown(who='owner'):
        return _client(world, who).get(f"/api/recordings/{world['rec']}").get_json()['notes_on_public_link']

    def link(**changes):
        with app.app_context():
            for name, value in changes.items():
                setattr(db.session.get(Share, share_id), name, value)
            db.session.commit()

    assert shown() is False
    with app.app_context():
        share = Share(recording_id=world['rec'], user_id=world['owner'], share_summary=True, share_notes=True)
        db.session.add(share)
        db.session.commit()
        share_id = share.id
    with patch('src.services.public_shares.public_sharing_enabled', return_value=True):
        assert shown() is True
        # A recipient saves to personal notes, which no link shows
        assert shown('guest') is False
        link(expires_at=datetime.utcnow() - timedelta(days=1))
        assert shown() is False
        link(expires_at=None, share_notes=False)
        assert shown() is False
        link(share_notes=True)
    with patch('src.services.public_shares.public_sharing_enabled', return_value=False):
        assert shown() is False
