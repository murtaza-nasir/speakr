"""What a change made by one person does to the recordings of others.

A tag, a folder or a group belongs to several people. The person who changes
or deletes one decides for the own recordings; a recording of somebody else
keeps what its owner agreed to: how long it is kept, and who sees it.

The people and the recording are those of tests/sharing_support.py; the
extras fixture there removes what a test adds.
"""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.models import Folder, GroupMembership, InternalShare, ProcessingJob, Recording, RecordingTag, Tag, User
from src.services import retention
from src.tasks.processing import apply_team_tag_auto_shares
from tests.sharing_support import (call, extras, kept, make_group, personal, put_in, put_on,  # noqa: F401
                                   seen_by, tags_on)

TAG_URLS = ["/api/tags/{}", "/api/v1/tags/{}"]
FOLDER_URLS = ["/api/folders/{}", "/api/v1/folders/{}"]


@pytest.fixture(autouse=True)
def sharing_on(monkeypatch):
    for module in ("src.api.folders", "src.tasks.processing", "src.api.shares"):
        monkeypatch.setattr(f"{module}.ENABLE_INTERNAL_SHARING", True, raising=False)


def own_recording(people, who, **fields):  # noqa: F811
    """The id of a second recording, owned by who; removed with the tests of the module."""
    with app.app_context():
        r = Recording(user_id=people[who], title="own", status="COMPLETED", transcription="Text", **fields)
        db.session.add(r)
        db.session.commit()
        return r.id


@pytest.fixture
def mine(people):  # noqa: F811
    """{"id": ...} of a recording of the site admin, who also administers the groups made here."""
    rid = own_recording(people, "admin")
    yield {"id": rid}
    with app.app_context():
        RecordingTag.query.filter_by(recording_id=rid).delete()
        db.session.delete(db.session.get(Recording, rid))
        db.session.commit()


def exempt(r):
    with app.app_context():
        return bool(db.session.get(Recording, r["id"]).deletion_exempt)


# --- how long a recording is kept ------------------------------------------------------------

@pytest.fixture
def thirty_days(monkeypatch):
    monkeypatch.setattr(retention, "GLOBAL_RETENTION_DAYS", 30, raising=False)


@pytest.mark.parametrize("url", TAG_URLS)
@pytest.mark.parametrize("before,change", [
    ({}, {"retention_days": 1}),
    ({"retention_days": 90}, {"retention_days": 7}),
    ({"retention_days": 90}, {"retention_days": None}),
    ({"retention_days": -1, "protect_from_deletion": True}, {"retention_days": 5}),
    ({"retention_days": -1, "protect_from_deletion": True}, {"retention_days": None}),
])
def test_a_shorter_period_of_a_group_tag_is_for_the_own_recordings(people, rec, mine, thirty_days, url, before,  # noqa: F811
                                                                  change):
    _, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False,
                           **before)
    for r in (rec, mine):
        put_on(r, tag, True)
    assert call(people, "admin", "put", url.format(tag), change)[0] == 200
    assert kept(rec)[0] is True
    assert exempt(mine) is False
    assert kept(mine) == (False, change["retention_days"] or 30)


@pytest.mark.parametrize("url", TAG_URLS)
def test_a_longer_period_applies_to_every_recording(people, rec, thirty_days, url):  # noqa: F811
    _, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False,
                           retention_days=7)
    put_on(rec, tag, True)
    assert call(people, "admin", "put", url.format(tag), {"retention_days": 60})[0] == 200
    assert kept(rec) == (False, 60)


@pytest.mark.parametrize("url", TAG_URLS)
@pytest.mark.parametrize("settings,ended", [
    ({"retention_days": 365}, True), ({"retention_days": -1, "protect_from_deletion": True}, True),
    ({"retention_days": 7}, False), ({}, False)])
def test_a_deleted_group_tag_leaves_the_recordings_of_others_kept(people, rec, mine, thirty_days, url, settings,  # noqa: F811
                                                                 ended):
    _, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False,
                           **settings)
    for r in (rec, mine):
        put_on(r, tag, True)
    assert call(people, "admin", "delete", url.format(tag))[0] == 200
    assert tag not in tags_on(rec)
    assert exempt(rec) is ended
    assert exempt(mine) is False


