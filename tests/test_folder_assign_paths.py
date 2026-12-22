"""Every path that puts a recording in a folder, driven through the same cases.

The paths: the web move (PUT and DELETE /api/recordings/<id>/folder), the
web bulk move, the v1 PATCH, the v1 batch PATCH, the web and v1 uploads, a
joined upload, a live-session finalize and a merge. Each one asks the same
question (src/services/folder_assign.py, folder_assign_error), writes the
folder the same way (assign_folder) and so shares the same way: a group
folder shares as its settings say, and leaving it ends those shares
(#515, #582). A scoped API token without the share scope may not share a
recording by moving it into a group folder, as it may not by tagging it.

With the admin setting enable_folders off, every path is driven again: a
request that moves a recording into a folder gets 403 folders_disabled, a
request that takes a recording out of its folder succeeds and ends the
folder's shares, and a path that creates a recording (uploads, a joined
upload, a live-session finalize, a merge) creates it in no folder.
"""
import io
import json
import os
import secrets
import sys
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, Folder, GroupMembership, InternalShare, Recording, RecordingSession,
                        SystemSetting)
from src.utils.token_auth import hash_token

from tests.folder_shares_support import _client, _shares, team  # noqa: F401  (fixture)
from tests.support import LoginClient as _Client
from tests.upload_join_support import _upload_mocks


MOVE_PATHS = ["web", "bulk", "v1", "batch"]


