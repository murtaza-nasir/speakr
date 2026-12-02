"""Every path that puts a tag on a recording follows one rule (src/services/tag_apply.py).

The same scenarios run through the web single add, the web bulk add, API v1
POST and PUT on a recording's tags and the v1 batch PATCH; the service-level
paths (upload selection, session stitch, attach_tags itself) follow.

- A personal tag needs view access to the recording. API v1 asks edit
  access for every tag write (mailr spec section 8), so a view-only
  recipient adds a personal tag only in the web app.
- A group tag needs a member of the group who owns the recording or
  administers the group, with edit access (#578, #579).
- A group tag with sharing shares the recording with the group on every
  path; a recording still processing is shared when processing completes.
- A scoped API token without the share scope cannot add a tag that would
  share the recording, now or when processing completes.
- A tag goes after the last one, with added_at; a duplicate adds nothing.

An architecture test keeps RecordingTag rows created in one module.

SHARED-DB: users, groups, tags, shares, tokens and recordings are removed afterwards.
"""

import json
import os
import re
import secrets
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import g, has_app_context
from flask.testing import FlaskClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, Group, GroupMembership, InternalShare, Recording, RecordingTag,
                        SharedRecordingState, Tag, User)
from src.utils.token_auth import hash_token

app.config["WTF_CSRF_ENABLED"] = False

ROUTE_PATHS = ["web_single", "web_bulk", "v1_post", "v1_put", "v1_batch"]
WEB_PATHS = {"web_single", "web_bulk"}
V1_PATHS = ["v1_post", "v1_put", "v1_batch"]


