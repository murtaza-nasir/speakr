"""Every path that puts a tag on a recording, or takes one off, follows one
rule (src/services/tag_apply.py).

The same scenarios run through the web single add, the web bulk add, API v1
POST and PUT on a recording's tags and the v1 batch PATCH; the service-level
paths (upload selection, session stitch, attach_tags itself) follow. The
removal scenarios run through the web single and bulk remove, API v1 DELETE
and PUT and the v1 batch PATCH.

- A personal tag needs view access to the recording, on the web and in
  API v1 alike; only its owner puts it on or takes it off.
- A group tag needs a member of the group who owns the recording or
  administers the group, with edit access (#578, #579).
- A group tag with sharing shares the recording with the group on every
  path; a recording still processing is shared when processing completes.
- A scoped API token without the share scope cannot add a tag that would
  share the recording, now or when processing completes.
- A tag goes after the last one, with added_at; a duplicate adds nothing.
- Taking a tag off follows the rule of putting it on, and the shares a
  group tag gave end with it. One exception: the recording's owner takes
  off any group tag, also of a group the owner is not in.

Architecture tests keep RecordingTag rows created and removed in one module.

SHARED-DB: users, groups, tags, shares, tokens and recordings are removed afterwards.
"""

import ast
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
REMOVE_PATHS = ["web_single", "web_bulk", "v1_delete", "v1_put", "v1_batch"]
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
        # A group the recording's owner is not in
        outside = Group(name=f"ta-outside-{s}")
        db.session.add_all([team, other, outside])
        db.session.commit()
        db.session.add_all([
            GroupMembership(group_id=team.id, user_id=users["owner"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["editor"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["viewer"].id, role="admin"),
            GroupMembership(group_id=team.id, user_id=users["member"].id, role="member"),
            GroupMembership(group_id=other.id, user_id=users["owner"].id, role="admin"),
            GroupMembership(group_id=outside.id, user_id=users["editor"].id, role="admin"),
            GroupMembership(group_id=outside.id, user_id=users["member"].id, role="member"),
        ])
        rec = Recording(user_id=users["owner"].id, title="Done", status="COMPLETED", original_filename="d.wav")
        pending = Recording(user_id=users["owner"].id, title="Busy", status="PENDING", original_filename="p.wav")
        tags = {
            "a": Tag(name=f"a-{s}", user_id=users["owner"].id),
            "b": Tag(name=f"b-{s}", user_id=users["owner"].id),
            "mine_viewer": Tag(name=f"v-{s}", user_id=users["viewer"].id),
            "mine_editor": Tag(name=f"e-{s}", user_id=users["editor"].id),
            "mine_member": Tag(name=f"m-{s}", user_id=users["member"].id),
            "team": Tag(name=f"team-{s}", user_id=users["owner"].id, group_id=team.id, auto_share_on_apply=True),
            "other": Tag(name=f"other-{s}", user_id=users["owner"].id, group_id=other.id),
            "outside": Tag(name=f"out-{s}", user_id=users["editor"].id, group_id=outside.id,
                           auto_share_on_apply=True),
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
                                  ("member", "member", None),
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
        ids.update(rec=rec.id, pending=pending.id, team_group=team.id, other_group=other.id,
                   outside_group=outside.id, tokens=tokens)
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
        group_ids = [ids["team_group"], ids["other_group"], ids["outside_group"]]
        GroupMembership.query.filter(GroupMembership.group_id.in_(group_ids)).delete(synchronize_session=False)
        Group.query.filter(Group.id.in_(group_ids)).delete(synchronize_session=False)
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


def _let_reshare(world, user="editor", allowed=True):
    with app.app_context():
        InternalShare.query.filter_by(shared_with_user_id=world[user], source_type="manual").update(
            {"can_reshare": allowed})
        db.session.commit()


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
def test_view_only_recipient_adds_own_personal_tag(world, path):
    resp = _put(world, path, "viewer", "mine_viewer")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "mine_viewer")


@pytest.mark.parametrize("actor, tag, code", [
    pytest.param("viewer", "a", "personal_tag_apply_own_only",
                 id="view-only recipient cannot add the personal tag of another user"),
    pytest.param("editor", "other", "tag_access_denied", id="editor outside the group cannot add its tag"),
])
@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_a_tag_of_someone_else_cannot_be_added(world, path, actor, tag, code):
    resp = _put(world, path, actor, tag)
    assert not _on(world, tag)
    if path == "web_single":
        assert resp.status_code == 403 and resp.get_json()["code"] == code


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_view_only_recipient_cannot_add_group_tag(world, path):
    resp = _put(world, path, "viewer", "team")
    assert not _on(world, "team") and not _group_shares(world)
    if path == "web_single":
        assert resp.status_code == 403 and resp.get_json()["code"] == "group_tag_apply_denied"


@pytest.mark.parametrize("path", ROUTE_PATHS)
def test_editor_who_administers_the_group_adds_group_tag_and_it_shares(world, path):
    # Only with re-share permission: the tag shares the owner's recording
    _put(world, path, "editor", "team")
    assert not _on(world, "team") and not _group_shares(world)
    _let_reshare(world)
    resp = _put(world, path, "editor", "team")
    assert resp.status_code == 200, resp.get_json()
    assert _on(world, "team")
    # Owner excluded, viewer and editor already have shares: only the member
    assert _group_shares(world) == {(world["member"], False)}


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


# --- Taking a tag off ----------------------------------------------------------

def _visible(world, user, rec="rec"):
    with app.app_context():
        recording = db.session.get(Recording, world[rec])
        return [t.id for t in recording.get_visible_tags(db.session.get(User, world[user]))]


def _take(world, path, user, tag, rec="rec"):
    """Take tag off rec through path as user (a session on the web, a token on v1)."""
    tag_id, rec_id = world[tag], world[rec]
    if path in WEB_PATHS:
        c, headers = _client(world, user), {}
    else:
        c, headers = _client(world), {"Authorization": f"Bearer {world['tokens'][user]}"}
    if path == "web_single":
        return c.delete(f"/api/recordings/{rec_id}/tags/{tag_id}", headers=headers)
    if path == "web_bulk":
        return c.post("/api/recordings/bulk-tags", json={"recording_ids": [rec_id], "tag_id": tag_id,
                                                         "action": "remove"}, headers=headers)
    if path == "v1_delete":
        return c.delete(f"/api/v1/recordings/{rec_id}/tags/{tag_id}", headers=headers)
    if path == "v1_put":
        keep = [t for t in _visible(world, user, rec) if t != tag_id]
        return c.put(f"/api/v1/recordings/{rec_id}/tags", json={"tag_ids": keep}, headers=headers)
    if path == "v1_batch":
        return c.patch("/api/v1/recordings/batch", json={"recording_ids": [rec_id],
                                                         "updates": {"remove_tag_ids": [tag_id]}}, headers=headers)
    raise AssertionError(path)


def _share(world, user, can_edit):
    with app.app_context():
        db.session.add(InternalShare(recording_id=world["rec"], owner_id=world["owner"],
                                     shared_with_user_id=world[user], can_edit=can_edit))
        db.session.commit()


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_owner_takes_off_own_personal_tag_and_the_rest_keep_their_order(world, path):
    _seed(world, "a", order=1)
    _seed(world, "b", order=2)
    _seed(world, "mine_viewer", order=3)
    resp = _take(world, path, "owner", "a")
    assert resp.status_code == 200, resp.get_json()
    assert [r[0] for r in _rows(world)] == [world["b"], world["mine_viewer"]]


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_view_only_recipient_takes_off_own_personal_tag(world, path):
    _seed(world, "a", order=1)
    _seed(world, "mine_viewer", order=2)
    resp = _take(world, path, "viewer", "mine_viewer")
    assert resp.status_code == 200, resp.get_json()
    assert [r[0] for r in _rows(world)] == [world["a"]]


# A group tag on a recording gives the group's admins edit access, so a
# view-only recipient who may see it is a plain member. With edit access the
# member still may not: only the recording's owner or a group admin (#578)
@pytest.mark.parametrize("can_edit", [False, True], ids=["view-only member", "member with edit access"])
@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_group_member_cannot_take_off_group_tag_from_another_users_recording(world, path, can_edit):
    _share(world, "member", can_edit=can_edit)
    _seed(world, "team")
    resp = _take(world, path, "member", "team")
    assert _on(world, "team")
    if path in ("web_single", "v1_delete"):
        assert resp.status_code == 403 and resp.get_json()["code"] == "group_tag_remove_restricted"


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_editor_cannot_take_off_another_users_personal_tag(world, path):
    # Not even the recording's owner: a personal tag is its owner's to remove
    _seed(world, "mine_viewer", order=1)
    _seed(world, "a", order=2)
    for user, tag in (("owner", "mine_viewer"), ("editor", "a")):
        resp = _take(world, path, user, tag)
        assert _on(world, tag)
        if path in ("web_single", "v1_delete"):
            assert resp.status_code == 403 and resp.get_json()["code"] == "personal_tag_remove_own_only"


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_editor_who_administers_the_group_takes_off_group_tag_and_its_shares_end(world, path):
    assert _put(world, "web_single", "owner", "team").status_code == 200
    assert _group_shares(world) == {(world["member"], False)}
    resp = _take(world, path, "editor", "team")
    assert resp.status_code == 200, resp.get_json()
    assert not _on(world, "team") and not _group_shares(world)


@pytest.mark.parametrize("actor, tag", [
    pytest.param("editor", "other", id="editor outside the group"),
    # The viewer is in neither the outside group nor owns the recording
    pytest.param("viewer", "outside", id="viewer, tag of a group outside the owner's"),
])
@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_someone_outside_the_group_cannot_take_off_its_tag(world, path, actor, tag):
    _seed(world, tag)
    resp = _take(world, path, actor, tag)
    assert _on(world, tag)
    if path in ("web_single", "v1_delete"):
        assert resp.status_code == 403 and resp.get_json()["code"] == "tag_access_denied"


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_taking_off_a_tag_not_on_the_recording_changes_nothing(world, path):
    _seed(world, "a")
    resp = _take(world, path, "owner", "b")
    if path in ("web_single", "v1_delete"):
        assert resp.status_code == 404 and resp.get_json()["code"] == "tag_not_on_recording"
    else:
        assert resp.status_code == 200
    assert [r[0] for r in _rows(world)] == [world["a"]]


def test_put_by_a_view_only_recipient_keeps_what_they_may_not_remove(world):
    # The member sees the group tag and the own personal tag; the owner's
    # personal tag is hidden from them
    _share(world, "member", can_edit=False)
    _seed(world, "a", order=1)
    _seed(world, "team", order=2)
    _seed(world, "mine_member", order=3)
    c = _client(world)
    headers = {"Authorization": f"Bearer {world['tokens']['member']}"}
    resp = c.put(f"/api/v1/recordings/{world['rec']}/tags", json={"tag_ids": []}, headers=headers)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["removed"] == [world["mine_member"]] and body["added"] == []
    assert [t["id"] for t in body["tags"]] == [world["team"]]
    assert [r[0] for r in _rows(world)] == [world["a"], world["team"]]
    # Listing the group tag keeps it; without edit access the tags on the
    # recording keep their order, and a new tag goes after them
    resp = c.put(f"/api/v1/recordings/{world['rec']}/tags", json={"tag_ids": [world["mine_member"], world["team"]]},
                 headers=headers)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["added"] == [world["mine_member"]]
    assert [r[0] for r in _rows(world)] == [world["a"], world["team"], world["mine_member"]]


@pytest.mark.parametrize("path", REMOVE_PATHS)
def test_owner_takes_off_a_group_tag_of_a_group_they_are_not_in_and_its_shares_end(world, path):
    # An admin of the outside group with edit access puts its tag on the
    # owner's recording, which shares it with that group
    _let_reshare(world)
    assert _put(world, "web_single", "editor", "outside").status_code == 200
    assert _group_shares(world) == {(world["member"], False)}
    # The tag is hidden from the owner, who is not in its group
    assert world["outside"] not in _visible(world, "owner")
    resp = _take(world, path, "owner", "outside")
    assert resp.status_code == 200, resp.get_json()
    if path == "v1_put":
        # PUT keeps the tags the caller cannot see; the owner uses DELETE
        assert _on(world, "outside") and _group_shares(world) == {(world["member"], False)}
        return
    assert not _on(world, "outside") and not _group_shares(world)


def test_owner_sees_a_group_tag_of_a_group_they_are_not_in_marked_in_the_web_app(world):
    _let_reshare(world)
    assert _put(world, "web_single", "editor", "outside").status_code == 200
    _seed(world, "a", order=2)
    owner = _client(world, "owner")
    detail = owner.get(f"/api/recordings/{world['rec']}").get_json()
    tags = {t["id"]: t for t in detail["tags"]}
    # Shown, marked as not the owner's own, with its group
    assert set(tags) == {world["outside"], world["a"]}
    assert tags[world["outside"]].get("is_foreign") is True and tags[world["outside"]]["group_id"]
    # Name, colour and group only: none of the group's prompts or defaults
    assert "custom_prompt" not in tags[world["outside"]] and "default_hotwords" not in tags[world["outside"]]
    assert not tags[world["a"]].get("is_foreign")
    assert detail["has_group_tags"] is True
    listed = next(r for r in owner.get("/api/recordings").get_json()["recordings"] if r["id"] == world["rec"])
    listed_tags = {t["id"]: t for t in listed["tags"]}
    assert listed_tags[world["outside"]].get("is_foreign") is True
    # A recipient outside the group does not see it
    viewer_tags = {t["id"] for t in _client(world, "viewer").get(f"/api/recordings/{world['rec']}").get_json()["tags"]}
    assert world["outside"] not in viewer_tags
    # The removal the web app sends
    resp = owner.delete(f"/api/recordings/{world['rec']}/tags/{world['outside']}")
    assert resp.status_code == 200, resp.get_json()
    assert world["outside"] not in {t["id"] for t in resp.get_json()["recording"]["tags"]}


def test_the_settings_of_a_group_tag_of_a_group_the_owner_is_not_in_do_not_apply(world):
    from src.tasks.processing import resolve_summary_prompt_detail
    with app.app_context():
        tag = db.session.get(Tag, world["outside"])
        tag.custom_prompt = "OUTSIDE GROUP PROMPT"
        db.session.commit()
    _seed(world, "outside")
    with app.app_context():
        rec = db.session.get(Recording, world["rec"])
        assert [t.id for t in rec.get_display_tags(rec.owner)] == [world["outside"]]
        assert resolve_summary_prompt_detail(rec)[1] != "tag"


def test_tag_remove_error_is_the_rule_of_tag_apply_error_except_for_the_owner(world):
    from src.services.tag_apply import tag_apply_error, tag_remove_error
    _share(world, "member", can_edit=True)
    # Putting on another user's recording also needs re-share permission,
    # taking off does not
    with app.app_context():
        rec, editor = db.session.get(Recording, world["rec"]), db.session.get(User, world["editor"])
        team = db.session.get(Tag, world["team"])
        assert tag_apply_error(editor, rec, team) == "recording_share_denied"
        assert tag_remove_error(editor, rec, team) is None
    _let_reshare(world)
    with app.app_context():
        rec = db.session.get(Recording, world["rec"])
        for user_key in ("owner", "editor", "viewer", "member"):
            user = db.session.get(User, world[user_key])
            for tag_key in ("a", "b", "mine_viewer", "mine_member", "team", "other", "outside"):
                tag = db.session.get(Tag, world[tag_key])
                # The one exception: the recording's owner takes off any group tag
                owner_exception = user_key == "owner" and tag.group_id is not None
                expected = tag_apply_error(user, rec, tag) is None or owner_exception
                assert (tag_remove_error(user, rec, tag) is None) == expected, (user_key, tag_key)
        owner = db.session.get(User, world["owner"])
        assert tag_apply_error(owner, rec, db.session.get(Tag, world["outside"])) == "tag_access_denied"
        assert tag_remove_error(owner, rec, db.session.get(Tag, world["outside"])) is None
        # The owner still may not take off another user's personal tag
        assert tag_remove_error(owner, rec, db.session.get(Tag, world["mine_viewer"])) == \
            "personal_tag_remove_own_only"
        viewer = db.session.get(User, world["viewer"])
        assert tag_remove_error(viewer, rec, db.session.get(Tag, world["a"])) == "personal_tag_remove_own_only"
        # Before the group tag is on the recording, its admin has view access only
        assert tag_remove_error(viewer, rec, db.session.get(Tag, world["team"])) == "group_tag_remove_denied"
        member = db.session.get(User, world["member"])
        assert tag_remove_error(member, rec, db.session.get(Tag, world["team"])) == "group_tag_remove_restricted"
        assert tag_remove_error(viewer, rec, None) == "tag_not_found"


@pytest.mark.parametrize("action", ["add", "remove"])
def test_the_web_bulk_tag_update_names_what_it_skipped(world, action):
    # The viewer may put on and take off their own personal tag; a missing
    # recording and one the viewer cannot see answer alike
    with app.app_context():
        hidden = Recording(user_id=world["editor"], title="Hidden", status="COMPLETED", original_filename="h.wav")
        db.session.add(hidden)
        db.session.commit()
        hidden_id = hidden.id
    try:
        if action == "remove":
            _seed(world, "mine_viewer")
        missing = 2 ** 31 - 7
        resp = _client(world, "viewer").post("/api/recordings/bulk-tags", json={
            "recording_ids": [world["rec"], hidden_id, missing], "tag_id": world["mine_viewer"], "action": action})
        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body["affected_ids"] == [world["rec"]]
        assert [(e["id"], e["code"]) for e in body["skipped"]] == [
            (hidden_id, "recording_not_found"), (missing, "recording_not_found")]
        assert all(e["error"] for e in body["skipped"])
        # A refusal by the tag rule is named with its reason
        resp = _client(world, "viewer").post("/api/recordings/bulk-tags", json={
            "recording_ids": [world["rec"]], "tag_id": world["team"], "action": action})
        # The viewer administers the group but has view access only
        expected = "group_tag_apply_denied" if action == "add" else "group_tag_remove_denied"
        assert [(e["id"], e["code"]) for e in resp.get_json()["skipped"]] == [(world["rec"], expected)]
        assert resp.get_json()["affected_ids"] == []
    finally:
        with app.app_context():
            Recording.query.filter_by(id=hidden_id).delete()
            db.session.commit()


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
        assert tag_apply_error(u["editor"], rec, t["team"]) == "recording_share_denied"
        InternalShare.query.filter_by(recording_id=rec.id, shared_with_user_id=u["editor"].id).one().can_reshare = True
        db.session.commit()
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
                                  db.session.get(Tag, world["team"])], by_owner=True)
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


