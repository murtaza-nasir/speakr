"""Tags and folder of an upload by name, and the default tags and folder of an API token.

SHARED-DB: users, groups, tags, folders, tokens and recordings are removed
afterwards.
"""

import io
import json
import os
import secrets
import sys
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, APITokenTag, Folder, Group, GroupMembership, InternalShare, ProcessingJob,
                        Recording, SystemSetting, Tag, User)
from src.utils.token_auth import hash_token
from tests.support import LoginClient, login_client
from tests.test_asr_voice_recorder_upload import _upload_mocks

app.config["WTF_CSRF_ENABLED"] = False
V1 = "/api/v1/recordings/upload"


@pytest.fixture
def world():
    s = secrets.token_hex(4)
    with app.app_context():
        me = User(username=f"ud_{s}", email=f"ud_{s}@local.test", password="x")
        other = User(username=f"uo_{s}", email=f"uo_{s}@local.test", password="x")
        db.session.add_all([me, other])
        db.session.flush()
        group = Group(name=f"g_{s}")
        db.session.add(group)
        db.session.flush()
        db.session.add_all([GroupMembership(group_id=group.id, user_id=me.id, role="member"),
                            GroupMembership(group_id=group.id, user_id=other.id, role="admin")])
        tags = {
            "bedroom": Tag(name="Bedroom", user_id=me.id, default_language="de"),
            "pod": Tag(name="Pod", user_id=me.id, default_language="fr"),
            "foreign": Tag(name="Foreign", user_id=other.id),
            "team": Tag(name="Team", user_id=other.id, group_id=group.id, auto_share_on_apply=True),
            "quiet": Tag(name="Quiet", user_id=other.id, group_id=group.id, auto_share_on_apply=False,
                         share_with_group_lead=False),
            "team_bedroom": Tag(name="bedroom", user_id=other.id, group_id=group.id),
        }
        folders = {
            "home": Folder(name="Home", user_id=me.id), "work": Folder(name="Work", user_id=me.id),
            "foreign_folder": Folder(name="Foreign", user_id=other.id),
            "team_folder": Folder(name="Team", user_id=other.id, group_id=group.id, auto_share_on_apply=True),
        }
        db.session.add_all([*tags.values(), *folders.values()])
        before = SystemSetting.get_setting("enable_folders", None)
        SystemSetting.set_setting("enable_folders", "true")
        db.session.commit()
        ids = {"me": me.id, "other": other.id, "group": group.id,
               **{k: v.id for k, v in {**tags, **folders}.items()}}
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        users = [ids["me"], ids["other"]]
        recs = [r for (r,) in db.session.query(Recording.id).filter(Recording.user_id.in_(users))]
        InternalShare.query.filter(InternalShare.recording_id.in_(recs)).delete(synchronize_session=False)
        ProcessingJob.query.filter(ProcessingJob.user_id.in_(users)).delete(synchronize_session=False)
        for model, wanted in ((Recording, recs), (Group, [ids["group"]])):
            for row in model.query.filter(model.id.in_(wanted)):
                if model is Group:
                    for tag in Tag.query.filter_by(group_id=row.id):
                        db.session.delete(tag)
                    for folder in Folder.query.filter_by(group_id=row.id):
                        db.session.delete(folder)
                    db.session.flush()
                db.session.delete(row)
        db.session.flush()
        for user in User.query.filter(User.id.in_(users)):
            db.session.delete(user)
        SystemSetting.set_setting("enable_folders", "false" if before is None else str(before))
        db.session.commit()
        assert APITokenTag.query.filter(APITokenTag.tag_id.in_(
            [ids["bedroom"], ids["pod"], ids["team"]])).count() == 0, "no default is left for a reused id"


def _token(world, scopes=("upload",), tags=(), folder=None):
    plain = f"tok-{secrets.token_urlsafe(16)}"
    with app.app_context():
        token = APIToken(user_id=world["me"], token_hash=hash_token(plain), name="pod",
                         scopes=None if scopes is None else json.dumps(sorted(scopes)))
        db.session.add(token)
        db.session.flush()
        token.set_default_tags([db.session.get(Tag, world[t]) for t in tags])
        token.default_folder_id = world[folder] if folder else None
        db.session.commit()
        return plain, token.id


