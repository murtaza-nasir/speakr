"""What a change made by one person does to the recordings of others.

A tag, a folder or a group belongs to several people. The person who changes
or deletes one decides for the own recordings; a recording of somebody else
keeps what its owner agreed to: how long it is kept, and who sees it.

The people and the recording are those of tests/test_access_paths.py; the
extras fixture of tests/test_sharing_boundaries.py removes what a test adds.
"""
import pytest

from src.app import app, db
from src.models import Recording, RecordingTag
from src.services import retention
from tests.test_access_paths import people, rec  # noqa: F401
from tests.test_sharing_boundaries import (call, extras, kept, make_group, put_in, put_on,  # noqa: F401
                                           tags_on)

TAG_URLS = ["/api/tags/{}", "/api/v1/tags/{}"]
FOLDER_URLS = ["/api/folders/{}", "/api/v1/folders/{}"]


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


def test_the_owner_ends_the_exemption_and_the_new_period_applies(people, rec, thirty_days):  # noqa: F811
    _, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, share_with_group_lead=False)
    put_on(rec, tag, True)
    assert call(people, "admin", "put", f"/api/tags/{tag}", {"retention_days": 3})[0] == 200
    assert kept(rec)[0] is True
    assert call(people, "owner", "post", f"/api/recordings/{rec['id']}/toggle_deletion_exempt")[0] == 200
    assert kept(rec) == (False, 3)
