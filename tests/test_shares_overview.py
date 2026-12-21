"""Shared Transcripts list (#416).

The list showed public links only; it predates internal sharing. The
overview has what the user shared (public links, and recordings shared with
people and groups, grouped by recording) and what was shared with them. A
group share follows its tag and is not revoked from the list.

SHARED-DB: users, shares, tags and recordings are removed afterwards.
"""

import json
import os
import secrets
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import InternalShare, Recording, Share, Tag, User
import src.api.shares as shares_api
from tests.support import login_clearing as _login

app.config["WTF_CSRF_ENABLED"] = False


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(shares_api, "ENABLE_INTERNAL_SHARING", True)
    monkeypatch.setattr(sys.modules["src.app"], "ENABLE_INTERNAL_SHARING", True)
    monkeypatch.setattr(shares_api, "SHOW_USERNAMES_IN_UI", True)
    with app.app_context():
        s = secrets.token_hex(4)
        me = User(username=f"me_{s}", email=f"me_{s}@local.test", password="x")
        ana = User(username=f"ana_{s}", email=f"ana_{s}@local.test", password="x")
        bo = User(username=f"bo_{s}", email=f"bo_{s}@local.test", password="x")
        db.session.add_all([me, ana, bo])
        db.session.commit()
        mine = Recording(user_id=me.id, title="Budget review", status="COMPLETED", original_filename="a.mp3")
        theirs = Recording(user_id=ana.id, title="Ana's call", status="COMPLETED", original_filename="b.mp3")
        db.session.add_all([mine, theirs])
        db.session.commit()
        tag = Tag(name=f"team_{s}", user_id=me.id)
        db.session.add(tag)
        db.session.commit()
        db.session.add_all([
            InternalShare(recording_id=mine.id, owner_id=me.id, shared_with_user_id=ana.id,
                          can_edit=True, can_reshare=True),
            InternalShare(recording_id=mine.id, owner_id=me.id, shared_with_user_id=bo.id,
                          source_type="group_tag", source_tag_id=tag.id),
            InternalShare(recording_id=theirs.id, owner_id=ana.id, shared_with_user_id=me.id),
            Share(recording_id=mine.id, user_id=me.id, share_summary=True, share_notes=False),
        ])
        db.session.commit()
        ids = dict(me=me.id, ana=ana.id, bo=bo.id, mine=mine.id, theirs=theirs.id, tag=tag.id)
        yield ids
        db.session.rollback()
        InternalShare.query.filter(InternalShare.recording_id.in_([ids["mine"], ids["theirs"]])).delete(synchronize_session=False)
        Share.query.filter_by(user_id=ids["me"]).delete()
        Recording.query.filter(Recording.id.in_([ids["mine"], ids["theirs"]])).delete(synchronize_session=False)
        Tag.query.filter_by(id=ids["tag"]).delete()
        User.query.filter(User.id.in_([ids["me"], ids["ana"], ids["bo"]])).delete(synchronize_session=False)
        db.session.commit()


def _overview(uid):
    client = app.test_client()
    with app.app_context():
        _login(client, db.session.get(User, uid))
    resp = client.get("/api/shares/overview")
    assert resp.status_code == 200
    return resp.get_json(), client


def test_the_list_has_public_links_internal_shares_and_shared_with_me(world):
    body, _ = _overview(world["me"])
    assert body["internal_sharing_enabled"] is True
    assert [link["recording_id"] for link in body["public_links"]] == [world["mine"]]
    [entry] = body["shared_by_me"]
    assert entry["recording_title"] == "Budget review"
    people = {p["user_id"]: p for p in entry["recipients"]}
    assert people[world["ana"]]["can_edit"] is True and people[world["ana"]]["revocable"] is True
    assert people[world["bo"]]["source"]["type"] == "group_tag" and people[world["bo"]]["revocable"] is False
    assert people[world["bo"]]["source"]["name"].startswith("team_")
    [received] = body["shared_with_me"]
    assert received["recording_id"] == world["theirs"] and received["owner_username"].startswith("ana_")