class _Client(FlaskClient):
    def open(self, *args, **kwargs):
        if has_app_context():
            g.pop('_login_user', None)
        return super().open(*args, **kwargs)


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        users = {key: User(username=f"ta{key[:3]}_{s}", email=f"ta{key}_{s}@local.test", password="x")
                 for key in ("owner", "editor", "viewer", "member")}
        db.session.add_all(users.values())
        db.session.commit()
        team, other = Group(name=f"ta-team-{s}"), Group(name=f"ta-other-{s}")
        db.session.add_all([team, other])
        db.session.commit()
        db.session.add_all([
            GroupMembership(group_id=team.id, user_id=users["owner"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["editor"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["viewer"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["member"].id, role="member"),
            GroupMembership(group_id=other.id, user_id=users["owner"].id, role="admin"),
        ])
        rec = Recording(user_id=users["owner"].id, title="Done", status="COMPLETED", original_filename="d.wav")
        pending = Recording(user_id=users["owner"].id, title="Busy", status="PENDING", original_filename="p.wav")
        tags = {
            "a": Tag(name=f"a-{s}", user_id=users["owner"].id),
            "b": Tag(name=f"b-{s}", user_id=users["owner"].id),
            "mine_viewer": Tag(name=f"v-{s}", user_id=users["viewer"].id),
            "mine_editor": Tag(name=f"e-{s}", user_id=users["editor"].id),
            "team": Tag(name=f"team-{s}", user_id=users["owner"].id, group_id=team.id, auto_share_on_apply=True),
            "other": Tag(name=f"other-{s}", user_id=users["owner"].id, group_id=other.id),
        }
        db.session.add_all([rec, pending, *tags.values()])
        db.session.commit()
        for r in (rec, pending):
            db.session.add(InternalShare(recording_id=r.id, owner_id=users["owner"].id,
                                         shared_with_user_id=users["viewer"].id, can_edit=False))
            db.session.add(InternalShare(recording_id=r.id, owner_id=users["owner"].id,
                                         shared_with_user_id=users["editor"].id, can_edit=True))
        tokens = {}
        for key, user, scopes in (("owner", "owner", None), ("editor", "editor", None), ("viewer", "viewer", None),
                                  ("write", "owner", ["read", "write"]),
                                  ("share", "owner", ["read", "write", "share"]),
                                  ("upload", "owner", ["read", "write", "upload"]),
                                  ("upload_share", "owner", ["read", "write", "upload", "share"])):
            plain = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=users[user].id, token_hash=hash_token(plain), name=key,
                                    scopes=None if scopes is None else json.dumps(scopes)))
            tokens[key] = plain
        db.session.commit()
        ids = {key: u.id for key, u in users.items()}
        ids.update({key: t.id for key, t in tags.items()})
        ids.update(rec=rec.id, pending=pending.id, team_group=team.id, other_group=other.id, tokens=tokens)
    with patch("src.app.ENABLE_INTERNAL_SHARING", True), patch("src.api.recordings.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        user_ids = [ids[k] for k in ("owner", "editor", "viewer", "member")]
        recs = [ids["rec"], ids["pending"]]
        RecordingTag.query.filter(RecordingTag.recording_id.in_(recs)).delete(synchronize_session=False)
        SharedRecordingState.query.filter(SharedRecordingState.recording_id.in_(recs)).delete(synchronize_session=False)
        InternalShare.query.filter(InternalShare.recording_id.in_(recs)).delete(synchronize_session=False)
        Recording.query.filter(Recording.user_id.in_(user_ids)).delete(synchronize_session=False)
        Tag.query.filter(Tag.user_id.in_(user_ids)).delete(synchronize_session=False)
        GroupMembership.query.filter(GroupMembership.group_id.in_([ids["team_group"], ids["other_group"]])).delete(
            synchronize_session=False)
        Group.query.filter(Group.id.in_([ids["team_group"], ids["other_group"]])).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(user_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def _client(world, user=None, token=None):
    c = _Client(app, app.response_class, use_cookies=True)
    if token is None and user is not None:
        with c.session_transaction() as sess:
            sess["_user_id"] = str(world[user])
            sess["_fresh"] = True
    return c


def _rows(world, rec="rec"):
    with app.app_context():
        return [(rt.tag_id, rt.order, rt.added_at) for rt in
                RecordingTag.query.filter_by(recording_id=world[rec]).order_by(RecordingTag.order)]


def _on(world, tag, rec="rec"):
    return world[tag] in [row[0] for row in _rows(world, rec)]


def _group_shares(world, rec="rec"):
    with app.app_context():
        return {(s.shared_with_user_id, s.can_edit) for s in
                InternalShare.query.filter_by(recording_id=world[rec], source_type="group_tag")}


def _put(world, path, user, tag, rec="rec", token=None):
    """Add tag to rec through path as user (a session on the web, a token on v1)."""
    tag_id, rec_id = world[tag], world[rec]
    if path in WEB_PATHS:
        tok = world["tokens"][token] if token else None
        c = _client(world, user, tok)
        headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    else:
        c = _client(world)
        headers = {"Authorization": f"Bearer {world['tokens'][token or user]}"}
    if path == "web_single":
        return c.post(f"/api/recordings/{rec_id}/tags", json={"tag_id": tag_id}, headers=headers)
    if path == "web_bulk":
        return c.post("/api/recordings/bulk-tags", json={"recording_ids": [rec_id], "tag_id": tag_id,
                                                         "action": "add"}, headers=headers)
    if path == "v1_post":
        return c.post(f"/api/v1/recordings/{rec_id}/tags", json={"tag_ids": [tag_id]}, headers=headers)
    if path == "v1_put":
        present = [row[0] for row in _rows(world, rec)]
        return c.put(f"/api/v1/recordings/{rec_id}/tags", json={"tag_ids": present + [tag_id]}, headers=headers)
    if path == "v1_batch":
        return c.patch("/api/v1/recordings/batch", json={"recording_ids": [rec_id],
                                                         "updates": {"add_tag_ids": [tag_id]}}, headers=headers)
    raise AssertionError(path)


def _seed(world, tag, rec="rec", order=1):
    with app.app_context():
        db.session.add(RecordingTag(recording_id=world[rec], tag_id=world[tag], order=order))
        db.session.commit()


# --- The route paths ---------------------------------------------------------

@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_owner_adds_personal_tag_after_the_last_with_added_at(world, path):
    _seed(world, "a")
    resp = _put(world, path, "owner", "b")
    assert resp.status_code == 200, resp.get_json()
    rows = _rows(world)
    assert [r[0] for r in rows] == [world["a"], world["b"]]
    assert rows[1][1] == 2 and rows[1][2] is not None


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_view_only_recipient_adds_own_personal_tag_on_the_web_only(world, path):
    resp = _put(world, path, "viewer", "mine_viewer")
    if path in WEB_PATHS:
        assert resp.status_code == 200 and _on(world, "mine_viewer")
    else:
        # API v1 needs edit access for every tag write (mailr spec section 8)
        assert not _on(world, "mine_viewer")
        assert resp.status_code == (200 if path == "v1_batch" else 403)


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_view_only_recipient_cannot_add_group_tag(world, path):
    resp = _put(world, path, "viewer", "team")
    assert not _on(world, "team") and not _group_shares(world)
    if path == "web_single":
        assert resp.status_code == 403 and resp.get_json()["code"] == "group_tag_apply_denied"


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_editor_who_administers_the_group_adds_group_tag_and_it_shares(world, path):
    resp = _put(world, path, "editor", "team")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "team")
    # Owner excluded, viewer and editor already have shares: only the member
    assert _group_shares(world) == {(world["member"], False)}


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_editor_outside_the_group_cannot_add_its_tag(world, path):
    resp = _put(world, path, "editor", "other")
    assert not _on(world, "other")
    if path == "web_single":
        assert resp.status_code == 403 and resp.get_json()["code"] == "tag_access_denied"


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_owner_group_tag_shares_with_the_group(world, path):
    resp = _put(world, path, "owner", "team")
    assert resp.status_code == 200, resp.get_json()
    assert _group_shares(world) == {(world["member"], False)}


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_token_without_share_scope_cannot_add_sharing_group_tag(world, path):
    resp = _put(world, path, "owner", "team", token="write")
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "insufficient_scope"
    assert not _on(world, "team") and not _group_shares(world)


@pytest.mark.parametrize("path", V1_PATHS)
def test_token_with_share_scope_adds_sharing_group_tag(world, path):
    resp = _put(world, path, "owner", "team", token="share")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "team") and _group_shares(world) == {(world["member"], False)}


@pytest.mark.parametrize("path", V1_PATHS)
def test_token_without_share_scope_cannot_tag_a_recording_still_processing(world, path):
    # The shares would come when processing completes
    resp = _put(world, path, "owner", "team", rec="pending", token="write")
    assert resp.status_code == 403 and resp.get_json()["code"] == "insufficient_scope"
    assert not _on(world, "team", rec="pending")


@pytest.mark.parametrize("path", V1_PATHS)
def test_token_without_share_scope_adds_a_tag_that_does_not_share(world, path):
    resp = _put(world, path, "owner", "other", token="write")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "other")


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_duplicate_add_adds_nothing(world, path):
    assert _put(world, path, "owner", "b").status_code == 200
    resp = _put(world, path, "owner", "b")
    if path == "web_single":
        assert resp.status_code == 400 and resp.get_json()["code"] == "tag_already_on_recording"
    else:
        assert resp.status_code == 200
    assert [r[0] for r in _rows(world)] == [world["b"]]


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_group_tag_on_a_recording_still_processing_shares_when_processing_completes(world, path, monkeypatch):
    import src.tasks.processing as processing
    monkeypatch.setattr(processing, "ENABLE_INTERNAL_SHARING", True, raising=False)
    resp = _put(world, path, "owner", "team", rec="pending")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "team", rec="pending") and not _group_shares(world, "pending")
    with app.app_context():
        db.session.get(Recording, world["pending"]).status = "COMPLETED"
        db.session.commit()
        processing.apply_team_tag_auto_shares(world["pending"])
    assert _group_shares(world, "pending") == {(world["member"], False)}