@contextmanager
def _client(world, session=False):
    with app.app_context():
        client = login_client(app, world["me"], client_class=LoginClient) if session else app.test_client()
        yield client


def _upload(tmp_path, plain, expect=202, **fields):
    with app.app_context(), _upload_mocks(tmp_path) as (_, enqueue, _hook):
        r = app.test_client().post(V1, data={"file": (io.BytesIO(secrets.token_bytes(64)), "a.m4a"), **fields},
                                   content_type="multipart/form-data", headers={"Authorization": f"Bearer {plain}"})
        assert r.status_code == expect, r.get_data(as_text=True)
        params = enqueue.call_args.kwargs["params"] if enqueue.call_args else None
        return r.get_json(), params


def _stored(rid):
    with app.app_context():
        rec = db.session.get(Recording, rid)
        return [a.tag_id for a in sorted(rec.tag_associations, key=lambda a: a.order)], rec.folder_id


# --- names ---------------------------------------------------------------

def test_tag_names_are_found_with_an_upload_only_token(world, tmp_path):
    plain, _ = _token(world)
    data, params = _upload(tmp_path, plain, **{"tag_names[0]": " pod ", "tag_names[1]": "Bedroom"})
    assert _stored(data["id"])[0] == [world["pod"], world["bedroom"]]
    assert data["ignored"] == {"tag_ids": [], "tag_names": [], "folder_id": None, "folder_name": None}
    assert params["language"] == "fr", "the settings of a named tag apply"


def test_a_group_tag_is_not_found_by_name(world, tmp_path):
    """An admin of any group could otherwise get the uploads of a member by the name of a tag."""
    plain, _ = _token(world, scopes=None, folder="home")
    for name in ("Bedroom", "bedroom", "BEDROOM"):
        assert _stored(_upload(tmp_path, plain, **{"tag_names[0]": name})[0]["id"])[0] == [world["bedroom"]]
    data, _ = _upload(tmp_path, plain, folder_name="Team", **{"tag_names[0]": "Team", "tag_names[1]": "Quiet"})
    assert _stored(data["id"]) == ([], world["home"])
    assert data["ignored"]["tag_names"] == ["Team", "Quiet"] and data["ignored"]["folder_name"] == "Team"
    with app.app_context():
        assert InternalShare.query.filter_by(recording_id=data["id"]).count() == 0


def test_unknown_foreign_and_ambiguous_names_are_reported(world, tmp_path):
    with app.app_context():
        db.session.add_all([Tag(name="Twice", user_id=world["me"]), Tag(name="twice", user_id=world["me"])])
        db.session.commit()
    plain, _ = _token(world)
    data, _ = _upload(tmp_path, plain, **{"tag_names[0]": "Nope", "tag_names[1]": "Foreign", "tag_names[2]": "TWICE",
                                          "tag_names[3]": "\0bad"})
    assert data["ignored"]["tag_names"] == ["Nope", "Foreign", "TWICE", "\0bad"]
    assert _stored(data["id"])[0] == []
    with app.app_context():
        assert Tag.query.filter_by(user_id=world["me"], name="Nope").count() == 0, "a name never creates a tag"
    data, _ = _upload(tmp_path, plain, expect=400, strict="true", **{"tag_names[0]": "Nope"})
    assert data["code"] == "invalid_parameter" and data["ignored"]["tag_names"] == ["Nope"]


def test_ids_and_names_together_keep_each_tag_once(world, tmp_path):
    plain, _ = _token(world)
    data, params = _upload(tmp_path, plain, **{"tag_ids[0]": str(world["pod"]), "tag_ids[1]": str(world["foreign"]),
                                               "tag_names[0]": "Bedroom", "tag_names[1]": "Pod"})
    assert _stored(data["id"])[0] == [world["pod"], world["bedroom"]]
    assert data["ignored"]["tag_ids"] == [world["foreign"]]
    assert params["language"] == "fr"


