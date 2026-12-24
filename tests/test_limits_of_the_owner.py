"""The owner's limits on the shares of a group stay until the owner lifts them.

The owner of a recording may take a share that a group tag or folder gives
away from a member, or only its editing. Naming the tag or folder that the
recording has already changes nothing about that, on no route. A change that
gives somebody more needs the share scope on an API token, and a recording
merged from others keeps the strictest limit of its sources.

The people and the recording are those of tests/test_access_paths.py. In the
groups made here "admin" is an admin, "stranger" and "target" are members.
"""
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.models import Folder, GroupMembership, InternalShare, Recording, RecordingTag, Tag, User
from src.services.auto_shares import REVOKED, VIEW_ONLY, member_limits
from src.tasks.processing import apply_team_tag_auto_shares
from tests.test_access_paths import people, rec  # noqa: F401
from tests.test_changes_by_others import (BOTH_OFF, SOURCES, change, flags, own_recording, place, share_id,  # noqa: F401
                                          sharing_on, take_off)
from tests.test_sharing_boundaries import call, extras, make_group, seen_by  # noqa: F401
from tests.test_token_scope_side_effects import _call, _needs

MEMBERS = ["owner", "stranger", "target"]

# Every route that puts a recording in a folder, or a tag on it
FOLDER_ROUTES = {
    "web": ("put", "/api/recordings/{id}/folder", lambda i, f: {"folder_id": f}),
    "web bulk": ("post", "/api/recordings/bulk/folder", lambda i, f: {"recording_ids": [i], "folder_id": f}),
    "v1": ("patch", "/api/v1/recordings/{id}", lambda i, f: {"title": "Budget", "folder_id": f}),
    "v1 batch": ("patch", "/api/v1/recordings/batch",
                 lambda i, f: {"recording_ids": [i], "updates": {"folder_id": f}}),
}
TAG_ROUTES = {
    "web": ("post", "/api/recordings/{id}/tags", lambda i, t: {"tag_id": t}),
    "web bulk": ("post", "/api/recordings/bulk-tags",
                 lambda i, t: {"recording_ids": [i], "tag_id": t, "action": "add"}),
    "v1": ("post", "/api/v1/recordings/{id}/tags", lambda i, t: {"tag_ids": [t]}),
    "v1 list": ("put", "/api/v1/recordings/{id}/tags", lambda i, t: {"tag_ids": [t]}),
    "v1 batch": ("patch", "/api/v1/recordings/batch",
                 lambda i, t: {"recording_ids": [i], "updates": {"add_tag_ids": [t]}}),
}
ROUTES = pytest.mark.parametrize("kind,route", [("folder", r) for r in FOLDER_ROUTES] + [("tag", r) for r in TAG_ROUTES])
TOKEN_ROUTES = pytest.mark.parametrize("kind,route", [
    (kind, r) for kind, routes in (("folder", FOLDER_ROUTES), ("tag", TAG_ROUTES)) for r in routes if "v1" in r])


def request_of(rec, kind, route, source):  # noqa: F811
    """(method, url, body) that puts the recording in the folder source, or the tag source on it."""
    method, url, body = (FOLDER_ROUTES if kind == "folder" else TAG_ROUTES)[route]
    return method, url.format(id=rec["id"]), body(rec["id"], source)


def by_token(people, scopes, rec, kind, route, source):  # noqa: F811
    method, url, body = request_of(rec, kind, route, source)
    return _call(people["owner"], scopes, method.upper(), url.removeprefix("/api/v1"), json=body)


def state(rec, tag):  # noqa: F811
    """The shares, the limits and the stored share settings of the recording."""
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        row = db.session.get(RecordingTag, (r.id, tag))
        return ({s.shared_with_user_id: (bool(s.can_edit), bool(s.can_reshare), s.source_type)
                 for s in InternalShare.query.filter_by(recording_id=r.id)},
                member_limits(r.id), r.folder_id, r.folder_share_level, row.share_level if row else None)


def limit(people, rec):  # noqa: F811
    """The owner ends the share of "stranger" and the editing of "admin"."""
    url = "/api/internal-shares/{}"
    assert call(people, "owner", "delete", url.format(share_id(rec, people["stranger"])))[0] == 200
    assert call(people, "owner", "patch", url.format(share_id(rec, people["admin"])), {"can_edit": False})[0] == 200
    assert limits_of(rec, people) == (REVOKED, VIEW_ONLY)