# --- The service-level paths --------------------------------------------------

def test_tag_apply_error_is_the_rule(world):
    from src.services.tag_apply import tag_apply_error
    with app.app_context():
        u = {k: db.session.get(User, world[k]) for k in ("owner", "editor", "viewer")}
        rec = db.session.get(Recording, world["rec"])
        t = {k: db.session.get(Tag, world[k]) for k in ("a", "mine_viewer", "team", "other")}
        assert tag_apply_error(u["owner"], rec, t["a"]) is None
        assert tag_apply_error(u["viewer"], rec, t["mine_viewer"]) is None
        assert tag_apply_error(u["viewer"], rec, t["a"]) == "personal_tag_apply_own_only"
        assert tag_apply_error(u["viewer"], rec, t["team"]) == "group_tag_apply_denied"
        assert tag_apply_error(u["editor"], rec, t["team"]) is None
        assert tag_apply_error(u["editor"], rec, t["other"]) == "tag_access_denied"
        assert tag_apply_error(u["owner"], rec, None) == "tag_not_found"


def test_upload_selection_keeps_usable_tags_once_in_order(world):
    from src.services.recording_ingestion import select_tags_and_folder
    with app.app_context():
        owner = db.session.get(User, world["owner"])
        form = {"tag_ids[0]": str(world["team"]), "tag_ids[1]": str(world["mine_viewer"]),
                "tag_ids[2]": str(world["a"]), "tag_ids[3]": str(world["team"])}
        picked = select_tags_and_folder(form=form, owner=owner).selected_tags
        assert [t.id for t in picked] == [world["team"], world["a"]]


