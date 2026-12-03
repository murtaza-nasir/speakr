"""Inbox and star are per user on the API v1 PATCH routes (#599).

A shared editor's PATCH of is_inbox or is_highlighted wrote the recording's
columns, which are the owner's inbox and star. The web app keeps a
recipient's flags on their SharedRecordingState row; the v1 single and
batch PATCH now do the same, and the v1 detail shows the caller's flags.

Inbox, star, archive and notes are the per-user fields (PER_USER_FIELDS):
as in the web app and the v1 notes PUT, a recipient with view access sets
their own, and any other field needs edit access. Both PATCH routes read
the one rule, needs_edit_access. The batch PATCH sets the flags and refuses
notes (notes_not_batchable): notes belong to one recording.

SHARED-DB: the users, recording, shares and states are removed afterwards.
"""

import os
import re
import secrets
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.app as app_module
import src.api.api_v1 as api_v1_module
import src.api.recordings as recordings_module
from src.app import app, db
from src.models import InternalShare, Recording, SharedRecordingState, User

from tests.test_folder_group_shares import _client

app.config["WTF_CSRF_ENABLED"] = False

FLAGS = {"is_inbox": False, "is_highlighted": True}


@pytest.fixture
def world(monkeypatch):
    for module in (app_module, api_v1_module, recordings_module):
        monkeypatch.setattr(module, "ENABLE_INTERNAL_SHARING", True, raising=False)
    with app.app_context():
        s = secrets.token_hex(4)
        owner, editor, viewer = (User(username=f"sf{k}_{s}", email=f"sf{k}_{s}@local.test", password="x")
                                 for k in ("o", "e", "v"))
        db.session.add_all([owner, editor, viewer])
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Sync", status="COMPLETED", original_filename="s.wav",
                        is_inbox=True, is_highlighted=False)
        db.session.add(rec)
        db.session.commit()
        db.session.add_all([
            InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=editor.id,
                          can_edit=True, can_reshare=False),
            InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=viewer.id,
                          can_edit=False, can_reshare=False),
        ])
        db.session.commit()
        yield dict(owner=owner, editor=editor, viewer=viewer, rec=rec.id)
        db.session.rollback()
        InternalShare.query.filter_by(recording_id=rec.id).delete()
        SharedRecordingState.query.filter_by(recording_id=rec.id).delete()
        Recording.query.filter_by(id=rec.id).delete()
        User.query.filter(User.id.in_([owner.id, editor.id, viewer.id])).delete(synchronize_session=False)
        db.session.commit()


def _columns(rec_id):
    db.session.expire_all()
    r = db.session.get(Recording, rec_id)
    return (r.is_inbox, r.is_highlighted)


def _state(rec_id, user):
    db.session.expire_all()
    s = SharedRecordingState.query.filter_by(recording_id=rec_id, user_id=user.id).first()
    return None if s is None else (s.is_inbox, s.is_highlighted)


def _owner_view(w):
    body = _client(w["owner"]).get(f"/api/recordings/{w['rec']}").get_json()
    return (body["is_inbox"], body["is_highlighted"])


def test_editor_patch_writes_shared_state(world):
    w = world
    resp = _client(w["editor"]).patch(f"/api/v1/recordings/{w['rec']}", json=FLAGS)
    assert resp.status_code == 200, resp.get_json()
    out = resp.get_json()["recording"]
    assert (out["is_inbox"], out["is_highlighted"]) == (False, True)
    assert _columns(w["rec"]) == (True, False)
    assert _state(w["rec"], w["editor"]) == (False, True)
    assert _owner_view(w) == (True, False)
    detail = _client(w["editor"]).get(f"/api/v1/recordings/{w['rec']}").get_json()
    assert (detail["is_inbox"], detail["is_highlighted"]) == (False, True)
    owner_detail = _client(w["owner"]).get(f"/api/v1/recordings/{w['rec']}").get_json()
    assert (owner_detail["is_inbox"], owner_detail["is_highlighted"]) == (True, False)


def test_editor_batch_patch_writes_shared_state(world):
    w = world
    resp = _client(w["editor"]).patch("/api/v1/recordings/batch",
                                      json={"recording_ids": [w["rec"]], "updates": FLAGS})
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["updated"] == 1
    assert body["results"][0]["success"] is True
    assert _columns(w["rec"]) == (True, False)
    assert _state(w["rec"], w["editor"]) == (False, True)


def test_editor_patch_of_other_fields_leaves_flags(world):
    w = world
    resp = _client(w["editor"]).patch(f"/api/v1/recordings/{w['rec']}", json={"is_highlighted": True})
    assert resp.status_code == 200
    assert _state(w["rec"], w["editor"]) == (True, True)
    assert _columns(w["rec"]) == (True, False)