@pytest.mark.parametrize("url", FOLDER_URLS)
@pytest.mark.parametrize("how", ["protection off", "deleted", "personal"])
def test_the_end_of_a_folder_protection_is_for_the_own_recordings(people, rec, mine, thirty_days, url, how):  # noqa: F811
    _, _, folder = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False,
                              protect_from_deletion=True)
    for r in (rec, mine):
        put_in(r, folder)
    assert kept(rec)[0] is True
    if how == "deleted":
        status = call(people, "admin", "delete", url.format(folder))[0]
    else:
        body = {"protect_from_deletion": False} if how == "protection off" else {
            "group_id": None, "protect_from_deletion": False}
        status = call(people, "admin", "put", url.format(folder), body)[0]
    assert status == 200
    assert kept(rec)[0] is True
    assert exempt(mine) is False
    assert kept(mine)[0] is False


@pytest.mark.parametrize("url", FOLDER_URLS)
@pytest.mark.parametrize("protects", [True, False])
def test_a_group_folder_made_personal_holds_only_the_recordings_of_its_owner(people, rec, mine, url, protects):  # noqa: F811
    _, _, folder = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True,
                              protect_from_deletion=protects)
    place(people, rec, "folder", None, folder)
    place(people, mine, "folder", None, folder, "admin")
    assert shares_with_member(people, rec)
    assert call(people, "admin", "put", url.format(folder), {"group_id": None})[0] == 200
    with app.app_context():
        folders = [db.session.get(Recording, r["id"]).folder_id for r in (rec, mine)]
    assert folders == [None, folder]
    assert not shares_with_member(people, rec)
    assert (exempt(rec), exempt(mine)) == (protects, False)


@pytest.mark.parametrize("kind, url", [("folder", u) for u in FOLDER_URLS]
                         + [("tag", "/api/tags/{}"), ("tag", "/api/v1/tags/{}")])
def test_only_the_creator_makes_a_group_tag_or_folder_personal(people, kind, url):  # noqa: F811
    """It becomes the creator's own, with the settings the caller chose."""
    group, tag, folder = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False)
    model, source = (Tag, tag) if kind == "tag" else (Folder, folder)
    with app.app_context():
        GroupMembership.query.filter_by(group_id=group, user_id=people["owner"]).update({"role": "admin"})
        db.session.commit()
        name = db.session.get(model, source).name
    body = {"group_id": None, "name": "Chosen by another", "retention_days": 1}
    status, answer = call(people, "owner", "put", url.format(source), body)
    assert status == 403 and answer["code"] == f"{kind}_ungroup_creator_only"
    with app.app_context():
        row = db.session.get(model, source)
        assert (row.group_id, row.name, row.retention_days) == (group, name, None)
    assert call(people, "owner", "put", url.format(source), {"custom_prompt": "Short", "group_id": group})[0] == 200
    assert call(people, "admin", "put", url.format(source), {"group_id": None})[0] == 200
    with app.app_context():
        row = db.session.get(model, source)
        assert row.group_id is None and row.user_id == people["admin"]


def test_the_owner_ends_the_exemption_and_the_new_period_applies(people, rec, thirty_days):  # noqa: F811
    _, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False)
    put_on(rec, tag, True)
    assert call(people, "admin", "put", f"/api/tags/{tag}", {"retention_days": 3})[0] == 200
    assert kept(rec)[0] is True
    assert call(people, "owner", "post", f"/api/recordings/{rec['id']}/toggle_deletion_exempt")[0] == 200
    assert kept(rec) == (False, 3)


# --- who sees a recording ---------------------------------------------------------------------

BOTH_OFF = {"auto_share_on_apply": False, "share_with_group_lead": False}


def shares_with_member(people, r):  # noqa: F811
    return people["stranger"] in seen_by(r)


def place(people, r, kind, tag, folder, who="owner"):  # noqa: F811
    """who puts the recording's tag on, or puts it in the folder, as a request does."""
    if kind == "tag":
        assert call(people, who, "post", f"/api/v1/recordings/{r['id']}/tags", {"tag_id": tag})[0] == 200
    else:
        assert call(people, who, "put", f"/api/recordings/{r['id']}/folder", {"folder_id": folder})[0] == 200


