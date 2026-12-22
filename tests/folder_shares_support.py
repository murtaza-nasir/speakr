"""Fixtures and helpers for folder/group sharing tests.

Moved verbatim out of tests/test_folder_group_shares.py and
tests/test_auto_share_lifecycle.py so importing tests no longer depend on
those test modules. The app.config line mirrors the source modules: tests
that imported the helpers from there got CSRF disabled at import time.
"""
import os
import sys
import uuid
from functools import partial

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.api.folders as folders_module
from src.app import app, db
from src.models import (Folder, Group, GroupMembership, InternalShare, ProcessingJob,
                        Recording, RecordingTag, SharedRecordingState, SystemSetting, Tag, User)
from src.models.upload_join import UploadJoinPart

from tests.support import LoginClient as _Client, login_client

app.config["WTF_CSRF_ENABLED"] = False
def _user(made):
    s = uuid.uuid4().hex[:8]
    u = User(username=f"gs_{s}", email=f"gs_{s}@local.test", password="x")
    db.session.add(u)
    db.session.commit()
    made["users"].append(u.id)
    return u


_client = partial(login_client, app, client_class=_Client)


@pytest.fixture
def team(monkeypatch, tmp_path):
    monkeypatch.setattr(folders_module, "ENABLE_INTERNAL_SHARING", True)
    # Every move reads src.app's setting (src/services/folder_assign.py)
    monkeypatch.setattr(sys.modules["src.app"], "ENABLE_INTERNAL_SHARING", True)
    with app.app_context():
        SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
        made = {"users": []}
        owner, other_admin, member = _user(made), _user(made), _user(made)
        group = Group(name=f"g_{uuid.uuid4().hex[:8]}")
        db.session.add(group)
        db.session.commit()
        db.session.add_all([
            GroupMembership(user_id=owner.id, group_id=group.id, role="admin"),
            GroupMembership(user_id=other_admin.id, group_id=group.id, role="admin"),
            GroupMembership(user_id=member.id, group_id=group.id, role="member"),
        ])
        db.session.commit()

        def folder(auto=True, lead=True, group_id=group.id):
            f = Folder(name=f"f_{uuid.uuid4().hex[:8]}", user_id=owner.id, group_id=group_id,
                       auto_share_on_apply=auto, share_with_group_lead=lead)
            db.session.add(f)
            db.session.commit()
            return f

        def recording():
            r = Recording(user_id=owner.id, title="r", audio_path="/tmp/r.mp3", status="COMPLETED")
            db.session.add(r)
            db.session.commit()
            return r

        yield dict(owner=owner, other_admin=other_admin, member=member, group=group,
                   folder=folder, recording=recording, tmp=tmp_path)

        db.session.rollback()
        rec_ids = [r.id for r in Recording.query.filter(Recording.user_id.in_(made["users"])).all()]
        if rec_ids:
            for model in (InternalShare, SharedRecordingState, RecordingTag, ProcessingJob):
                model.query.filter(model.recording_id.in_(rec_ids)).delete(synchronize_session=False)
        UploadJoinPart.query.filter(UploadJoinPart.user_id.in_(made["users"])).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(rec_ids)).delete(synchronize_session=False)
        Folder.query.filter(Folder.user_id.in_(made["users"])).delete(synchronize_session=False)
        GroupMembership.query.filter_by(group_id=group.id).delete()
        db.session.delete(group)
        User.query.filter(User.id.in_(made["users"])).delete(synchronize_session=False)
        db.session.commit()


def _shares(recording_id):
    return {s.shared_with_user_id: s for s in InternalShare.query.filter_by(recording_id=recording_id)}
def _state(recording_id, user_id):
    return SharedRecordingState.query.filter_by(recording_id=recording_id, user_id=user_id).all()


def _leftover_state(recording_id, user_id, notes="my notes"):
    """A state row as a revoked manual share leaves it: no share, notes kept."""
    db.session.add(SharedRecordingState(recording_id=recording_id, user_id=user_id,
                                        is_inbox=False, is_highlighted=False, personal_notes=notes))
    db.session.commit()


def _can_read(user, recording_id):
    return _client(user).get(f"/api/recordings/{recording_id}").status_code == 200


def _into_folder(t, r, f):
    assert _client(t["owner"]).put(f"/api/recordings/{r.id}/folder", json={"folder_id": f.id}).status_code == 200


def _second_group(t, roles=("member",)):
    """A group the owner administers, with new users of the given roles."""
    other = Group(name=f"g5_{uuid.uuid4().hex[:8]}")
    db.session.add(other)
    users = []
    for _role in roles:
        s = uuid.uuid4().hex[:8]
        users.append(User(username=f"nc_{s}", email=f"nc_{s}@local.test", password="x"))
    db.session.add_all(users)
    db.session.commit()
    db.session.add(GroupMembership(user_id=t["owner"].id, group_id=other.id, role="admin"))
    db.session.add_all([GroupMembership(user_id=u.id, group_id=other.id, role=role) for u, role in zip(users, roles)])
    db.session.commit()
    return other, users


def _drop_second_group(other, users, recording_ids):
    db.session.rollback()
    ids = [u.id for u in users]
    InternalShare.query.filter(InternalShare.recording_id.in_(recording_ids),
                               InternalShare.shared_with_user_id.in_(ids)).delete(synchronize_session=False)
    SharedRecordingState.query.filter(SharedRecordingState.recording_id.in_(recording_ids),
                                      SharedRecordingState.user_id.in_(ids)).delete(synchronize_session=False)
    Folder.query.filter(Folder.group_id == other.id).update({"group_id": None})
    # A tag moved into the second group would be removed with it on PostgreSQL
    # (foreign keys are enforced there), while recordings still carry it.
    Tag.query.filter(Tag.group_id == other.id).update({"group_id": None})
    GroupMembership.query.filter_by(group_id=other.id).delete()
    Group.query.filter_by(id=other.id).delete()
    User.query.filter(User.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()