def test_a_recipient_sees_it_under_shared_with_me(world):
    body, _ = _overview(world["ana"])
    assert [r["recording_id"] for r in body["shared_with_me"]] == [world["mine"]]
    assert [e["recording_id"] for e in body["shared_by_me"]] == [world["theirs"]]


def test_revoking_from_the_list_removes_the_person(world):
    body, client = _overview(world["me"])
    share_id = next(p["share_id"] for p in body["shared_by_me"][0]["recipients"] if p["user_id"] == world["ana"])
    assert client.delete(f"/api/internal-shares/{share_id}").status_code == 200
    body = client.get("/api/shares/overview").get_json()
    assert [p["user_id"] for p in body["shared_by_me"][0]["recipients"]] == [world["bo"]]


def test_without_internal_sharing_only_public_links(world, monkeypatch):
    monkeypatch.setattr(shares_api, "ENABLE_INTERNAL_SHARING", False)
    body, _ = _overview(world["me"])
    assert body["internal_sharing_enabled"] is False
    assert body["shared_by_me"] == [] and body["shared_with_me"] == []
    assert len(body["public_links"]) == 1


def test_owner_names_follow_the_username_setting(world, monkeypatch):
    monkeypatch.setattr(shares_api, "SHOW_USERNAMES_IN_UI", False)
    body, _ = _overview(world["me"])
    assert body["shared_with_me"][0]["owner_username"] is None


# The recording detail and the main recording list gave the owner's username
# of a shared recording whatever the setting said; they follow it now, like
# the shared-with-me list above.

def _shared_views(world, monkeypatch, show):
    """The shared recording as the detail and the main list return it to me."""
    import src.api.recordings as recordings_api
    import src.app as app_module
    for module in (recordings_api, app_module):
        monkeypatch.setattr(module, "ENABLE_INTERNAL_SHARING", True)
    monkeypatch.setattr(recordings_api, "SHOW_USERNAMES_IN_UI", show)
    client = app.test_client()
    with app.app_context():
        _login(client, db.session.get(User, world["me"]))
    detail = client.get(f"/api/recordings/{world['theirs']}")
    assert detail.status_code == 200, detail.get_json()
    listing = client.get("/api/recordings", query_string={"shared": "true", "per_page": 100})
    assert listing.status_code == 200
    [row] = [r for r in listing.get_json()["recordings"] if r["id"] == world["theirs"]]
    return detail, row


def test_the_detail_and_the_list_hide_the_owner_name_with_usernames_hidden(world, monkeypatch):
    detail, row = _shared_views(world, monkeypatch, show=False)
    for view in (detail.get_json(), row):
        assert view["is_shared"] is True and view["is_owner"] is False
        assert view["owner_username"] is None
        assert view["share_info"]["owner_username"] is None
        assert view["share_info"]["can_edit"] is False
    with app.app_context():
        owner_name = db.session.get(User, world["ana"]).username
    assert owner_name not in detail.get_data(as_text=True)


def test_the_detail_and_the_list_give_the_owner_name_with_usernames_shown(world, monkeypatch):
    detail, row = _shared_views(world, monkeypatch, show=True)
    for view in (detail.get_json(), row):
        assert view["owner_username"].startswith("ana_")
        assert view["share_info"]["owner_username"].startswith("ana_")


def _username_setting(monkeypatch, show):
    import src.models.sharing as sharing_module
    monkeypatch.setattr(shares_api, "SHOW_USERNAMES_IN_UI", show)
    monkeypatch.setattr(sharing_module, "SHOW_USERNAMES_IN_UI", show)


def _names_for(world):
    with app.app_context():
        return {key: db.session.get(User, uid).username for key, uid in world.items()
                if key in ("me", "ana", "bo", "cy", "dee")}


def _logged_in(uid):
    from flask import g
    client = app.test_client()
    with app.app_context():
        _login(client, db.session.get(User, uid))
    # The world fixture keeps an app context open, so Flask-Login's cached
    # user on g would otherwise carry over to the next client in this test.
    g.pop("_login_user", None)
    return client