SHARING_UPLOADS = {
    "tag_id after an unknown tag_ids": {"tag_ids[0]": "999999999", "tag_id": "{team}"},
    "tag id with a space": {"tag_ids[0]": " {team}"},
    "tag id with a sign": {"tag_ids[0]": "+{team}"},
    "tag id as a decimal": {"tag_ids[0]": "{team}.0"},
    "tag after a hundred others": {**{f"tag_ids[{i}]": "{pod}" for i in range(100)}, "tag_ids[100]": "{team}"},
    "tag number out of order": {"tag_ids[7]": "{team}"},
    "folder id with a space": {"folder_id": " {team_folder}"},
    "folder id with a sign": {"folder_id": "+{team_folder}"},
    "folder id as a decimal": {"folder_id": "{team_folder}.0"},
}


@pytest.mark.parametrize("fields", SHARING_UPLOADS.values(), ids=SHARING_UPLOADS.keys())
def test_no_spelling_of_an_id_shares_without_the_share_scope(world, tmp_path, fields):
    plain, _ = _token(world)
    form = {name: value.format(**world) for name, value in fields.items()}
    with app.app_context(), _upload_mocks(tmp_path):
        r = app.test_client().post(V1, data={"file": (io.BytesIO(secrets.token_bytes(64)), "a.m4a"), **form},
                                   content_type="multipart/form-data", headers={"Authorization": f"Bearer {plain}"})
    data = r.get_json()
    if r.status_code == 403:
        assert data["code"] == "insufficient_scope"
        return
    assert r.status_code == 202, data
    tags, folder = _stored(data["id"])
    assert world["team"] not in tags and folder != world["team_folder"]
    assert data["ignored"]["tag_ids"] or data["ignored"]["folder_id"], "what was left out is reported"


def test_ids_that_are_no_ids_are_reported(world, tmp_path):
    plain, _ = _token(world)
    for raw in ("\u00b2", str(2 ** 70), "x", "-1"):
        data, _ = _upload(tmp_path, plain, folder_id=raw, **{"tag_ids[0]": raw, "tag_ids[1]": str(world["pod"])})
        assert _stored(data["id"]) == ([world["pod"]], None)
        assert data["ignored"]["tag_ids"] == [raw] and data["ignored"]["folder_id"] == raw


def test_a_folder_is_found_by_name_with_an_upload_only_token(world, tmp_path):
    plain, _ = _token(world, tags=("pod",), folder="home")
    for name in ("Work", " work ", "WORK"):
        data, _ = _upload(tmp_path, plain, folder_name=name)
        assert _stored(data["id"]) == ([world["pod"]], world["work"]), "the named folder replaces the default"
        assert data["ignored"]["folder_name"] is None
    plain, _ = _token(world)
    assert _stored(_upload(tmp_path, plain, folder_name="Work")[0]["id"]) == ([], world["work"])


def test_an_unknown_folder_name_is_reported_and_the_default_folder_used(world, tmp_path):
    with app.app_context():
        db.session.add_all([Folder(name="Twice", user_id=world["me"]), Folder(name="twice", user_id=world["me"])])
        db.session.commit()
    plain, _ = _token(world, folder="home")
    bare, _ = _token(world)
    for name in ("Nope", "Foreign", "TWICE", "\0bad"):
        data, _ = _upload(tmp_path, plain, folder_name=name)
        assert _stored(data["id"])[1] == world["home"] and data["ignored"]["folder_name"] == name
        assert _stored(_upload(tmp_path, bare, folder_name=name)[0]["id"])[1] is None
    with app.app_context():
        assert Folder.query.filter_by(user_id=world["me"], name="Nope").count() == 0, "a name never creates a folder"
    data, _ = _upload(tmp_path, plain, expect=400, strict="true", folder_name="Nope")
    assert data["code"] == "invalid_parameter" and data["ignored"]["folder_name"] == "Nope"
    assert _stored(_upload(tmp_path, plain, folder_name="  ")[0]["id"])[1] == world["home"], "blank is not sent"