def test_attach_tags_on_upload_defers_shares_to_processing(world):
    from src.services.tag_apply import attach_tags
    with app.app_context():
        rec = db.session.get(Recording, world["pending"])
        added = attach_tags(rec, [db.session.get(Tag, world["team"]), db.session.get(Tag, world["a"]),
                                  db.session.get(Tag, world["team"])])
        db.session.commit()
        assert [t.id for t in added] == [world["team"], world["a"]]
    rows = _rows(world, "pending")
    assert [(r[0], r[1]) for r in rows] == [(world["team"], 1), (world["a"], 2)]
    assert all(r[2] is not None for r in rows)
    assert not _group_shares(world, "pending")


def test_session_stitch_appends_usable_tags(world):
    from src.services.recording_stitch import _apply_finalize_metadata
    _seed(world, "b", rec="pending")
    with app.app_context():
        rec = db.session.get(Recording, world["pending"])
        meta = _apply_finalize_metadata(rec, {"tags": [{"id": world["a"]}, world["mine_viewer"], world["b"],
                                                       world["team"]]})
        db.session.commit()
        assert meta["tag_id"] == world["a"]
    rows = _rows(world, "pending")
    assert [(r[0], r[1]) for r in rows] == [(world["b"], 1), (world["a"], 2), (world["team"], 3)]
    assert rows[1][2] is not None


def test_api_upload_with_sharing_tag_needs_share_scope(world):
    c = _client(world)
    form = {"tag_ids[0]": str(world["team"])}
    resp = c.post("/api/v1/recordings/upload", data=form,
                  headers={"Authorization": f"Bearer {world['tokens']['upload']}"})
    assert resp.status_code == 403 and resp.get_json()["code"] == "insufficient_scope"
    # With the share scope the request reaches the upload itself (no file here)
    resp = c.post("/api/v1/recordings/upload", data=form,
                  headers={"Authorization": f"Bearer {world['tokens']['upload_share']}"})
    assert resp.status_code != 403
    # A tag that does not share needs no share scope
    resp = c.post("/api/v1/recordings/upload", data={"tag_ids[0]": str(world["other"])},
                  headers={"Authorization": f"Bearer {world['tokens']['upload']}"})
    assert resp.status_code != 403


# --- One owner ----------------------------------------------------------------

SRC = Path(__file__).resolve().parent.parent / "src"


def _calls(pattern):
    found = set()
    for path in SRC.rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            code = line.split("#", 1)[0]
            if re.search(pattern, code) and not code.lstrip().startswith(("class ", "def ")):
                found.add(path.relative_to(SRC).as_posix())
    return found


def test_recording_tag_rows_are_created_in_one_module():
    # The model's own class statement is not a call and is left out above.
    assert _calls(r"\bRecordingTag\(") == {"services/tag_apply.py"}


def test_group_tag_shares_are_applied_in_one_module_and_at_completion():
    # tag_apply.attach_tags applies them when a tag is added; the end of
    # processing applies them to a recording tagged while it was processing.
    assert _calls(r"\bapply_tag_shares\(") == {"services/tag_apply.py", "tasks/processing.py"}