def take_off(people, r, kind, tag, folder, who="owner"):  # noqa: F811
    """who takes the recording's tag off, or takes it out of the folder."""
    url = f"/api/v1/recordings/{r['id']}/tags/{tag}" if kind == "tag" else f"/api/recordings/{r['id']}/folder"
    assert call(people, who, "delete", url)[0] == 200


def change(people, kind, tag, folder, body, prefix="/api"):  # noqa: F811
    url = f"{prefix}/tags/{tag}" if kind == "tag" else f"{prefix}/folders/{folder}"
    assert call(people, "admin", "put", url, body)[0] == 200


SOURCES = pytest.mark.parametrize("kind", ["tag", "folder"])
PREFIXES = pytest.mark.parametrize("prefix", ["/api", "/api/v1"])


@SOURCES
@PREFIXES
@pytest.mark.parametrize("setting,sees", [("auto_share_on_apply", "stranger"), ("share_with_group_lead", "admin")])
def test_sharing_turned_on_later_is_for_the_own_and_for_later_recordings(people, rec, mine, kind, prefix, setting,  # noqa: F811
                                                                         sees):
    group, tag, folder = make_group(people, "admin", ["owner", "stranger"], **BOTH_OFF)
    place(people, rec, kind, tag, folder)
    place(people, mine, kind, tag, folder, "admin")
    change(people, kind, tag, folder, {setting: True}, prefix)
    assert people[sees] not in seen_by(rec)
    if setting == "auto_share_on_apply":
        assert shares_with_member(people, mine)
    # The sync of the group and the end of a later processing agree
    assert call(people, "admin", "post", f"/api/groups/{group}/sync-shares")[0] == 200
    with app.app_context():
        apply_team_tag_auto_shares(rec["id"])
    assert people[sees] not in seen_by(rec)
    # The owner takes it off, or out, and puts it on, or in, again
    take_off(people, rec, kind, tag, folder)
    place(people, rec, kind, tag, folder)
    assert people[sees] in seen_by(rec)


@SOURCES
@PREFIXES
def test_sharing_turned_off_and_on_gives_back_what_the_recording_had(people, rec, mine, kind, prefix):  # noqa: F811
    _, tag, folder = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=False,
                                share_with_group_lead=True)
    place(people, rec, kind, tag, folder)
    assert people["admin"] in seen_by(rec) and not shares_with_member(people, rec)
    change(people, kind, tag, folder, {"share_with_group_lead": False}, prefix)
    assert people["admin"] not in seen_by(rec)
    change(people, kind, tag, folder, {"share_with_group_lead": True, "auto_share_on_apply": True}, prefix)
    assert people["admin"] in seen_by(rec) and not shares_with_member(people, rec)


@SOURCES
def test_a_recording_shared_with_everyone_stays_so(people, rec, kind):  # noqa: F811
    _, tag, folder = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True)
    place(people, rec, kind, tag, folder)
    assert shares_with_member(people, rec)
    change(people, kind, tag, folder, BOTH_OFF)
    assert not shares_with_member(people, rec)
    change(people, kind, tag, folder, {"auto_share_on_apply": True})
    assert shares_with_member(people, rec)


def test_a_recording_that_waits_for_its_transcript_keeps_the_settings_of_its_tagging(people, rec):  # noqa: F811
    from src.models import GroupMembership
    group, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=True)
    _, quiet, _ = make_group(people, "admin", ["owner", "stranger"], **BOTH_OFF)
    set_status(rec, "PROCESSING")
    place(people, rec, "tag", tag, None)
    place(people, rec, "tag", quiet, None)
    change(people, "tag", quiet, None, {"auto_share_on_apply": True})
    set_status(rec, "COMPLETED")
    with app.app_context():
        apply_team_tag_auto_shares(rec["id"])
    assert people["admin"] in seen_by(rec) and not shares_with_member(people, rec)
    # A new member gets what was tagged while sharing was on
    with app.app_context():
        db.session.add(GroupMembership(group_id=group, user_id=people["stranger"], role="member"))
        db.session.commit()
    assert call(people, "admin", "post", f"/api/groups/{group}/sync-shares")[0] == 200
    assert shares_with_member(people, rec)


def set_status(r, status):
    with app.app_context():
        db.session.get(Recording, r["id"]).status = status
        db.session.commit()