def test_a_folder_id_comes_before_a_folder_name(world, tmp_path):
    plain, _ = _token(world)
    data, _ = _upload(tmp_path, plain, folder_id=str(world["home"]), folder_name="Work")
    assert _stored(data["id"])[1] == world["home"]


def test_folders_off_leaves_a_named_folder_out(world, tmp_path):
    plain, _ = _token(world)
    with app.app_context():
        SystemSetting.set_setting("enable_folders", "false")
        db.session.commit()
    data, _ = _upload(tmp_path, plain, folder_name="Work")
    assert _stored(data["id"])[1] is None and data["ignored"]["folder_name"] == "Work"


def test_a_replayed_duplicate_names_the_folder_and_tags_it_did_not_store(world, tmp_path):
    plain, _ = _token(world)
    replay = {"id": 0, "duplicate_replay": True, "ignored": {"tag_ids": [], "folder_id": world["work"], "fields": []}}
    with app.app_context():
        with patch("src.api.recordings.ingest_uploaded_recording",
                   side_effect=lambda **kw: (app.json.response(replay), 202)) as ingest:
            r = app.test_client().post(V1, data={"file": (io.BytesIO(b"x"), "a.m4a"), "folder_name": "Work",
                                                 "tag_names[0]": "Pod"},
                                       content_type="multipart/form-data", headers={"Authorization": f"Bearer {plain}"})
        assert ingest.call_args.kwargs["form"]["folder_id"] == str(world["work"])
        assert r.get_json()["ignored"] == {"tag_ids": [], "tag_names": ["Pod"], "folder_id": world["work"],
                                           "folder_name": "Work", "fields": []}


# --- defaults of the token --------------------------------------------------

def test_defaults_apply_to_an_upload(world, tmp_path):
    plain, _ = _token(world, tags=("pod", "bedroom"), folder="home")
    data, params = _upload(tmp_path, plain)
    assert _stored(data["id"]) == ([world["pod"], world["bedroom"]], world["home"])
    assert params["language"] == "fr"


def test_the_request_comes_before_the_defaults(world, tmp_path):
    plain, _ = _token(world, tags=("pod",), folder="home")
    data, params = _upload(tmp_path, plain, folder_id=str(world["work"]), **{"tag_names[0]": "Bedroom"})
    assert _stored(data["id"]) == ([world["bedroom"], world["pod"]], world["work"])
    assert params["language"] == "de"
    data, _ = _upload(tmp_path, plain, tag_id=str(world["bedroom"]))
    assert _stored(data["id"]) == ([world["bedroom"], world["pod"]], world["home"])
    data, _ = _upload(tmp_path, plain, folder_id=str(world["foreign_folder"]))
    assert _stored(data["id"])[1] is None and data["ignored"]["folder_id"] == world["foreign_folder"]


def test_another_token_and_a_session_have_no_defaults(world, tmp_path):
    _token(world, tags=("pod",), folder="home")
    plain, _ = _token(world)
    assert _stored(_upload(tmp_path, plain)[0]["id"]) == ([], None)


def test_a_default_that_cannot_be_used_does_not_stop_the_upload(world, tmp_path):
    plain, _ = _token(world, tags=("team", "pod"), folder="team_folder")
    data, _ = _upload(tmp_path, plain, strict="true")
    assert _stored(data["id"]) == ([world["pod"]], None)
    assert data["ignored"] == {"tag_ids": [world["team"]], "tag_names": [], "folder_id": world["team_folder"],
                               "folder_name": None}
    with app.app_context():
        assert InternalShare.query.filter_by(recording_id=data["id"]).count() == 0

    full, _ = _token(world, scopes=None, tags=("team", "pod"), folder="team_folder")
    data, _ = _upload(tmp_path, full)
    assert _stored(data["id"]) == ([world["team"], world["pod"]], world["team_folder"])

    with app.app_context():
        GroupMembership.query.filter_by(user_id=world["me"]).delete()
        db.session.commit()
    data, _ = _upload(tmp_path, full)
    assert _stored(data["id"]) == ([world["pod"]], None), "the user left the group"