def limits_of(rec, people):  # noqa: F811
    with app.app_context():
        found = member_limits(rec["id"])
        return found.get(people["stranger"]), found.get(people["admin"])


@pytest.fixture
def group(people, rec):  # noqa: F811
    """{"tag": id, "folder": id} of a group that shares with every member."""
    _, tag, folder = make_group(people, "admin", MEMBERS, auto_share_on_apply=True)
    return {"tag": tag, "folder": folder}


# --- the tag or folder the recording has already -----------------------------------------------

@ROUTES
def test_naming_what_the_recording_has_changes_no_share(people, rec, group, kind, route):  # noqa: F811
    place(people, rec, kind, group["tag"], group["folder"])
    limit(people, rec)
    before = state(rec, group["tag"])
    method, url, body = request_of(rec, kind, route, group[kind])
    status, answer = call(people, "owner", method, url, body)
    assert status == 200 or (status, answer["code"]) == (400, "tag_already_on_recording")
    assert state(rec, group["tag"]) == before


@ROUTES
def test_naming_it_again_does_not_agree_to_settings_of_later(people, rec, kind, route):  # noqa: F811
    _, tag, folder = make_group(people, "admin", MEMBERS, **BOTH_OFF)
    place(people, rec, kind, tag, folder)
    change(people, kind, tag, folder, {"auto_share_on_apply": True})
    before = state(rec, tag)
    call(people, "owner", *request_of(rec, kind, route, tag if kind == "tag" else folder))
    assert state(rec, tag) == before
    assert people["target"] not in seen_by(rec)


@TOKEN_ROUTES
def test_a_token_without_the_share_scope_gives_nothing_back(people, rec, group, kind, route):  # noqa: F811
    place(people, rec, kind, group["tag"], group["folder"])
    limit(people, rec)
    before = state(rec, group["tag"])
    assert by_token(people, ["read", "write"], rec, kind, route, group[kind]).status_code == 200
    assert state(rec, group["tag"]) == before


def test_the_owner_takes_over_a_tag_without_sharing_more(people, rec, group):  # noqa: F811
    """A tag that someone else put on becomes the owner's; the shares stay."""
    place(people, rec, "tag", group["tag"], None)
    limit(people, rec)
    with app.app_context():
        db.session.get(RecordingTag, (rec["id"], group["tag"])).applied_by_owner = False
        db.session.commit()
    before = state(rec, group["tag"])
    place(people, rec, "tag", group["tag"], None)
    with app.app_context():
        assert db.session.get(RecordingTag, (rec["id"], group["tag"])).applied_by_owner is True
    assert state(rec, group["tag"]) == before


# --- a change that gives somebody more ----------------------------------------------------------

def another(people, kind, like):  # noqa: F811
    """A second tag or folder with the settings of the tag or folder like."""
    model = Tag if kind == "tag" else Folder
    with app.app_context():
        first = db.session.get(model, like)
        row = model(name=f"{first.name}-2", user_id=people["admin"], group_id=first.group_id, auto_share_on_apply=True)
        db.session.add(row)
        db.session.commit()
        return row.id


@TOKEN_ROUTES
@pytest.mark.parametrize("who,lowered", [("stranger", "delete"), ("admin", "patch")])
def test_lifting_a_limit_needs_the_share_scope(people, rec, group, kind, route, who, lowered):  # noqa: F811
    place(people, rec, kind, group["tag"], group["folder"])
    url = f"/api/internal-shares/{share_id(rec, people[who])}"
    assert call(people, "owner", lowered, url, {"can_edit": False} if lowered == "patch" else None)[0] == 200
    before = state(rec, group["tag"])
    second = another(people, kind, group[kind])
    _needs(by_token(people, ["read", "write"], rec, kind, route, second), "share")
    assert state(rec, group["tag"]) == before
    assert by_token(people, ["read", "write", "share"], rec, kind, route, second).status_code == 200
    assert flags(rec, people[who]) == (who == "admin", False)