def test_a_group_admin_puts_a_recording_in_the_same_folder_again(people, rec):  # noqa: F811
    """Someone else than the owner does not widen what the folder gives."""
    _, _, folder = make_group(people, "resharer", ["owner", "stranger"], **BOTH_OFF)
    place(people, rec, "folder", None, folder)
    assert call(people, "resharer", "put", f"/api/folders/{folder}", {"auto_share_on_apply": True})[0] == 200
    place(people, rec, "folder", None, folder, "resharer")
    assert not shares_with_member(people, rec)


def test_a_group_does_not_have_a_recording_through_settings_of_later(people, rec):  # noqa: F811
    """A second tag of the group needs re-share permission while the first shares with nobody."""
    group, first, _ = make_group(people, "editor", ["owner", "stranger"], **BOTH_OFF)
    place(people, rec, "tag", first, None)
    assert call(people, "editor", "put", f"/api/tags/{first}", {"auto_share_on_apply": True})[0] == 200
    with app.app_context():
        second = Tag(name="cb-second", user_id=people["editor"], group_id=group, auto_share_on_apply=True)
        db.session.add(second)
        db.session.commit()
        second = second.id
    assert call(people, "editor", "post", f"/api/recordings/{rec['id']}/tags", {"tag_id": second})[0] == 403
    assert not shares_with_member(people, rec)


def test_a_merged_recording_is_shared_as_its_sources(people, rec, mine):  # noqa: F811
    from src.services.recording_merge import create_merge_recording
    _, tag, folder = make_group(people, "resharer", ["admin", "stranger"], **BOTH_OFF)
    place(people, mine, "tag", tag, None, "admin")
    place(people, mine, "folder", None, folder, "admin")
    for kind in ("tag", "folder"):
        url = f"/api/tags/{tag}" if kind == "tag" else f"/api/folders/{folder}"
        assert call(people, "resharer", "put", url, {"auto_share_on_apply": True})[0] == 200
    other = own_recording(people, "admin", audio_path="local://b.mp3")
    with app.app_context():
        db.session.get(Recording, mine["id"]).audio_path = "local://a.mp3"
        db.session.commit()
        with patch("src.services.recording_merge.get_storage_service", return_value=MagicMock()), \
                patch("src.services.recording_merge.job_queue"):
            merged = create_merge_recording(db.session.get(User, people["admin"]), [mine["id"], other]).id
        assert db.session.get(Recording, merged).folder_id == folder
    try:
        assert seen_by({"id": merged}) == set()
        with app.app_context():
            apply_team_tag_auto_shares(merged)
        assert seen_by({"id": merged}) == set()
    finally:
        with app.app_context():
            for rid in (merged, other):
                db.session.delete(db.session.get(Recording, rid))
            db.session.commit()


def test_a_token_puts_a_tag_on_again_only_with_the_share_scope(people, rec):  # noqa: F811
    from tests.test_token_scope_side_effects import _call, _needs
    _, tag, _ = make_group(people, "admin", ["owner", "stranger"], **BOTH_OFF)
    place(people, rec, "tag", tag, None)
    change(people, "tag", tag, None, {"auto_share_on_apply": True})
    url = f"/recordings/{rec['id']}/tags"
    # Naming the tag it has already only keeps it
    for method in ("POST", "PUT"):
        assert _call(people["owner"], ["read", "write"], method, url, json={"tag_ids": [tag]}).status_code == 200
        assert not shares_with_member(people, rec)
    take_off(people, rec, "tag", tag, None)
    _needs(_call(people["owner"], ["read", "write"], "POST", url, json={"tag_id": tag}), "share")
    assert not shares_with_member(people, rec)


def test_the_migration_stores_the_settings_of_today(people, rec, mine):  # noqa: F811
    from src.init_db import _store_share_levels
    expected = {}
    for settings, level in ((BOTH_OFF, 0), ({"auto_share_on_apply": False, "share_with_group_lead": True}, 1),
                            ({"auto_share_on_apply": True, "share_with_group_lead": False}, 2)):
        _, tag, folder = make_group(people, "admin", ["owner"], **settings)
        put_on(rec, tag)
        expected[tag] = level
    own = personal(people, "owner")
    put_on(rec, own)
    put_in(rec, folder)
    put_in(mine, personal(people, "admin", Folder))
    with app.app_context():
        for _ in range(2):
            _store_share_levels(db.engine, app)
            db.session.expire_all()
            assert {t: db.session.get(RecordingTag, (rec["id"], t)).share_level for t in expected} == expected
            assert db.session.get(RecordingTag, (rec["id"], own)).share_level is None
            assert db.session.get(Recording, rec["id"]).folder_share_level == 2
            assert db.session.get(Recording, mine["id"]).folder_share_level is None
            # A second run keeps what is stored
            db.session.get(Tag, next(iter(expected))).auto_share_on_apply = True
            db.session.commit()