def test_folders_off_leaves_the_default_folder_out(world, tmp_path):
    plain, _ = _token(world, tags=("pod",), folder="home")
    with app.app_context():
        SystemSetting.set_setting("enable_folders", "false")
        db.session.commit()
    assert _stored(_upload(tmp_path, plain)[0]["id"]) == ([world["pod"]], None)


def test_the_voice_recorder_upload_gets_the_defaults(world, tmp_path):
    plain, _ = _token(world, tags=("pod", "team"), folder="home")
    with app.app_context(), _upload_mocks(tmp_path):
        r = app.test_client().post("/api/v1/integrations/asr-voice-recorder/upload",
                                   data={"secret": plain, "file": (io.BytesIO(b"voice"), "v.m4a")},
                                   content_type="multipart/form-data")
        assert r.status_code == 200, r.get_data(as_text=True)
        rid = r.get_json()["id"]
    assert _stored(rid) == ([world["pod"]], world["home"])


def test_a_deleted_tag_or_folder_is_no_default_any_more(world, tmp_path):
    plain, tid = _token(world, tags=("pod", "bedroom"), folder="home")
    with _client(world, session=True) as c:
        assert c.delete(f"/api/tags/{world['pod']}").status_code == 200
        assert c.delete(f"/api/folders/{world['home']}").status_code == 200
    with app.app_context():
        token = db.session.get(APIToken, tid)
        assert [t.id for t in token.default_tags] == [world["bedroom"]] and token.default_folder_id is None
        assert APITokenTag.query.filter_by(tag_id=world["pod"]).count() == 0
    with _client(world, session=True) as c:
        assert c.delete(f"/api/tokens/{tid}").status_code == 200
    with app.app_context():
        assert APITokenTag.query.filter_by(token_id=tid).count() == 0
        assert db.session.get(Tag, world["bedroom"]) is not None


# --- choosing the defaults ------------------------------------------------------

def test_create_and_change_the_defaults(world):
    with _client(world, session=True) as c:
        r = c.post("/api/tokens", json={"name": "pod", "scopes": ["upload"], "default_folder_id": world["home"],
                                        "default_tag_ids": [world["pod"], world["bedroom"], world["pod"]]})
        assert r.status_code == 201, r.get_data(as_text=True)
        made = r.get_json()
        assert [t["name"] for t in made["default_tags"]] == ["Pod", "Bedroom"]
        assert made["default_folder"] == {"id": world["home"], "name": "Home"}
        url = f"/api/tokens/{made['id']}"

        r = c.patch(url, json={"default_tag_ids": [world["bedroom"], world["quiet"], world["pod"]]})
        assert [t["name"] for t in r.get_json()["default_tags"]] == ["Bedroom", "Quiet", "Pod"]
        assert r.get_json()["default_folder"]["name"] == "Home", "a field that is not sent stays"
        r = c.patch(url, json={"name": "new name"})
        assert r.get_json()["name"] == "new name" and len(r.get_json()["default_tags"]) == 3
        r = c.patch(url, json={"default_tag_ids": [], "default_folder_id": None})
        assert r.get_json()["default_tags"] == [] and r.get_json()["default_folder"] is None
        assert r.get_json()["scopes"] == ["upload"]


@pytest.mark.parametrize("field, value, code", [
    ("default_tag_ids", "foreign", "token_default_tags_invalid"),
    ("default_tag_ids", [2 ** 31 - 5], "token_default_tags_invalid"),
    ("default_tag_ids", ["1"], "token_default_tags_invalid"),
    ("default_tag_ids", {"a": 1}, "token_default_tags_invalid"),
    ("default_tag_ids", [2 ** 70], "token_default_tags_invalid"),
    ("default_tag_ids", list(range(1, 23)), "token_default_tags_invalid"),
    ("default_tag_ids", "team", "token_defaults_share"),
    ("default_folder_id", "foreign_folder", "token_default_folder_invalid"),
    ("default_folder_id", True, "token_default_folder_invalid"),
    ("default_folder_id", [1], "token_default_folder_invalid"),
    ("default_folder_id", "team_folder", "token_defaults_share"),
])
def test_refused_defaults_change_nothing(world, field, value, code):
    if isinstance(value, str):
        value = [world[value]] if field == "default_tag_ids" else world[value]
    _, tid = _token(world, tags=("pod",), folder="home")
    with _client(world, session=True) as c:
        for r in (c.post("/api/tokens", json={"name": "refused", "scopes": ["upload"], field: value}),
                  c.patch(f"/api/tokens/{tid}", json={"name": "refused", field: value})):
            assert r.status_code == 400, r.get_data(as_text=True)
            assert r.get_json()["code"] == code and "{{" not in r.get_json()["error"]
    with app.app_context():
        tokens = APIToken.query.filter_by(user_id=world["me"]).all()
        assert [t.name for t in tokens] == ["pod"]
        assert [t.id for t in tokens[0].default_tags] == [world["pod"]]
        assert tokens[0].default_folder_id == world["home"]


