"""Who may delete a recording, through every route that deletes one.

The rule lives in src/services/recording_access.py (DELETE):
the owner may delete their own recording while users_can_delete is on, and
admins are not bound by the setting; through API v1 an admin may delete any
recording; the web interface stays owner-only. Each case below runs through
all four routes, so a route that drifts from the rule fails here.

SHARED-DB: users, tokens, shares and recordings are removed afterwards.
"""

import os
import pathlib
import re
import secrets
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, InternalShare, Recording, User
from src.utils.token_auth import hash_token

CHANNELS = ('v1_single', 'v1_batch', 'web_single', 'web_bulk')


@pytest.fixture
def people():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"dr_o_{s}", email=f"dr_o_{s}@local.test", password="x")
        peer = User(username=f"dr_p_{s}", email=f"dr_p_{s}@local.test", password="x")
        admin = User(username=f"dr_a_{s}", email=f"dr_a_{s}@local.test", password="x", is_admin=True)
        db.session.add_all([owner, peer, admin])
        db.session.commit()
        tokens = {}
        for who in (owner, peer, admin):
            plain = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=who.id, token_hash=hash_token(plain), name="delete-rule"))
            tokens[who.id] = plain
        db.session.commit()
        ids = {'owner': owner.id, 'peer': peer.id, 'admin': admin.id, 'tokens': tokens}
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        users = [ids['owner'], ids['peer'], ids['admin']]
        recs = [r.id for r in Recording.query.filter(Recording.user_id.in_(users)).all()]
        InternalShare.query.filter(InternalShare.recording_id.in_(recs)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recs)).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _recording(owner_id, shared_with=None):
    with app.app_context():
        rec = Recording(user_id=owner_id, title="Delete rule", status="COMPLETED",
                        original_filename="a.wav", transcription="Hello.")
        db.session.add(rec)
        db.session.commit()
        if shared_with:
            db.session.add(InternalShare(recording_id=rec.id, owner_id=owner_id,
                                         shared_with_user_id=shared_with))
            db.session.commit()
        return rec.id


def _exists(rec_id):
    with app.app_context():
        return db.session.get(Recording, rec_id) is not None


def _delete(people, who, channel, rec_id):
    """(deleted?, status, code) of one delete through one route."""
    headers = {"Authorization": f"Bearer {people['tokens'][people[who]]}"}
    with patch("src.services.recording_deletion.cleanup_orphaned_speakers_quietly"), \
            app.test_client() as c:
        if channel == 'v1_single':
            r = c.delete(f"/api/v1/recordings/{rec_id}", headers=headers)
        elif channel == 'v1_batch':
            r = c.delete("/api/v1/recordings/batch", headers=headers, json={"recording_ids": [rec_id]})
        elif channel == 'web_single':
            r = c.delete(f"/recording/{rec_id}", headers=headers)
        else:
            r = c.delete("/api/recordings/bulk", headers=headers, json={"recording_ids": [rec_id]})
    body = r.get_json() or {}
    code = body.get('code')
    if channel == 'v1_batch' and r.status_code == 200:
        code = body['results'][0].get('code')
    return (not _exists(rec_id), r.status_code, code)


# (case, who, owner of the recording, shared with the caller, setting on, expected per channel)
# expected: True (deleted) or (status, code) of the refusal; a bulk refusal of
# one recording answers 200 and leaves it out of deleted_ids.
CASES = [
    ('owner deletes their own', 'owner', 'owner', False, True,
     {c: True for c in CHANNELS}),
    ('a user it is shared with', 'peer', 'owner', True, True,
     {'v1_single': (403, 'delete_owner_only'), 'v1_batch': (200, 'permission_denied'),
      'web_single': (403, 'recording_delete_denied'), 'web_bulk': (200, None)}),
    ('an admin, through the API or the web', 'admin', 'owner', False, True,
     {'v1_single': True, 'v1_batch': True,
      'web_single': (404, 'recording_not_found'), 'web_bulk': (200, None)}),
    ('an admin with the setting off, own recording', 'admin', 'admin', False, False,
     {c: True for c in CHANNELS}),
    ('a user with the setting off, own recording', 'owner', 'owner', False, False,
     {'v1_single': (403, 'deletion_not_allowed'), 'v1_batch': (403, 'deletion_not_allowed'),
      'web_single': (403, 'recording_delete_admin_only'), 'web_bulk': (403, 'recording_delete_admin_only')}),
]