# --- the shares of a recording belong to its owner ----------------------------------------------

def share_id(r, user_id):
    with app.app_context():
        return InternalShare.query.filter_by(recording_id=r["id"], shared_with_user_id=user_id).one().id


def flags(r, user_id):
    with app.app_context():
        s = InternalShare.query.filter_by(recording_id=r["id"], shared_with_user_id=user_id).first()
        return None if s is None else (bool(s.can_edit), bool(s.can_reshare))


def username(user_id):
    with app.app_context():
        return db.session.get(User, user_id).username


def reshare(people, r, who, target, **fields):  # noqa: F811
    """A share made by who, a recipient, with target."""
    with app.app_context():
        s = InternalShare(recording_id=r["id"], owner_id=people[who], shared_with_user_id=people[target], **fields)
        db.session.add(s)
        db.session.commit()
        return s.id


SHARE_URLS = pytest.mark.parametrize("url", ["/api/internal-shares/{}", "/api/v1/internal-shares/{}"])


@SHARE_URLS
def test_the_owner_lowers_and_ends_a_share_someone_else_made(people, rec, url):  # noqa: F811
    sid = reshare(people, rec, "resharer", "target", can_edit=True, can_reshare=True)
    below = reshare(people, rec, "target", "stranger", can_edit=False)
    for other in ("editor", "viewer", "admin", "stranger"):
        assert call(people, other, "patch", url.format(sid), {"can_edit": False})[0] == 403
        assert call(people, other, "delete", url.format(sid))[0] == 403
    status, body = call(people, "owner", "patch", url.format(sid), {"can_edit": False})
    assert (status, body["share"]["permissions_editable"], body["share"]["permissions_lower_only"]) == (200, True, True)
    assert flags(rec, people["target"]) == (False, True)
    # Only the person who made the share gives more
    assert call(people, "owner", "patch", url.format(sid), {"can_edit": True})[0] == 403
    assert call(people, "resharer", "patch", url.format(sid), {"can_edit": True})[0] == 200
    status, body = call(people, "owner", "delete", url.format(sid))
    assert (status, body["cascaded"]) == (200, 1)
    assert flags(rec, people["target"]) is None and flags(rec, people["stranger"]) is None
    assert below


def test_the_owner_finds_the_shares_others_made_in_the_lists(people, rec):  # noqa: F811
    sid = reshare(people, rec, "resharer", "target", can_edit=True)
    _, listing = call(people, "owner", "get", f"/api/recordings/{rec['id']}/shares-internal")
    [entry] = [s for s in listing["shares"] if s["id"] == sid]
    assert entry["permissions_editable"] and entry["permissions_lower_only"]
    _, overview = call(people, "owner", "get", "/api/shares/overview")
    [card] = [e for e in overview["shared_by_me"] if e["recording_id"] == rec["id"]]
    [person] = [p for p in card["recipients"] if p["share_id"] == sid]
    assert person["revocable"] and person["permissions_lower_only"]
    # Someone who only received the recording sees the shares of others nowhere
    _, overview = call(people, "editor", "get", "/api/shares/overview")
    assert not [p for e in overview["shared_by_me"] for p in e["recipients"] if p["share_id"] == sid]