@pytest.fixture
def more_people(world):
    """Two accounts nobody has shared with yet, for the answers to a new share."""
    from src.models import SharedRecordingState
    s = secrets.token_hex(4)
    cy = User(username=f"cy_{s}", email=f"cy_{s}@local.test", password="x")
    dee = User(username=f"dee_{s}", email=f"dee_{s}@local.test", password="x")
    db.session.add_all([cy, dee])
    db.session.commit()
    ids = dict(world, cy=cy.id, dee=dee.id)
    yield ids
    db.session.rollback()
    recordings = [ids["mine"], ids["theirs"]]
    InternalShare.query.filter(InternalShare.recording_id.in_(recordings)).delete(synchronize_session=False)
    SharedRecordingState.query.filter(
        SharedRecordingState.recording_id.in_(recordings)).delete(synchronize_session=False)
    User.query.filter(User.id.in_([ids["cy"], ids["dee"]])).delete(synchronize_session=False)
    db.session.commit()


# With usernames hidden, the owner of a recording still sees who it is shared
# with, and a person who shared it onward sees the people they added. Apart
# from that nobody gets a name: not the owner's and not another recipient's
# (#864).

def test_shares_internal_names_the_recipients_to_the_owner_with_usernames_hidden(world, monkeypatch):
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    resp = _logged_in(world["me"]).get(f"/api/recordings/{world['mine']}/shares-internal")
    assert resp.status_code == 200, resp.get_json()
    entries = {entry["user_id"]: entry for entry in resp.get_json()["shares"]}
    assert set(entries) == {world["me"], world["ana"], world["bo"]}
    assert entries[world["ana"]]["username"] == names["ana"]
    assert entries[world["bo"]]["username"] == names["bo"]
    own = entries[world["me"]]
    assert own["is_owner"] is True
    assert own["username"] == names["me"] and own["owner_username"] == names["me"]
    # Who granted a share follows the setting alone, as it did before
    assert entries[world["ana"]]["owner_username"] is None
    assert entries[world["bo"]]["owner_username"] is None


def test_shares_internal_gives_a_resharer_no_names_with_usernames_hidden(world, monkeypatch):
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    resp = _logged_in(world["ana"]).get(f"/api/recordings/{world['mine']}/shares-internal")
    assert resp.status_code == 200, resp.get_json()
    entries = resp.get_json()["shares"]
    assert {entry["user_id"] for entry in entries} == {world["me"], world["ana"], world["bo"]}
    assert all(entry["owner_username"] is None and entry["username"] is None for entry in entries)
    text = resp.get_data(as_text=True)
    for name in names.values():
        assert name not in text


def test_shares_internal_shows_usernames_when_enabled(world, monkeypatch):
    _username_setting(monkeypatch, True)
    names = _names_for(world)
    for viewer in (world["me"], world["ana"]):
        resp = _logged_in(viewer).get(f"/api/recordings/{world['mine']}/shares-internal")
        assert resp.status_code == 200, resp.get_json()
        entries = {entry["user_id"]: entry for entry in resp.get_json()["shares"]}
        assert entries[world["me"]]["owner_username"] == names["me"]
        assert entries[world["me"]]["username"] == names["me"]
        assert entries[world["ana"]]["owner_username"] == names["me"]
        assert entries[world["ana"]]["username"] == names["ana"]
        assert entries[world["bo"]]["username"] == names["bo"]


def test_overview_names_the_recipients_to_the_owner_with_usernames_hidden(world, monkeypatch):
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    body, _ = _overview(world["me"])
    recipients = {p["user_id"]: p for p in body["shared_by_me"][0]["recipients"]}
    assert set(recipients) == {world["ana"], world["bo"]}
    assert recipients[world["ana"]]["username"] == names["ana"]
    assert recipients[world["bo"]]["username"] == names["bo"]
    # The owner of a recording shared with me stays hidden
    assert body["shared_with_me"][0]["owner_username"] is None