@pytest.mark.parametrize('channel', CHANNELS)
@pytest.mark.parametrize('case,who,owner,shared,setting,expected', CASES, ids=[c[0] for c in CASES])
def test_every_delete_route_follows_the_one_rule(people, channel, case, who, owner, shared, setting, expected):
    rec_id = _recording(people[owner], shared_with=people[who] if shared else None)
    with patch("src.services.recording_deletion.users_can_delete", return_value=setting):
        deleted, status, code = _delete(people, who, channel, rec_id)
    want = expected[channel]
    if want is True:
        assert deleted, f'{channel}: {case} was refused ({status} {code})'
    else:
        assert not deleted, f'{channel}: {case} was deleted'
        assert (status, code) == want, f'{channel}: {case}'


def test_one_batch_cap_for_both_batch_routes(people):
    from src.services.recording_deletion import MAX_BATCH_DELETE
    ids = list(range(1, MAX_BATCH_DELETE + 2))
    headers = {"Authorization": f"Bearer {people['tokens'][people['owner']]}"}
    with app.test_client() as c:
        for path in ("/api/v1/recordings/batch", "/api/recordings/bulk"):
            r = c.delete(path, headers=headers, json={"recording_ids": ids})
            assert r.status_code == 400 and r.get_json()["code"] == "bulk_delete_limit", path


@pytest.mark.parametrize("who", ["owner", "admin"])
def test_a_missing_recording_is_not_found(people, who):
    headers = {"Authorization": f"Bearer {people['tokens'][people[who]]}"}
    with app.test_client() as c:
        for path in ("/api/v1/recordings/999999999", "/recording/999999999"):
            assert c.delete(path, headers=headers).status_code == 404, path
        r = c.delete("/api/v1/recordings/batch", headers=headers, json={"recording_ids": [999999999]})
        assert [(x["id"], x["success"], x["code"]) for x in r.get_json()["results"]] == [(999999999, False, "not_found")]


def test_the_list_flag_says_what_the_delete_route_would_do(people):
    """can_delete in the recording list follows the same rule (web: owner only)."""
    from src.services.recording_access import API, DELETE, can
    rec_id = _recording(people['owner'], shared_with=people['peer'])
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        owner, peer, admin = (db.session.get(User, people[k]) for k in ('owner', 'peer', 'admin'))
        assert can(owner, rec, DELETE)
        assert not can(peer, rec, DELETE)
        assert not can(admin, rec, DELETE)
        assert can(admin, rec, DELETE, API)
        rec.user_id = None  # a recording without an owner is nobody's (#581)
        assert not can(owner, rec, DELETE)
        db.session.rollback()


def test_users_can_delete_is_read_in_one_place():
    """Each route used to read the setting itself; they had drifted.."""
    pattern = re.compile(r"\.USERS_CAN_DELETE\b|get_setting\(\s*['\"]users_can_delete|['\"]USERS_CAN_DELETE['\"]\s*:")
    offenders = []
    for path in pathlib.Path('src').rglob('*.py'):
        if path.name == 'recording_deletion.py':
            continue
        for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if pattern.search(line):
                offenders.append(f'{path}:{n}: {line.strip()}')
    assert not offenders, offenders


def test_ownership_checks_of_deletes_are_not_written_inline():
    """The delete routes ask for DELETE; none compares owners itself."""
    for path, funcs in (('src/api/api_v1.py', ('delete_recording', 'batch_delete_recordings')),
                        ('src/api/recordings.py', ('delete_recording', 'bulk_delete_recordings'))):
        source = pathlib.Path(path).read_text(encoding='utf-8')
        for func in funcs:
            body = source.split(f'def {func}(', 1)[1].split('\n@', 1)[0]
            assert 'current_user, DELETE' in body, f'{path} {func}'
            assert 'recording.user_id != current_user.id' not in body, f'{path} {func}'