@SHARE_URLS
@SOURCES
def test_the_owner_lowers_what_a_group_gives_an_admin(people, rec, kind, url):  # noqa: F811
    group, tag, folder = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True)
    place(people, rec, kind, tag, folder)
    assert flags(rec, people["admin"]) == (True, False)
    sid = share_id(rec, people["admin"])
    assert call(people, "owner", "patch", url.format(sid), {"can_reshare": True})[0] == 409
    assert call(people, "owner", "patch", url.format(sid), {"can_edit": False})[0] == 200
    assert flags(rec, people["admin"]) == (False, False)
    # It stays so when the group's shares are worked out again
    member = f"/api/admin/groups/{group}/members/{people['admin']}"
    for role in ("member", "admin"):
        assert call(people, "admin", "put", member, {"role": role})[0] == 200
    for settings in (BOTH_OFF, {"auto_share_on_apply": True}):
        change(people, kind, tag, folder, settings)
    assert flags(rec, people["admin"]) == (False, False)
    # The owner takes it off and puts it on again
    take_off(people, rec, kind, tag, folder)
    place(people, rec, kind, tag, folder)
    assert flags(rec, people["admin"]) == (True, False)


@SHARE_URLS
@SOURCES
def test_a_group_share_the_owner_revoked_stays_revoked(people, rec, kind, url):  # noqa: F811
    group, tag, folder = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True)
    place(people, rec, kind, tag, folder)
    assert call(people, "owner", "delete", url.format(share_id(rec, people["stranger"])))[0] == 200
    assert call(people, "admin", "post", f"/api/groups/{group}/sync-shares")[0] == 200
    with app.app_context():
        apply_team_tag_auto_shares(rec["id"])
    change(people, kind, tag, folder, BOTH_OFF)
    change(people, kind, tag, folder, {"auto_share_on_apply": True})
    assert not shares_with_member(people, rec) and people["admin"] in seen_by(rec)
    # The owner takes it off and puts it on again
    take_off(people, rec, kind, tag, folder)
    place(people, rec, kind, tag, folder)
    assert shares_with_member(people, rec)


def test_a_revoked_person_gets_the_recording_again_by_hand(people, rec):  # noqa: F811
    group, tag, _ = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True)
    place(people, rec, "tag", tag, None)
    url = "/api/internal-shares/{}"
    assert call(people, "owner", "delete", url.format(share_id(rec, people["stranger"])))[0] == 200
    assert call(people, "owner", "post", f"/api/recordings/{rec['id']}/share-internal",
                {"identifier": username(people["stranger"])})[0] == 201
    assert flags(rec, people["stranger"]) == (False, False)
    # A share by hand that the owner ends does not come back through the tag
    assert call(people, "owner", "delete", url.format(share_id(rec, people["stranger"])))[0] == 200
    assert call(people, "admin", "post", f"/api/groups/{group}/sync-shares")[0] == 200
    assert not shares_with_member(people, rec)
    # Another tag of the group by the owner gives it again
    assert call(people, "owner", "delete", f"/api/v1/recordings/{rec['id']}/tags/{tag}")[0] == 200
    place(people, rec, "tag", tag, None)
    assert shares_with_member(people, rec)


def test_a_revoked_person_does_not_get_it_through_a_tag_of_somebody_else(people, rec):  # noqa: F811
    group, tag, _ = make_group(people, "resharer", ["owner", "stranger"], auto_share_on_apply=True)
    place(people, rec, "tag", tag, None)
    assert call(people, "owner", "delete", f"/api/internal-shares/{share_id(rec, people['stranger'])}")[0] == 200
    with app.app_context():
        second = Tag(name="cb-again", user_id=people["resharer"], group_id=group, auto_share_on_apply=True)
        db.session.add(second)
        db.session.commit()
        second = second.id
    place(people, rec, "tag", second, None, "resharer")
    assert second in tags_on(rec) and not shares_with_member(people, rec)


# --- the admins of a group ----------------------------------------------------------------------

@SOURCES
def test_a_group_admin_edits_as_far_as_the_share_says(people, rec, kind):  # noqa: F811
    """A view-only share by hand stays one when a tag or folder of the person's group is put on."""
    title = f"/api/v1/recordings/{rec['id']}"
    _, tag, folder = make_group(people, "viewer", ["owner", "admin"], auto_share_on_apply=True)
    place(people, rec, kind, tag, folder)
    assert flags(rec, people["viewer"]) == (False, False)
    assert call(people, "viewer", "patch", title, {"title": "Changed"})[0] == 403
    assert call(people, "viewer", "get", title)[1]["title"] == "Budget"
    _, body = call(people, "viewer", "get", f"/api/recordings/{rec['id']}")
    assert body["can_edit"] is False
    # A share the group gives lets its admins edit
    assert call(people, "owner", "delete", f"/api/internal-shares/{share_id(rec, people['viewer'])}")[0] == 200
    take_off(people, rec, kind, tag, folder)
    place(people, rec, kind, tag, folder)
    assert flags(rec, people["viewer"]) == (True, False)
    assert call(people, "viewer", "patch", title, {"title": "Changed"})[0] == 200