def _patch(w, path, user, fields):
    c = _client(w[user])
    if path == "single":
        return c.patch(f"/api/v1/recordings/{w['rec']}", json=fields)
    return c.patch("/api/v1/recordings/batch", json={"recording_ids": [w["rec"]], "updates": fields})


def _outcome(path, resp):
    """(succeeded, error code) of a single or a batch PATCH of one recording."""
    body = resp.get_json()
    if path == "single":
        return resp.status_code == 200, body.get("code")
    assert resp.status_code == 200, body
    return body["results"][0]["success"], body["results"][0].get("code")


@pytest.mark.parametrize("path", ["single", "batch"])
def test_view_only_recipient_sets_own_per_user_fields(world, path):
    from src.services.recording_state import get_user_archived
    w = world
    resp = _patch(w, path, "viewer", {**FLAGS, "is_archived": True})
    assert _outcome(path, resp) == (True, None), resp.get_json()
    assert _state(w["rec"], w["viewer"]) == (False, True)
    assert _columns(w["rec"]) == (True, False)
    assert _owner_view(w) == (True, False)
    rec = db.session.get(Recording, w["rec"])
    assert get_user_archived(rec, w["viewer"]) is True
    assert get_user_archived(rec, w["owner"]) is False


def test_view_only_recipient_writes_personal_notes(world):
    w = world
    path = "single"
    resp = _patch(w, path, "viewer", {"notes": "mine"})
    assert _outcome(path, resp) == (True, None), resp.get_json()
    db.session.expire_all()
    rec = db.session.get(Recording, w["rec"])
    assert rec.get_user_notes(w["viewer"]) == "mine"
    assert rec.notes != "mine"


def test_owner_patch_writes_the_recordings_notes(world):
    w = world
    path = "single"
    resp = _patch(w, path, "owner", {"notes": "owner notes"})
    assert _outcome(path, resp) == (True, None), resp.get_json()
    db.session.expire_all()
    assert db.session.get(Recording, w["rec"]).notes == "owner notes"


@pytest.mark.parametrize("user", ["owner", "viewer"])
def test_batch_refuses_notes_before_any_change(world, user):
    w = world
    for notes in ("same text everywhere", None, 5):
        resp = _patch(w, "batch", user, {"notes": notes, "is_highlighted": True})
        assert resp.status_code == 400 and resp.get_json()["code"] == "notes_not_batchable"
        assert resp.get_json()["error"]
    db.session.expire_all()
    rec = db.session.get(Recording, w["rec"])
    assert rec.notes != "same text everywhere" and _columns(w["rec"]) == (True, False)
    assert _state(w["rec"], w["viewer"]) is None


@pytest.mark.parametrize("path", ["single", "batch"])
def test_view_only_recipient_cannot_patch_other_fields(world, path):
    w = world
    resp = _patch(w, path, "viewer", {**FLAGS, "title": "renamed"})
    assert _outcome(path, resp) == (False, "permission_denied"), resp.get_json()
    if path == "single":
        assert resp.status_code == 403
    assert _state(w["rec"], w["viewer"]) in (None, (True, False))
    db.session.expire_all()
    assert db.session.get(Recording, w["rec"]).title == "Sync"


def test_single_and_batch_patch_read_one_rule():
    import inspect
    assert not api_v1_module.needs_edit_access(["is_inbox", "is_highlighted", "is_archived", "notes"])
    assert api_v1_module.needs_edit_access(["is_inbox", "title"])
    assert not api_v1_module.needs_edit_access(["add_tag_ids"], view_keys=("add_tag_ids",))
    for route in (api_v1_module.update_recording, api_v1_module.batch_update_recordings):
        source = inspect.getsource(route)
        assert "needs_edit_access(" in source, route.__name__
        # No second list of the per-user fields to drift from PER_USER_FIELDS
        assert not re.search(r"['\"]is_inbox['\"],\s*['\"]is_highlighted['\"]", source), route.__name__


def test_owner_patch_still_sets_recording_flags(world):
    w = world
    resp = _client(w["owner"]).patch(f"/api/v1/recordings/{w['rec']}", json=FLAGS)
    assert resp.status_code == 200
    out = resp.get_json()["recording"]
    assert (out["is_inbox"], out["is_highlighted"]) == (False, True)
    assert _columns(w["rec"]) == (False, True)
    resp = _client(w["owner"]).patch("/api/v1/recordings/batch",
                                     json={"recording_ids": [w["rec"]], "updates": {"is_inbox": True}})
    assert resp.status_code == 200
    assert _columns(w["rec"]) == (True, True)