def _deletes_recording_tag_rows():
    """The functions outside tag_apply.py that name RecordingTag and delete
    something, and the lines that drop rows from a recording's or a tag's
    association list or delete from the table in SQL."""
    found = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel == "services/tag_apply.py":
            continue
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            if "RecordingTag" not in names:
                continue
            if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "delete"
                   for n in ast.walk(node)):
                found.add(f"{rel}:{node.name}")
        for number, line in enumerate(text.splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"(tag|recording)_associations\s*\.(remove|clear|pop)\(", code) \
                    or re.search(r"\.(tag|recording)_associations\s*=[^=]", code) \
                    or re.search(r"\bdel\b.*_associations", code) \
                    or re.search(r"DELETE\s+FROM\s+recording_tags", code, re.IGNORECASE):
                found.add(f"{rel}:{number}")
    return found


def test_recording_tag_rows_are_removed_in_one_module():
    # A tag comes off a recording only through tag_apply.detach_tags.
    # Deleting a whole recording or a whole tag removes its rows by the
    # models' cascade, which names no RecordingTag and is not listed here.
    # A startup migration cleans rows up once (_settle_recording_tag_origin).
    found = _deletes_recording_tag_rows()
    assert len([where for where in found if where.startswith("init_db.py:")]) <= 1
    assert {where for where in found if not where.startswith("init_db.py:")} == set()


def test_group_tag_shares_are_applied_in_one_module_and_at_completion():
    # tag_apply.attach_tags applies them when a tag is added; the end of
    # processing applies them to a recording tagged while it was processing,
    # and the sync of a group to members who joined later.
    assert _calls(r"\bapply_tag_shares\(") == {"services/tag_apply.py", "tasks/processing.py", "api/groups.py"}