def test_the_migration_lets_group_admins_edit_as_before(people, rec):  # noqa: F811
    from src.init_db import _group_admin_shares_may_edit
    _, tag, _ = make_group(people, "admin", ["owner", "stranger"], auto_share_on_apply=True)
    _, other, _ = make_group(people, "viewer", ["owner"], auto_share_on_apply=True)
    for t in (tag, other):
        place(people, rec, "tag", t, None)
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["admin"]).update(
            {"can_edit": False})
        db.session.commit()
        for _ in range(2):
            _group_admin_shares_may_edit(db.engine, app)
        db.session.expire_all()
    assert flags(rec, people["admin"]) == (True, False)
    assert flags(rec, people["stranger"]) == (False, False)
    assert flags(rec, people["viewer"]) == (False, False)   # made by hand
    # What the owner turned off stays off
    assert call(people, "owner", "patch", f"/api/internal-shares/{share_id(rec, people['admin'])}",
                {"can_edit": False})[0] == 200
    with app.app_context():
        _group_admin_shares_may_edit(db.engine, app)
    assert flags(rec, people["admin"]) == (False, False)


# --- the jobs others start on a recording ---------------------------------------------------------

def start_job(people, r, who, **fields):  # noqa: F811
    with app.app_context():
        j = ProcessingJob(user_id=people[who], recording_id=r["id"], params="{}",
                          **{"job_type": "reprocess_summary", "status": "queued", **fields})
        db.session.add(j)
        db.session.commit()
        return j.id


def listed_jobs(people, who):  # noqa: F811
    return {j["id"]: j for j in call(people, who, "get", "/api/recordings/job-queue-status")[1]["jobs"]}


def test_the_owner_ends_the_jobs_others_started(people, rec):  # noqa: F811
    url = "/api/recordings/jobs/{}"
    waiting = start_job(people, rec, "editor")
    running = start_job(people, rec, "editor", status="processing", job_type="translate_transcription")
    failed = start_job(people, rec, "editor", status="failed", job_type="trim", completed_at=datetime.utcnow())
    listed = listed_jobs(people, "owner")
    assert set(listed) >= {waiting, running, failed}
    assert listed[failed]["can_retry"] is False and listed_jobs(people, "editor")[failed]["can_retry"] is True
    for who in ("viewer", "resharer", "gadmin", "stranger"):
        assert not {waiting, running, failed} & set(listed_jobs(people, who))
        assert call(people, who, "delete", url.format(waiting))[0] == 403
    assert call(people, "owner", "post", url.format(failed) + "/retry")[0] == 403
    assert call(people, "owner", "delete", url.format(waiting))[0] == 200
    assert call(people, "owner", "delete", url.format(running))[0] == 202
    assert call(people, "owner", "delete", url.format(failed))[0] == 200
    with app.app_context():
        assert db.session.get(ProcessingJob, waiting) is None and db.session.get(ProcessingJob, failed) is None
        assert db.session.get(ProcessingJob, running).cancel_requested_at is not None
        assert db.session.get(Recording, rec["id"]) is not None


@pytest.mark.parametrize("prefix", ["/api/recordings/jobs", "/api/v1/jobs"])
def test_the_owner_clears_them_from_the_list(people, rec, mine, prefix):  # noqa: F811
    ended = [start_job(people, rec, "editor", status=status, completed_at=datetime.utcnow())
             for status in ("completed", "failed")]
    elsewhere = start_job(people, mine, "admin", status="failed", completed_at=datetime.utcnow())
    for status in ("completed", "failed"):
        assert call(people, "owner", "post", f"{prefix}/clear-{status}")[0] == 200
    with app.app_context():
        assert not ProcessingJob.query.filter(ProcessingJob.id.in_(ended)).count()
        assert db.session.get(ProcessingJob, elsewhere) is not None
        ProcessingJob.query.filter_by(id=elsewhere).delete()
        db.session.commit()