@TOKEN_ROUTES
def test_giving_editing_to_a_person_who_reads_needs_the_share_scope(people, rec, group, kind, route):  # noqa: F811
    """A member of one group who is an admin of the next one."""
    place(people, rec, kind, group["tag"], group["folder"])
    _, tag, folder = make_group(people, "target", ["owner"], auto_share_on_apply=True)
    assert flags(rec, people["target"]) == (False, False)
    before = state(rec, group["tag"])
    _needs(by_token(people, ["read", "write"], rec, kind, route, tag if kind == "tag" else folder), "share")
    assert state(rec, group["tag"]) == before


@SOURCES
def test_taken_off_and_put_on_again_it_has_its_full_effect(people, rec, group, kind):  # noqa: F811
    place(people, rec, kind, group["tag"], group["folder"])
    limit(people, rec)
    take_off(people, rec, kind, group["tag"], group["folder"])
    place(people, rec, kind, group["tag"], group["folder"])
    assert flags(rec, people["stranger"]) == (False, False)
    assert flags(rec, people["admin"]) == (True, False)
    assert limits_of(rec, people) == (None, None)


# --- a recording made from others ---------------------------------------------------------------

@pytest.fixture
def merge(people, rec):  # noqa: F811
    """merge(*ids): the merged recording of the owner, processed."""
    made = []

    def run(*ids):
        from src.services.recording_merge import create_merge_recording
        with app.app_context():
            for rid in ids:
                db.session.get(Recording, rid).audio_path = f"local://{rid}.mp3"
            db.session.commit()
            with patch("src.services.recording_merge.get_storage_service", return_value=MagicMock()), \
                    patch("src.services.recording_merge.job_queue"):
                merged = create_merge_recording(db.session.get(User, people["owner"]), list(ids))
            made.append(merged.id)
            merged.status = "COMPLETED"
            db.session.commit()
            apply_team_tag_auto_shares(made[-1])
        return {"id": made[-1]}
    yield run
    with app.app_context():
        for rid in made:
            db.session.delete(db.session.get(Recording, rid))
        db.session.commit()


@SOURCES
@pytest.mark.parametrize("limited_first", [True, False])
def test_a_merged_recording_keeps_the_limits_of_its_sources(people, rec, group, merge, kind, limited_first):  # noqa: F811
    second = {"id": own_recording(people, "owner")}
    for r in (rec, second):
        place(people, r, kind, group["tag"], group["folder"])
    limit(people, rec)
    # The other source has another limit for the admin: the strictest counts
    url = f"/api/internal-shares/{share_id(second, people['admin'])}"
    assert call(people, "owner", "delete", url)[0] == 200
    ids = [rec["id"], second["id"]]
    merged = merge(*(ids if limited_first else reversed(ids)))
    assert limits_of(merged, people) == (REVOKED, REVOKED)
    assert flags(merged, people["stranger"]) is None and flags(merged, people["admin"]) is None
    assert flags(merged, people["target"]) == (False, False)


@SOURCES
def test_a_merged_recording_keeps_editing_off(people, rec, group, merge, kind):  # noqa: F811
    second = {"id": own_recording(people, "owner")}
    place(people, rec, kind, group["tag"], group["folder"])
    limit(people, rec)
    merged = merge(rec["id"], second["id"])
    assert flags(merged, people["admin"]) == (False, False) and flags(merged, people["stranger"]) is None


@SOURCES
@pytest.mark.parametrize("both", [True, False])
def test_a_share_by_hand_without_editing_stays_so_in_a_merge(people, rec, merge, kind, both):  # noqa: F811
    """The owner shares the recording with an admin of the group, to read only."""
    group_id, tag, folder = make_group(people, "admin", ["owner"], auto_share_on_apply=True)
    with app.app_context():
        db.session.add(GroupMembership(group_id=group_id, user_id=people["viewer"], role="admin"))
        db.session.commit()
    second = {"id": own_recording(people, "owner")}
    place(people, rec if both else second, kind, tag, folder)
    assert flags(rec, people["viewer"]) == (False, False)
    merged = merge(*((rec["id"], second["id"]) if both else (second["id"], rec["id"])))
    assert flags(merged, people["viewer"]) == (False, False)
    assert flags(merged, people["admin"]) == (True, False)
