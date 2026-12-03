"""The folder forms send protection alone and leave a stored retention period.

A folder's retention period (retention_days) is stored but not applied yet,
so the Account folder dialog and the group admin team folder form no longer
offer it; they send protect_from_deletion only. The web folder routes take
that flag without touching a stored retention_days, except that turning
protection off ends the -1 marker, which itself means protection. API v1
(the same routes) still stores retention_days as documented.

SHARED-DB: the users, group and folders are removed afterwards.
"""
import os
import sys
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.api.folders as folders_module
from src.app import app, db
from src.models import Folder, Group, GroupMembership, User

from tests.test_folder_group_shares import _client
from tests.test_folder_settings_off import folders_on

app.config["WTF_CSRF_ENABLED"] = False


@pytest.fixture
def world():
    with app.app_context(), folders_on(), patch.object(folders_module, "ENABLE_AUTO_DELETION", True):
        s = uuid.uuid4().hex[:8]
        user = User(username=f"fpf_{s}", email=f"fpf_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        group = Group(name=f"fpf-{s}")
        db.session.add(group)
        db.session.commit()
        db.session.add(GroupMembership(group_id=group.id, user_id=user.id, role="admin"))
        db.session.commit()
        yield {"user": user, "group": group.id, "client": _client(user)}
        db.session.rollback()
        Folder.query.filter(Folder.user_id == user.id).delete(synchronize_session=False)
        GroupMembership.query.filter_by(group_id=group.id).delete()
        Group.query.filter_by(id=group.id).delete()
        User.query.filter_by(id=user.id).delete()
        db.session.commit()


def _folder(w, retention_days=None, protect=False, group=False):
    folder = Folder(name=f"f-{uuid.uuid4().hex[:6]}", user_id=w["user"].id, retention_days=retention_days,
                    protect_from_deletion=protect, group_id=w["group"] if group else None)
    db.session.add(folder)
    db.session.commit()
    return folder.id


def _stored(folder_id):
    db.session.expire_all()
    folder = db.session.get(Folder, folder_id)
    return folder.retention_days, folder.protect_from_deletion


@pytest.mark.parametrize("group", [False, True], ids=["personal", "group"])
def test_saving_protection_keeps_a_stored_retention_period(world, group):
    folder_id = _folder(world, retention_days=30, group=group)
    for flag in (True, False):
        resp = world["client"].put(f"/api/folders/{folder_id}", json={"protect_from_deletion": flag})
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert _stored(folder_id) == (30, flag)


def test_turning_protection_off_ends_the_minus_one_marker(world):
    folder_id = _folder(world, retention_days=-1, protect=True)
    resp = world["client"].put(f"/api/folders/{folder_id}", json={"protect_from_deletion": False})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(folder_id) == (None, False)


def test_a_save_without_the_flag_changes_neither_field(world):
    folder_id = _folder(world, retention_days=-1, protect=True)
    resp = world["client"].put(f"/api/folders/{folder_id}", json={"color": "#123456"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(folder_id) == (-1, True)


def test_creating_a_protected_folder_from_the_form(world):
    resp = world["client"].post("/api/folders", json={"name": f"new-{uuid.uuid4().hex[:6]}",
                                                      "protect_from_deletion": True})
    assert resp.status_code in (200, 201), resp.get_data(as_text=True)
    body = resp.get_json()
    folder_id = (body.get("folder") or body)["id"]
    assert _stored(folder_id) == (None, True)


def test_api_v1_still_stores_retention_days(world):
    folder_id = _folder(world)
    resp = world["client"].put(f"/api/v1/folders/{folder_id}", json={"retention_days": 45})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(folder_id) == (45, False)
    resp = world["client"].put(f"/api/v1/folders/{folder_id}", json={"retention_days": -1})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(folder_id) == (-1, True)