def test_overview_names_to_a_resharer_only_the_people_they_added_with_usernames_hidden(more_people, monkeypatch):
    world = more_people
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    client = _logged_in(world["ana"])
    made = client.post(f"/api/recordings/{world['mine']}/share-internal", json={"identifier": names["cy"]})
    assert made.status_code == 201, made.get_json()
    body = client.get("/api/shares/overview").get_json()
    by_recording = {entry["recording_id"]: entry for entry in body["shared_by_me"]}
    # A recording of somebody else that ana shared onward: she sees the person she added
    assert [(p["user_id"], p["username"]) for p in by_recording[world["mine"]]["recipients"]] == [
        (world["cy"], names["cy"])]
    # Her own recording: she sees who it is shared with
    assert [(p["user_id"], p["username"]) for p in by_recording[world["theirs"]]["recipients"]] == [
        (world["me"], names["me"])]
    assert [s["owner_username"] for s in body["shared_with_me"]] == [None]
    text = json.dumps(body)
    for key in ("ana", "bo"):
        assert names[key] not in text


def test_overview_shows_recipient_and_owner_usernames_when_enabled(world, monkeypatch):
    _username_setting(monkeypatch, True)
    names = _names_for(world)
    body, _ = _overview(world["me"])
    recipients = {p["user_id"]: p for p in body["shared_by_me"][0]["recipients"]}
    assert recipients[world["ana"]]["username"] == names["ana"]
    assert recipients[world["bo"]]["username"] == names["bo"]
    assert body["shared_with_me"][0]["owner_username"] == names["ana"]
    body = _logged_in(world["ana"]).get("/api/shares/overview").get_json()
    assert body["shared_with_me"][0]["owner_username"] == names["me"]
    assert body["shared_by_me"][0]["recipients"][0]["username"] == names["me"]


def test_internal_share_to_dict_names_the_recipient_only_when_asked(world, monkeypatch):
    names = _names_for(world)
    _username_setting(monkeypatch, False)
    with app.app_context():
        share = InternalShare.query.filter_by(
            recording_id=world["mine"], shared_with_user_id=world["ana"]).one()
        hidden = share.to_dict()
        assert hidden["owner_id"] == world["me"] and hidden["user_id"] == world["ana"]
        assert hidden["owner_username"] is None and hidden["username"] is None
        for_owner = share.to_dict(recipient_named=True)
        assert for_owner["owner_username"] is None and for_owner["username"] == names["ana"]
    _username_setting(monkeypatch, True)
    with app.app_context():
        share = InternalShare.query.filter_by(
            recording_id=world["mine"], shared_with_user_id=world["ana"]).one()
        shown = share.to_dict()
        assert shown["owner_username"] == names["me"] and shown["username"] == names["ana"]


def test_update_answer_names_the_recipient_to_the_owner_with_usernames_hidden(world, monkeypatch):
    _username_setting(monkeypatch, True)
    body, client = _overview(world["me"])
    share_id = next(p["share_id"] for p in body["shared_by_me"][0]["recipients"] if p["user_id"] == world["ana"])
    names = _names_for(world)
    _username_setting(monkeypatch, False)
    for payload in ({"can_edit": False}, {"can_edit": False}):  # a change, then a request that changes nothing
        resp = client.patch(f"/api/internal-shares/{share_id}", json=payload)
        assert resp.status_code == 200, resp.get_json()
        share = resp.get_json()["share"]
        assert share["id"] == share_id and share["can_edit"] is False
        assert share["username"] == names["ana"] and share["owner_username"] is None
    _username_setting(monkeypatch, True)
    resp = client.patch(f"/api/internal-shares/{share_id}", json={"can_edit": True})
    assert resp.status_code == 200, resp.get_json()
    share = resp.get_json()["share"]
    assert share["owner_username"] == names["me"] and share["username"] == names["ana"]


def test_create_answers_name_the_recipient_to_the_owner_with_usernames_hidden(more_people, monkeypatch):
    world = more_people
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    client = _logged_in(world["me"])
    made = client.post(f"/api/recordings/{world['mine']}/share-internal", json={"identifier": names["cy"]})
    assert made.status_code == 201, made.get_json()
    share = made.get_json()["share"]
    assert share["user_id"] == world["cy"] and share["username"] == names["cy"]
    assert share["owner_username"] is None
    many = client.post(f"/api/recordings/{world['mine']}/share-internal",
                       json={"identifiers": [names["cy"], names["dee"]]})
    assert many.status_code == 200, many.get_json()
    rows = {row["identifier"]: row for row in many.get_json()["results"]}
    assert rows[names["cy"]]["status"] == "already_shared" and "share" not in rows[names["cy"]]
    assert rows[names["dee"]]["status"] == "shared"
    assert rows[names["dee"]]["share"]["username"] == names["dee"]
    assert rows[names["dee"]]["share"]["owner_username"] is None