@pytest.fixture
def world(team, monkeypatch):
    """The team, with internal sharing on everywhere and the owner's API tokens."""
    monkeypatch.setattr(sys.modules["src.app"], "ENABLE_INTERNAL_SHARING", True)
    t = team
    tokens, ids = {}, []
    for key, scopes in (("write", ["read", "write"]), ("share", ["read", "write", "share"]),
                        ("upload", ["read", "write", "upload"]),
                        ("upload_share", ["read", "write", "upload", "share"])):
        plain = f"tok-{secrets.token_urlsafe(16)}"
        token = APIToken(user_id=t["owner"].id, token_hash=hash_token(plain), name=key, scopes=json.dumps(scopes))
        db.session.add(token)
        db.session.flush()
        ids.append(token.id)
        tokens[key] = plain
    db.session.commit()
    t["tokens"] = tokens
    yield t
    db.session.rollback()
    APIToken.query.filter(APIToken.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()


def _token_client():
    return _Client(app, app.response_class)


def _h(t, key):
    return {"Authorization": f"Bearer {t['tokens'][key]}"}


def _move(path, client, rec_id, folder_id, headers=None):
    if path == "web":
        if folder_id is None:
            return client.delete(f"/api/recordings/{rec_id}/folder", headers=headers)
        return client.put(f"/api/recordings/{rec_id}/folder", json={"folder_id": folder_id}, headers=headers)
    if path == "bulk":
        return client.post("/api/recordings/bulk/folder",
                           json={"recording_ids": [rec_id], "folder_id": folder_id}, headers=headers)
    if path == "v1":
        return client.patch(f"/api/v1/recordings/{rec_id}", json={"folder_id": folder_id}, headers=headers)
    return client.patch("/api/v1/recordings/batch",
                        json={"recording_ids": [rec_id], "updates": {"folder_id": folder_id}}, headers=headers)


def _ok(path, resp):
    assert resp.status_code == 200, resp.get_data(as_text=True)
    if path == "batch":
        assert resp.get_json()["results"][0]["success"] is True, resp.get_data(as_text=True)
    if path == "bulk":
        assert resp.get_json()["updated_count"] == 1


def _folder_of(rec_id):
    db.session.expire_all()
    return db.session.get(Recording, rec_id).folder_id


def _assert_shared(t, rec_id, folder, admins_only=False):
    shares = _shares(rec_id)
    expected = {t["other_admin"].id} if admins_only else {t["other_admin"].id, t["member"].id}
    assert set(shares) == expected
    assert shares[t["other_admin"].id].can_edit is True
    if not admins_only:
        assert shares[t["member"].id].can_edit is False
    assert all(s.source_type == "group_folder" and s.source_folder_id == folder.id
               and s.owner_id == t["owner"].id for s in shares.values())


# --------------------------------------------------------------- moves


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_owner_moves_into_a_personal_folder(world, path):
    t = world
    personal, rec = t["folder"](group_id=None), t["recording"]()
    _ok(path, _move(path, _client(t["owner"]), rec.id, personal.id))
    assert _folder_of(rec.id) == personal.id
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_owner_moves_into_a_group_folder_that_shares_with_every_member(world, path):
    t = world
    f, rec = t["folder"](auto=True, lead=False), t["recording"]()
    _ok(path, _move(path, _client(t["owner"]), rec.id, f.id))
    assert _folder_of(rec.id) == f.id
    _assert_shared(t, rec.id, f)


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_owner_moves_into_a_group_folder_that_shares_with_its_leads(world, path):
    t = world
    f, rec = t["folder"](auto=False, lead=True), t["recording"]()
    _ok(path, _move(path, _client(t["owner"]), rec.id, f.id))
    _assert_shared(t, rec.id, f, admins_only=True)


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_leaving_a_group_folder_ends_its_shares(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    client = _client(t["owner"])
    _ok(path, _move(path, client, rec.id, f.id))
    _ok(path, _move(path, client, rec.id, None))
    assert _folder_of(rec.id) is None
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_moving_to_a_personal_folder_ends_the_group_folder_shares(world, path):
    t = world
    f, personal, rec = t["folder"](), t["folder"](group_id=None), t["recording"]()
    client = _client(t["owner"])
    _ok(path, _move(path, client, rec.id, f.id))
    _ok(path, _move(path, client, rec.id, personal.id))
    assert _folder_of(rec.id) == personal.id
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_moving_between_group_folders_keeps_the_shares_the_new_folder_gives(world, path):
    t = world
    first, leads_only, rec = t["folder"](), t["folder"](auto=False, lead=True), t["recording"]()
    client = _client(t["owner"])
    _ok(path, _move(path, client, rec.id, first.id))
    _ok(path, _move(path, client, rec.id, leads_only.id))
    # The member's share had only the first folder as its reason.
    _assert_shared(t, rec.id, leads_only, admins_only=True)


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_a_manual_share_survives_leaving_the_folder(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    db.session.add(InternalShare(recording_id=rec.id, owner_id=t["owner"].id,
                                 shared_with_user_id=t["member"].id, can_edit=False, can_reshare=False))
    db.session.commit()
    client = _client(t["owner"])
    _ok(path, _move(path, client, rec.id, f.id))
    _ok(path, _move(path, client, rec.id, None))
    shares = _shares(rec.id)
    assert set(shares) == {t["member"].id} and shares[t["member"].id].source_type in (None, "manual")


def _share_with(t, rec, user, can_edit, can_reshare=False):
    db.session.add(InternalShare(recording_id=rec.id, owner_id=t["owner"].id, shared_with_user_id=user.id,
                                 can_edit=can_edit, can_reshare=can_reshare))
    db.session.commit()


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_a_member_with_edit_access_cannot_move_into_the_group_folder(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    _share_with(t, rec, t["member"], can_edit=True)
    resp = _move(path, _client(t["member"]), rec.id, f.id)
    if path == "batch":
        assert resp.get_json()["results"][0]["code"] == "folder_assign_restricted"
    else:
        assert resp.status_code == 403 and resp.get_json()["code"] == "folder_assign_restricted"
    assert _folder_of(rec.id) is None
    assert set(_shares(rec.id)) == {t["member"].id}


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_a_viewer_cannot_move(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    _share_with(t, rec, t["other_admin"], can_edit=False)
    resp = _move(path, _client(t["other_admin"]), rec.id, f.id)
    if path == "batch":
        assert resp.get_json()["results"][0]["code"] == "permission_denied"
    elif path == "bulk":
        # The bulk move skips a recording the caller cannot edit and names it.
        assert resp.status_code == 200 and resp.get_json()["updated_count"] == 0
        assert [(s["id"], s["code"]) for s in resp.get_json()["skipped"]] == [(rec.id, "permission_denied")]
    else:
        assert resp.status_code == 403
        assert resp.get_json()["code"] == ("recording_modify_denied" if path == "web" else "permission_denied")
    assert _folder_of(rec.id) is None


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_a_group_admin_with_edit_and_reshare_access_may_move_and_it_shares(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    _share_with(t, rec, t["other_admin"], can_edit=True, can_reshare=True)
    _ok(path, _move(path, _client(t["other_admin"]), rec.id, f.id))
    assert _folder_of(rec.id) == f.id
    assert set(_shares(rec.id)) == {t["other_admin"].id, t["member"].id}


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_a_folder_the_caller_cannot_use_is_refused(world, path):
    t = world
    rec = t["recording"]()
    theirs = Folder(name=f"own_{uuid.uuid4().hex[:6]}", user_id=t["other_admin"].id)
    db.session.add(theirs)
    db.session.commit()
    resp = _move(path, _client(t["owner"]), rec.id, theirs.id)
    if path == "batch":
        assert resp.status_code == 403 and resp.get_json()["code"] == "target_folder_access_denied"
    else:
        assert resp.status_code == 403
        assert resp.get_json()["code"] == ("target_folder_access_denied" if path == "v1" else "folder_access_denied")
    assert _folder_of(rec.id) is None


# ------------------------------------------------- scoped API tokens


TOKEN_PATHS = ["v1", "batch"]


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_a_token_without_share_scope_cannot_share_by_moving(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    resp = _move(path, _token_client(), rec.id, f.id, headers=_h(t, "write"))
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["code"] == "insufficient_scope"
    assert resp.get_json()["required_scopes"] == ["share"]
    assert _folder_of(rec.id) is None
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_a_token_without_share_scope_may_move_where_nothing_is_shared(world, path):
    t = world
    personal, quiet, rec = t["folder"](group_id=None), t["folder"](auto=False, lead=False), t["recording"]()
    client = _token_client()
    for folder in (personal, quiet):
        _ok(path, _move(path, client, rec.id, folder.id, headers=_h(t, "write")))
        assert _folder_of(rec.id) == folder.id
    _ok(path, _move(path, client, rec.id, None, headers=_h(t, "write")))
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_a_token_without_share_scope_may_move_a_recording_already_shared(world, path):
    t = world
    first, second, rec = t["folder"](), t["folder"](), t["recording"]()
    _ok(path, _move(path, _client(t["owner"]), rec.id, first.id))
    # Every member already has the recording: the move shares it with nobody new.
    _ok(path, _move(path, _token_client(), rec.id, second.id, headers=_h(t, "write")))
    _assert_shared(t, rec.id, second)


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_a_token_with_share_scope_shares_by_moving(world, path):
    t = world
    f, rec = t["folder"](), t["recording"]()
    _ok(path, _move(path, _token_client(), rec.id, f.id, headers=_h(t, "share")))
    _assert_shared(t, rec.id, f)


def test_a_refused_batch_changes_nothing(world):
    t = world
    personal, f = t["folder"](group_id=None), t["folder"]()
    r1, r2 = t["recording"](), t["recording"]()
    r1.folder_id = personal.id
    db.session.commit()
    resp = _token_client().patch("/api/v1/recordings/batch", headers=_h(t, "write"),
                                 json={"recording_ids": [r1.id, r2.id], "updates": {"folder_id": f.id}})
    assert resp.status_code == 403 and resp.get_json()["code"] == "insufficient_scope"
    assert _folder_of(r1.id) == personal.id and _folder_of(r2.id) is None
    assert _shares(r1.id) == {} and _shares(r2.id) == {}


def test_a_refused_patch_changes_no_other_field(world):
    t = world
    f, rec = t["folder"](), t["recording"]()
    resp = _token_client().patch(f"/api/v1/recordings/{rec.id}", headers=_h(t, "write"),
                                 json={"title": "renamed", "folder_id": f.id})
    assert resp.status_code == 403
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).title == "r"


def test_a_v1_upload_token_without_share_scope_cannot_upload_into_a_sharing_folder(world):
    t = world
    f = t["folder"]()
    data = {"folder_id": str(f.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _token_client().post("/api/v1/recordings/upload", data=data, headers=_h(t, "upload"),
                                    content_type="multipart/form-data")
    assert resp.status_code == 403 and resp.get_json()["code"] == "insufficient_scope"
    assert Recording.query.filter_by(user_id=t["owner"].id).count() == 0


def test_a_v1_upload_token_with_share_scope_uploads_and_shares(world):
    t = world
    f = t["folder"]()
    data = {"folder_id": str(f.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _token_client().post("/api/v1/recordings/upload", data=data, headers=_h(t, "upload_share"),
                                    content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    rec = Recording.query.filter_by(user_id=t["owner"].id, folder_id=f.id).one()
    _assert_shared(t, rec.id, f)


def test_a_v1_upload_token_without_share_scope_uploads_into_a_personal_folder(world):
    t = world
    personal = t["folder"](group_id=None)
    data = {"folder_id": str(personal.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _token_client().post("/api/v1/recordings/upload", data=data, headers=_h(t, "upload"),
                                    content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    assert Recording.query.filter_by(user_id=t["owner"].id, folder_id=personal.id).count() == 1


# ------------------------------------------- new recordings in a folder


@pytest.mark.parametrize("url", ["/upload", "/api/v1/recordings/upload"])
def test_upload_into_a_group_folder_shares(world, url):
    t = world
    f = t["folder"]()
    data = {"folder_id": str(f.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post(url, data=data, content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    rec = Recording.query.filter_by(user_id=t["owner"].id, folder_id=f.id).one()
    _assert_shared(t, rec.id, f)


def test_upload_ignores_a_folder_the_owner_cannot_use(world):
    t = world
    theirs = Folder(name=f"own_{uuid.uuid4().hex[:6]}", user_id=t["other_admin"].id)
    db.session.add(theirs)
    db.session.commit()
    data = {"folder_id": str(theirs.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post("/upload", data=data, content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    rec = Recording.query.filter_by(user_id=t["owner"].id).one()
    assert rec.folder_id is None


def _finalize(t, client, folder_id):
    app.config["UPLOAD_FOLDER"] = str(t["tmp"])
    sid = client.post("/upload/session", json={"mime_type": "audio/webm"}).get_json()["session_id"]
    client.post(f"/upload/session/{sid}/chunks/1", data=b"\x00" * 100, content_type="application/octet-stream")
    with patch("src.services.job_queue.job_queue.enqueue", return_value=1):
        resp = client.post(f"/upload/session/{sid}/finalize", json={"title": "Live", "folder_id": folder_id})
    return sid, resp


def _end_session(sid):
    RecordingSession.query.filter_by(id=sid).delete(synchronize_session=False)
    db.session.commit()


def test_session_finalize_into_a_group_folder_shares(world):
    t = world
    f = t["folder"]()
    sid, resp = _finalize(t, _client(t["owner"]), f.id)
    try:
        assert resp.status_code == 202, resp.get_data(as_text=True)
        rec_id = resp.get_json()["recording_id"]
        assert _folder_of(rec_id) == f.id
        _assert_shared(t, rec_id, f)
    finally:
        _end_session(sid)


def test_session_finalize_refuses_a_folder_the_caller_cannot_use(world):
    t = world
    theirs = Folder(name=f"own_{uuid.uuid4().hex[:6]}", user_id=t["other_admin"].id)
    db.session.add(theirs)
    db.session.commit()
    sid, resp = _finalize(t, _client(t["owner"]), theirs.id)
    try:
        assert resp.status_code == 403 and resp.get_json()["code"] == "target_folder_access_denied"
    finally:
        _end_session(sid)


def _merge(t, first_folder):
    from tests.merge_export_support import _endpoint_mocks
    r1, r2 = t["recording"](), t["recording"]()
    r1.folder_id = first_folder.id if first_folder else None
    db.session.commit()
    with _endpoint_mocks():
        resp = _client(t["owner"]).post("/api/recordings/merge", json={"recording_ids": [r1.id, r2.id]})
    assert resp.status_code in (200, 201, 202), resp.get_data(as_text=True)
    return resp.get_json()["recording_id"]


def test_merge_keeps_the_first_group_folder_and_shares(world):
    t = world
    f = t["folder"]()
    merged = _merge(t, f)
    assert _folder_of(merged) == f.id
    _assert_shared(t, merged, f)


def test_merge_keeps_the_first_personal_folder(world):
    t = world
    personal = t["folder"](group_id=None)
    merged = _merge(t, personal)
    assert _folder_of(merged) == personal.id
    assert _shares(merged) == {}


def test_merge_leaves_out_a_folder_of_a_group_the_owner_left(world):
    t = world
    f = t["folder"]()
    GroupMembership.query.filter_by(group_id=t["group"].id, user_id=t["owner"].id).delete()
    db.session.commit()
    merged = _merge(t, f)
    assert _folder_of(merged) is None
    assert _shares(merged) == {}


# ------------------------------------------------------ the bulk move's reply


def test_the_bulk_move_names_what_it_skipped(world):
    t = world
    shared_view, unseen = t["recording"](), t["recording"]()
    _share_with(t, shared_view, t["other_admin"], can_edit=False)
    theirs = Folder(name=f"own_{uuid.uuid4().hex[:6]}", user_id=t["other_admin"].id)
    db.session.add(theirs)
    db.session.commit()
    # The other admin's own recording, so that one id moves
    own = Recording(user_id=t["other_admin"].id, title="o", audio_path="/tmp/o.mp3", status="COMPLETED")
    db.session.add(own)
    db.session.commit()
    missing = own.id + 100000
    try:
        resp = _client(t["other_admin"]).post("/api/recordings/bulk/folder", json={
            "recording_ids": [own.id, shared_view.id, unseen.id, missing], "folder_id": theirs.id})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        body = resp.get_json()
        assert body["success"] is True and body["updated_count"] == 1
        assert [(s["id"], s["code"]) for s in body["skipped"]] == [
            (shared_view.id, "permission_denied"), (unseen.id, "recording_not_found"),
            (missing, "recording_not_found")]
        assert all(s["error"] for s in body["skipped"])
        assert _folder_of(own.id) == theirs.id
        assert _folder_of(shared_view.id) is None and _folder_of(unseen.id) is None
    finally:
        Recording.query.filter_by(id=own.id).delete()
        db.session.commit()


def test_a_bulk_move_that_skips_nothing_says_so(world):
    t = world
    rec = t["recording"]()
    resp = _move("bulk", _client(t["owner"]), rec.id, None)
    assert resp.get_json()["skipped"] == []


# ------------------------------------------------------- folders turned off


@pytest.fixture
def folders_off(world):
    """The world with the admin setting enable_folders off."""
    SystemSetting.set_setting("enable_folders", "false", setting_type="boolean")
    yield world
    SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")


def _place(t, rec, folder):
    """Put rec in folder while folders are on, as before the admin turned them off."""
    SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
    _ok("web", _move("web", _client(t["owner"]), rec.id, folder.id))
    SystemSetting.set_setting("enable_folders", "false", setting_type="boolean")


def _disabled(resp):
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["code"] == "folders_disabled"


@pytest.mark.parametrize("path", MOVE_PATHS)
def test_folders_off_refuses_a_move_into_a_folder(folders_off, path):
    t = folders_off
    f, rec = t["folder"](), t["recording"]()
    _disabled(_move(path, _client(t["owner"]), rec.id, f.id))
    assert _folder_of(rec.id) is None
    assert _shares(rec.id) == {}


# Every way to take a recording out of its folder: the web DELETE, the web
# PUT with null, the web bulk move, the v1 PATCH and the v1 batch PATCH with null
OUT_PATHS = MOVE_PATHS + ["web_put_null"]


def _move_out(path, client, rec_id, headers=None):
    if path == "web_put_null":
        return client.put(f"/api/recordings/{rec_id}/folder", json={"folder_id": None}, headers=headers)
    return _move(path, client, rec_id, None, headers=headers)


@pytest.mark.parametrize("path", OUT_PATHS)
def test_folders_off_takes_a_recording_out_of_its_folder_and_ends_its_shares(folders_off, path):
    t = folders_off
    f, rec = t["folder"](), t["recording"]()
    _place(t, rec, f)
    _assert_shared(t, rec.id, f)
    _ok("web" if path == "web_put_null" else path, _move_out(path, _client(t["owner"]), rec.id))
    assert _folder_of(rec.id) is None
    assert _shares(rec.id) == {}


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_folders_off_refuses_a_token_move(folders_off, path):
    t = folders_off
    personal, rec = t["folder"](group_id=None), t["recording"]()
    _disabled(_move(path, _token_client(), rec.id, personal.id, headers=_h(t, "share")))
    assert _folder_of(rec.id) is None


def test_folders_off_refuses_a_patch_without_changing_other_fields(folders_off):
    t = folders_off
    personal, rec = t["folder"](group_id=None), t["recording"]()
    _disabled(_client(t["owner"]).patch(f"/api/v1/recordings/{rec.id}",
                                        json={"title": "renamed", "folder_id": personal.id}))
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).title == "r"


def test_folders_off_a_patch_without_a_folder_still_works(folders_off):
    t = folders_off
    rec = t["recording"]()
    resp = _client(t["owner"]).patch(f"/api/v1/recordings/{rec.id}", json={"title": "renamed"})
    assert resp.status_code == 200, resp.get_data(as_text=True)


def test_folders_off_refuses_reading_a_folder_through_v1(folders_off):
    t = folders_off
    personal = t["folder"](group_id=None)
    _disabled(_client(t["owner"]).get(f"/api/v1/folders/{personal.id}"))
    assert _client(t["owner"]).get("/api/v1/folders").get_json() == []


@pytest.mark.parametrize("url", ["/upload", "/api/v1/recordings/upload"])
def test_folders_off_an_upload_is_kept_in_no_folder(folders_off, url):
    t = folders_off
    f = t["folder"]()
    data = {"folder_id": str(f.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post(url, data=data, content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    rec = Recording.query.filter_by(user_id=t["owner"].id).one()
    assert rec.folder_id is None
    assert _shares(rec.id) == {}
    if url.startswith("/api/v1"):
        # The folder is reported as one the upload could not use.
        assert resp.get_json()["ignored"]["folder_id"] == f.id


def test_folders_off_a_strict_v1_upload_naming_a_folder_is_refused(folders_off):
    t = folders_off
    f = t["folder"](group_id=None)
    data = {"folder_id": str(f.id), "strict": "true", "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post("/api/v1/recordings/upload", data=data, content_type="multipart/form-data")
    assert resp.status_code == 400 and resp.get_json()["ignored"]["folder_id"] == f.id
    assert Recording.query.filter_by(user_id=t["owner"].id).count() == 0


def test_folders_off_a_joined_upload_is_kept_in_no_folder(folders_off):
    from tests.upload_join_support import _part
    t = folders_off
    f = t["folder"]()
    client, group = _client(t["owner"]), uuid.uuid4().hex
    with _upload_mocks(t["tmp"], durations=[60.0, 60.0]):
        bodies = [_part(client, group, i, 2, folder_id=str(f.id)) for i in range(2)]
    assert [b.status_code for b in bodies] == [202, 202], bodies[-1].get_data(as_text=True)
    rec_id = bodies[-1].get_json()["id"]
    assert _folder_of(rec_id) is None
    assert _shares(rec_id) == {}


def test_folders_off_a_session_finalize_is_kept_in_no_folder(folders_off):
    t = folders_off
    f = t["folder"]()
    sid, resp = _finalize(t, _client(t["owner"]), f.id)
    try:
        assert resp.status_code == 202, resp.get_data(as_text=True)
        rec_id = resp.get_json()["recording_id"]
        assert _folder_of(rec_id) is None
        assert _shares(rec_id) == {}
    finally:
        _end_session(sid)


def test_folders_off_a_merge_is_kept_in_no_folder(folders_off):
    t = folders_off
    f = t["folder"]()
    merged = _merge(t, f)
    assert _folder_of(merged) is None
    assert _shares(merged) == {}