def test_a_sharing_default_is_accepted_with_the_share_scope(world):
    with _client(world, session=True) as c:
        for scopes in (["upload", "share"], ["full"]):
            r = c.post("/api/tokens", json={"name": "t", "scopes": scopes, "default_tag_ids": [world["team"]],
                                            "default_folder_id": world["team_folder"]})
            assert r.status_code == 201, r.get_data(as_text=True)


def test_a_default_without_its_tag_is_skipped():
    rows = [MagicMock(tag="a tag"), MagicMock(tag=None)]
    assert APIToken.default_tags.fget(MagicMock(default_tag_rows=rows)) == ["a tag"]


def test_names_are_shown_only_to_a_token_that_can_read(world):
    with app.app_context():
        for scopes, named in ((["account"], False), (["account", "read"], True), (None, True)):
            plain, _ = _token(world, scopes=scopes, tags=("pod",), folder="home")
            r = app.test_client().get("/api/v1/tokens", headers={"Authorization": f"Bearer {plain}"})
            if r.status_code == 404:
                r = app.test_client().get("/api/tokens", headers={"Authorization": f"Bearer {plain}"})
            assert r.status_code == 200, r.get_data(as_text=True)
            for token in r.get_json()["tokens"]:
                assert token["default_folder"]["id"] == world["home"] and token["default_tags"][0]["id"] == world["pod"]
                assert ("name" in token["default_folder"]) is named and ("name" in token["default_tags"][0]) is named


def test_the_audit_log_says_that_the_defaults_were_set(world):
    with _client(world, session=True) as c, patch("src.services.audit.record_in_tx") as record:
        made = c.post("/api/tokens", json={"name": "a", "scopes": ["upload"], "default_tag_ids": [world["pod"]]})
        c.post("/api/tokens", json={"name": "b", "scopes": ["upload"]})
        c.patch(f"/api/tokens/{made.get_json()['id']}", json={"default_tag_ids": []})
        c.patch(f"/api/tokens/{made.get_json()['id']}", json={"name": "c"})
    said = [(call.args[0], call.kwargs["details"].get("upload_defaults")) for call in record.call_args_list]
    assert said == [("token.created", True), ("token.created", None), ("token.changed", True), ("token.changed", None)]


def test_every_name_of_a_long_list_is_answered(world, tmp_path):
    plain, _ = _token(world)
    fields = {f"tag_names[{i}]": f"no {i}" for i in range(120)}
    data, _ = _upload(tmp_path, plain, **fields, **{"tag_names[12345678]": "Pod"})
    assert len(data["ignored"]["tag_names"]) == 120 and _stored(data["id"])[0] == [world["pod"]]


def test_the_token_of_another_user_cannot_be_changed(world):
    _, tid = _token(world, tags=("pod",))
    with app.app_context():
        r = login_client(app, world["other"], client_class=LoginClient).patch(f"/api/tokens/{tid}", json={"default_tag_ids": []})
        assert r.status_code == 404


def test_an_sso_access_token_has_no_defaults():
    from src.services.upload_labels import NO_DEFAULTS, defaults_of
    assert defaults_of(MagicMock(is_sso=True), None) is NO_DEFAULTS
    assert defaults_of(None, None) is NO_DEFAULTS