def test_create_and_update_answers_name_to_a_resharer_only_the_people_they_added(more_people, monkeypatch):
    world = more_people
    _username_setting(monkeypatch, False)
    names = _names_for(world)
    client = _logged_in(world["ana"])
    made = client.post(f"/api/recordings/{world['mine']}/share-internal",
                       json={"identifier": names["cy"], "can_edit": True})
    assert made.status_code == 201, made.get_json()
    share = made.get_json()["share"]
    assert share["user_id"] == world["cy"]
    assert share["username"] == names["cy"] and share["owner_username"] is None
    many = client.post(f"/api/recordings/{world['mine']}/share-internal",
                       json={"identifiers": [names["dee"]]})
    assert many.status_code == 200, many.get_json()
    [row] = many.get_json()["results"]
    assert row["status"] == "shared" and row["user_id"] == world["dee"]
    assert row["share"]["username"] == names["dee"] and row["share"]["owner_username"] is None
    changed = client.patch(f"/api/internal-shares/{share['id']}", json={"can_edit": False})
    assert changed.status_code == 200, changed.get_json()
    answer = changed.get_json()["share"]
    assert answer["can_edit"] is False
    assert answer["username"] == names["cy"] and answer["owner_username"] is None
    # Each answer names the person ana added and no other account.
    for resp, added in ((made, ("cy",)), (many, ("dee",)), (changed, ("cy",))):
        text = resp.get_data(as_text=True)
        for key, name in names.items():
            assert (name in text) is (key in added), (key, text)
    # The list of the recording names to ana the two people she added, and
    # neither the owner nor the person the owner added.
    listed = client.get(f"/api/recordings/{world['mine']}/shares-internal")
    assert listed.status_code == 200, listed.get_json()
    entries = {entry["user_id"]: entry for entry in listed.get_json()["shares"]}
    assert entries[world["cy"]]["username"] == names["cy"]
    assert entries[world["dee"]]["username"] == names["dee"]
    assert entries[world["bo"]]["username"] is None
    assert entries[world["me"]]["username"] is None
    assert all(entry["owner_username"] is None for entry in entries.values())
    # The owner still sees everybody the recording is shared with
    owner_view = _logged_in(world["me"]).get(f"/api/recordings/{world['mine']}/shares-internal")
    seen = {entry["user_id"]: entry["username"] for entry in owner_view.get_json()["shares"]}
    assert seen[world["cy"]] == names["cy"] and seen[world["dee"]] == names["dee"]
    # Another recipient sees no name of the people ana added
    other = _logged_in(world["cy"]).get("/api/shares/overview").get_json()
    assert names["dee"] not in json.dumps(other) and names["ana"] not in json.dumps(other)


def test_create_and_update_answers_name_everybody_with_usernames_shown(more_people, monkeypatch):
    world = more_people
    _username_setting(monkeypatch, True)
    names = _names_for(world)
    client = _logged_in(world["ana"])
    made = client.post(f"/api/recordings/{world['mine']}/share-internal", json={"identifier": names["cy"]})
    assert made.status_code == 201, made.get_json()
    share = made.get_json()["share"]
    assert share["username"] == names["cy"] and share["owner_username"] == names["ana"]
    many = client.post(f"/api/recordings/{world['mine']}/share-internal", json={"identifiers": [names["dee"]]})
    [row] = many.get_json()["results"]
    assert row["share"]["username"] == names["dee"] and row["share"]["owner_username"] == names["ana"]
    changed = client.patch(f"/api/internal-shares/{share['id']}", json={"can_reshare": True})
    assert changed.status_code == 200, changed.get_json()
    assert changed.get_json()["share"]["username"] == names["cy"]
    assert changed.get_json()["share"]["owner_username"] == names["ana"]
