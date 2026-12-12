"""Refusals and stored values of the tag routes (src/api/tags.py).

Covered here, through the routes and on rows:
who may create, edit, delete and list a personal tag and a group tag, the
name clashes on create and rename, the templates of another user, the
values a tag update stores (colour, prompts, defaults, retention), the
protection that retention -1 gives only while automatic deletion is on, the
watch folder that cannot be created, the refusals of a watch folder, and the
group tag routes while internal sharing is off or the group is unknown.

Other files cover the watch folders (test_auto_process_tags.py), the shares a
group change makes (test_tag_regroup_shares.py), the field checks
(test_processing_fields.py) and the name length (test_tag_name_length.py).

SHARED-DB: users, the group, memberships, tags and templates made here are
removed afterwards.
"""

import uuid
from contextlib import ExitStack
from functools import partial
from unittest.mock import patch

import pytest

import src.api.tags as tags_module
from src.app import app, db
from src.models import ExportTemplate, Group, GroupMembership, NamingTemplate, Tag, User

from tests.support import LoginClient, login_client

app.config["WTF_CSRF_ENABLED"] = False

_client = partial(login_client, app, client_class=LoginClient)
GONE = 2_000_000_000


@pytest.fixture
def pin():
    """pin(name, value): give a hot-applied setting of the tag routes a value for one test.

    mock.patch removes the name from the module afterwards. monkeypatch would
    put the previous value back as an ordinary attribute, which hides the
    saved setting from every later test.
    """
    with ExitStack() as stack:
        yield lambda name, value: stack.enter_context(patch.object(tags_module, name, value))


@pytest.fixture
def cast(pin):
    """A group with an admin and a member, an outsider, and makers of tags and templates."""
    pin("ENABLE_INTERNAL_SHARING", True)
    with app.app_context():
        users = []
        for _ in range(3):
            s = uuid.uuid4().hex[:8]
            u = User(username=f"tgp_{s}", email=f"tgp_{s}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            users.append(u)
        admin, member, outsider = users
        ids = [u.id for u in users]
        group = Group(name=f"tgp_{uuid.uuid4().hex[:8]}")
        db.session.add(group)
        db.session.commit()
        db.session.add_all([GroupMembership(user_id=admin.id, group_id=group.id, role="admin"),
                            GroupMembership(user_id=member.id, group_id=group.id, role="member")])
        db.session.commit()

        def tag(owner, group_id=None, **fields):
            fields.setdefault("name", f"tag_{uuid.uuid4().hex[:8]}")
            t = Tag(user_id=owner.id, group_id=group_id, **fields)
            db.session.add(t)
            db.session.commit()
            return t

        def template(model, owner):
            t = model(user_id=owner.id, name=f"tpl_{uuid.uuid4().hex[:8]}", template="{{title}}")
            db.session.add(t)
            db.session.commit()
            return t

        yield dict(admin=admin, member=member, outsider=outsider, group=group, tag=tag, template=template)

        db.session.rollback()
        Tag.query.filter((Tag.user_id.in_(ids)) | (Tag.group_id == group.id)).delete(synchronize_session=False)
        NamingTemplate.query.filter(NamingTemplate.user_id.in_(ids)).delete(synchronize_session=False)
        ExportTemplate.query.filter(ExportTemplate.user_id.in_(ids)).delete(synchronize_session=False)
        GroupMembership.query.filter_by(group_id=group.id).delete()
        db.session.delete(group)
        User.query.filter(User.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()


def refused(resp):
    return resp.status_code, (resp.get_json() or {}).get("code")


def stored(tag_id):
    db.session.expire_all()
    return db.session.get(Tag, tag_id)


def tags_named(name):
    db.session.expire_all()
    return Tag.query.filter_by(name=name).count()


# --------------------------------------------------------------------------- #
# Who may create, edit, delete and list
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("who", ["member", "outsider"])
@pytest.mark.parametrize("route", ["/api/tags", "/api/groups/{group}/tags"])
def test_only_a_group_admin_creates_a_group_tag(cast, who, route):
    name = f"new_{uuid.uuid4().hex[:8]}"
    resp = _client(cast[who]).post(route.format(group=cast["group"].id),
                                   json={"name": name, "group_id": cast["group"].id})
    assert refused(resp) == (403, "group_tag_create_admin_only")
    assert tags_named(name) == 0


def test_a_group_admin_creates_a_group_tag_through_the_tag_route(cast):
    name = f"new_{uuid.uuid4().hex[:8]}"
    resp = _client(cast["admin"]).post("/api/tags", json={"name": name, "group_id": cast["group"].id})
    assert resp.status_code == 201
    body = resp.get_json()
    assert (body["group_id"], body["is_group_tag"], body["group_name"]) == (cast["group"].id, True, cast["group"].name)
    assert stored(body["id"]).group_id == cast["group"].id


@pytest.mark.parametrize("who,code", [("member", "group_tag_edit_admin_only"), ("outsider", "group_tag_edit_admin_only")])
def test_only_a_group_admin_edits_a_group_tag(cast, who, code):
    tag = cast["tag"](cast["admin"], cast["group"].id, name="kept name")
    resp = _client(cast[who]).put(f"/api/tags/{tag.id}", json={"name": "changed"})
    assert refused(resp) == (403, code)
    assert stored(tag.id).name == "kept name"


def test_a_personal_tag_is_edited_by_its_owner_only(cast):
    tag = cast["tag"](cast["admin"], name="kept name")
    resp = _client(cast["outsider"]).put(f"/api/tags/{tag.id}", json={"name": "changed"})
    assert refused(resp) == (403, "tag_edit_denied")
    assert stored(tag.id).name == "kept name"


@pytest.mark.parametrize("group_tag,who,code", [
    (True, "member", "group_tag_delete_admin_only"),
    (True, "outsider", "group_tag_delete_admin_only"),
    (False, "outsider", "tag_delete_denied"),
])
def test_a_tag_is_deleted_only_by_its_owner_or_a_group_admin(cast, group_tag, who, code):
    tag = cast["tag"](cast["admin"], cast["group"].id if group_tag else None)
    resp = _client(cast[who]).delete(f"/api/tags/{tag.id}")
    assert refused(resp) == (403, code)
    assert stored(tag.id) is not None


@pytest.mark.parametrize("method", ["put", "delete"])
def test_a_tag_that_does_not_exist_is_reported_as_not_found(cast, method):
    resp = getattr(_client(cast["admin"]), method)(f"/api/tags/{GONE}", json={"name": "x"})
    assert refused(resp) == (404, "tag_not_found")


def test_the_tags_of_a_group_are_listed_for_its_members_only(cast):
    tag = cast["tag"](cast["admin"], cast["group"].id)
    url = f"/api/groups/{cast['group'].id}/tags"

    assert refused(_client(cast["outsider"]).get(url)) == (403, "group_tags_members_only")
    listed = _client(cast["member"]).get(url)
    assert listed.status_code == 200
    assert [t["id"] for t in listed.get_json()["tags"]] == [tag.id]


@pytest.mark.parametrize("method", ["get", "post"])
def test_the_group_tag_routes_report_an_unknown_group(cast, method):
    resp = getattr(_client(cast["admin"]), method)(f"/api/groups/{GONE}/tags", json={"name": "x"})
    assert refused(resp) == (404, "group_not_found")


def test_no_group_tag_is_created_while_internal_sharing_is_off(cast, pin):
    pin("ENABLE_INTERNAL_SHARING", False)
    name = f"new_{uuid.uuid4().hex[:8]}"
    resp = _client(cast["admin"]).post(f"/api/groups/{cast['group'].id}/tags", json={"name": name})
    assert refused(resp) == (403, "group_tags_require_internal_sharing")
    assert tags_named(name) == 0


# --------------------------------------------------------------------------- #
# Name clashes
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("group_tag,route,code", [
    (False, "/api/tags", "tag_name_exists"),
    (True, "/api/tags", "group_tag_name_exists_for_group"),
    (True, "/api/groups/{group}/tags", "group_tag_name_exists"),
])
def test_a_second_tag_of_the_same_name_is_refused(cast, group_tag, route, code):
    group_id = cast["group"].id if group_tag else None
    first = cast["tag"](cast["admin"], group_id)
    resp = _client(cast["admin"]).post(route.format(group=cast["group"].id),
                                       json={"name": first.name, "group_id": group_id})
    assert refused(resp) == (400, code)
    assert tags_named(first.name) == 1


def test_a_personal_tag_may_have_the_name_of_another_users_tag(cast):
    others = cast["tag"](cast["outsider"])
    assert _client(cast["admin"]).post("/api/tags", json={"name": others.name}).status_code == 201
    assert tags_named(others.name) == 2


@pytest.mark.parametrize("route", ["create_personal", "create_group", "create_in_group", "rename_group"])
def test_a_name_the_user_holds_in_the_other_scope_is_refused_as_a_name_clash(cast, route):
    """The table allows one tag of a name per creator, personal and group tags together."""
    group_id = cast["group"].id
    client = _client(cast["admin"])
    if route == "create_personal":
        name = cast["tag"](cast["admin"], group_id).name
        resp = client.post("/api/tags", json={"name": name})
    else:
        name = cast["tag"](cast["admin"]).name
        if route == "create_group":
            resp = client.post("/api/tags", json={"name": name, "group_id": group_id})
        elif route == "create_in_group":
            resp = client.post(f"/api/groups/{group_id}/tags", json={"name": name})
        else:
            other = cast["tag"](cast["admin"], group_id, name="kept name")
            other_id = other.id
            resp = client.put(f"/api/tags/{other_id}", json={"name": name})
    assert refused(resp) == (400, "tag_name_exists")
    assert tags_named(name) == 1
    if route == "rename_group":
        assert stored(other_id).name == "kept name"


@pytest.mark.parametrize("group_tag", [False, True])
def test_a_tag_is_not_renamed_to_the_name_of_another_tag_of_the_same_scope(cast, group_tag):
    group_id = cast["group"].id if group_tag else None
    first, second = cast["tag"](cast["admin"], group_id), cast["tag"](cast["admin"], group_id)
    original = second.name
    client = _client(cast["admin"])

    assert refused(client.put(f"/api/tags/{second.id}", json={"name": first.name})) == (400, "tag_rename_conflict")
    assert stored(second.id).name == original
    # Its own name is no clash
    assert client.put(f"/api/tags/{second.id}", json={"name": original, "color": "#112233"}).status_code == 200
    assert stored(second.id).color == "#112233"


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("field,model,code", [
    ("naming_template_id", NamingTemplate, "naming_template_not_found"),
    ("export_template_id", ExportTemplate, "export_template_not_found"),
])
@pytest.mark.parametrize("route", ["create", "create_in_group", "update"])
def test_a_tag_takes_only_a_template_of_the_user(cast, field, model, code, route):
    own, foreign = cast["template"](model, cast["admin"]), cast["template"](model, cast["outsider"])
    client = _client(cast["admin"])
    existing = cast["tag"](cast["admin"])

    def send(template_id):
        name = f"new_{uuid.uuid4().hex[:8]}"
        if route == "create":
            return name, client.post("/api/tags", json={"name": name, field: template_id})
        if route == "create_in_group":
            return name, client.post(f"/api/groups/{cast['group'].id}/tags", json={"name": name, field: template_id})
        return None, client.put(f"/api/tags/{existing.id}", json={field: template_id})

    name, resp = send(foreign.id)
    assert refused(resp) == (404, code)
    if name:
        assert tags_named(name) == 0
    else:
        assert getattr(stored(existing.id), field) is None

    name, resp = send(own.id)
    assert resp.status_code in (200, 201)
    assert resp.get_json()[field] == own.id
    assert resp.get_json()[field.replace("_id", "_name")] == own.name
    assert getattr(stored(resp.get_json()["id"]), field) == own.id


@pytest.mark.parametrize("field,model", [("naming_template_id", NamingTemplate), ("export_template_id", ExportTemplate)])
def test_a_tag_update_removes_the_template_when_none_is_sent(cast, field, model):
    template = cast["template"](model, cast["admin"])
    tag = cast["tag"](cast["admin"], **{field: template.id})
    resp = _client(cast["admin"]).put(f"/api/tags/{tag.id}", json={field: None})
    assert resp.status_code == 200
    assert getattr(stored(tag.id), field) is None


# --------------------------------------------------------------------------- #
# Stored values of an update
# --------------------------------------------------------------------------- #

def test_a_tag_update_stores_the_colour_prompts_and_defaults(cast):
    tag = cast["tag"](cast["admin"])
    sent = dict(color="#a1b2c3", custom_prompt="Summarise the decisions.", title_prompt="Name the client.",
                default_language="de", default_min_speakers=2, default_max_speakers=5,
                default_hotwords="Speakr, Ambrose", default_initial_prompt="A budget meeting.",
                default_transcription_model="whisper-large")
    resp = _client(cast["admin"]).put(f"/api/tags/{tag.id}", json=sent)
    assert resp.status_code == 200
    row = stored(tag.id)
    assert {k: getattr(row, k) for k in sent} == sent
    assert {k: resp.get_json()[k] for k in sent} == sent


def test_a_tag_update_clears_the_values_sent_empty_and_resets_a_missing_colour(cast):
    tag = cast["tag"](cast["admin"], color="#a1b2c3", title_prompt="Name the client.",
                      default_hotwords="Speakr", default_initial_prompt="A budget meeting.",
                      default_transcription_model="whisper-large", custom_prompt="kept")
    resp = _client(cast["admin"]).put(f"/api/tags/{tag.id}", json=dict(
        color=None, title_prompt="", default_hotwords="", default_initial_prompt="", default_transcription_model=""))
    assert resp.status_code == 200
    row = stored(tag.id)
    assert (row.title_prompt, row.default_hotwords, row.default_initial_prompt,
            row.default_transcription_model) == (None, None, None, None)
    assert row.color == "#3B82F6"
    assert row.custom_prompt == "kept"


@pytest.mark.parametrize("deletion_on,sent,expected", [
    (True, -1, (True, -1)),       # kept forever
    (False, -1, (False, 30)),     # nothing to protect from: the tag is left as it was
    (True, 90, (False, 90)),
    (True, None, (False, None)),  # back to the global period
    (True, 0, (False, None)),
])
def test_a_tag_update_stores_the_retention_period_and_the_protection(cast, pin, deletion_on, sent, expected):
    pin("ENABLE_AUTO_DELETION", deletion_on)
    tag = cast["tag"](cast["admin"], retention_days=30, protect_from_deletion=False)
    if sent != -1:
        tag.protect_from_deletion = True
        db.session.commit()
    resp = _client(cast["admin"]).put(f"/api/tags/{tag.id}", json={"retention_days": sent})
    assert resp.status_code == 200
    row = stored(tag.id)
    assert (row.protect_from_deletion, row.retention_days) == expected


@pytest.mark.parametrize("deletion_on", [True, False])
def test_a_new_tag_with_retention_minus_one_is_protected_only_while_automatic_deletion_is_on(cast, pin, deletion_on):
    pin("ENABLE_AUTO_DELETION", deletion_on)
    resp = _client(cast["admin"]).post("/api/tags", json={"name": f"new_{uuid.uuid4().hex[:8]}",
                                                          "retention_days": -1})
    assert resp.status_code == 201
    assert stored(resp.get_json()["id"]).protect_from_deletion is deletion_on


def test_a_new_tag_with_a_retention_period_is_not_protected(cast, pin):
    pin("ENABLE_AUTO_DELETION", True)
    resp = _client(cast["admin"]).post("/api/tags", json={"name": f"new_{uuid.uuid4().hex[:8]}",
                                                          "retention_days": 30})
    row = stored(resp.get_json()["id"])
    assert (row.protect_from_deletion, row.retention_days) == (False, 30)


# --------------------------------------------------------------------------- #
# Watch folders
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("processing_on,group_tag,code", [
    (False, False, "auto_processing_disabled"),
    (True, True, "watch_folder_group_tag_unsupported"),
])
def test_a_watch_folder_is_refused_on_update_while_the_feature_is_off_and_for_a_group_tag(
        cast, monkeypatch, tmp_path, processing_on, group_tag, code):
    monkeypatch.setattr(tags_module, "ENABLE_AUTO_PROCESSING", processing_on)
    monkeypatch.setenv("AUTO_PROCESS_WATCH_DIR", str(tmp_path))
    tag = cast["tag"](cast["admin"], cast["group"].id if group_tag else None)
    resp = _client(cast["admin"]).put(f"/api/tags/{tag.id}", json={"is_auto_process": True})
    assert refused(resp) == (400, code)
    row = stored(tag.id)
    assert (bool(row.is_auto_process), row.auto_process_folder_name) == (False, None)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("route", ["create", "update"])
def test_a_watch_folder_that_cannot_be_created_is_reported_with_the_saved_tag(cast, monkeypatch, tmp_path, route):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setattr(tags_module, "ENABLE_AUTO_PROCESSING", True)
    monkeypatch.setenv("AUTO_PROCESS_WATCH_DIR", str(blocker))
    monkeypatch.setenv("AUTO_PROCESS_MODE", "admin_only")
    client = _client(cast["admin"])
    if route == "create":
        resp = client.post("/api/tags", json={"name": f"Inbox {uuid.uuid4().hex[:6]}", "is_auto_process": True})
        assert resp.status_code == 201
    else:
        tag = cast["tag"](cast["admin"])
        resp = client.put(f"/api/tags/{tag.id}", json={"is_auto_process": True})
        assert resp.status_code == 200
    body = resp.get_json()
    assert body["auto_process_folder_warning"].startswith("Could not create watch folder: ")
    assert "auto_process_folder_path" not in body
    assert stored(body["id"]).is_auto_process is True
