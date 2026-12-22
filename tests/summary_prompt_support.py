"""World fixture and helpers for the summary-prompt tests.

Moved verbatim out of tests/test_regenerate_summary_prompt.py so importing
tests no longer depend on that test module. The app.config line mirrors the
source module: tests that imported the helpers from there got CSRF disabled
at import time.
"""
import uuid

import pytest

import src.app as app_module
from src.app import app, db
from src.models import (Folder, Group, GroupMembership, InternalShare, Recording,
                        RecordingTag, SharedRecordingState, SystemSetting, Tag, User)

app.config["WTF_CSRF_ENABLED"] = False
TRANSCRIPT = "Speaker 1: " + "we agreed on the plan for the launch. " * 5


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(app_module, "ENABLE_INTERNAL_SHARING", True)
    with app.app_context():
        previous_folders = SystemSetting.get_setting("enable_folders", False)
        SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
        s = uuid.uuid4().hex[:8]
        users = {}
        for name, prompt in (("owner", "OWNER DEFAULT"), ("editor", "EDITOR DEFAULT"),
                             ("viewer", None), ("member", None)):
            users[name] = User(username=f"rg_{name}_{s}", email=f"rg_{name}_{s}@local.test",
                               password="x", summary_prompt=prompt)
            db.session.add(users[name])
        db.session.commit()
        group = Group(name=f"rg_{s}")
        db.session.add(group)
        db.session.commit()
        db.session.add_all([
            GroupMembership(user_id=users["owner"].id, group_id=group.id, role="admin"),
            GroupMembership(user_id=users["member"].id, group_id=group.id, role="member"),
        ])
        tags = {
            "owner": Tag(name=f"own-{s}", user_id=users["owner"].id, custom_prompt="OWNER TAG"),
            "editor": Tag(name=f"ed-{s}", user_id=users["editor"].id, custom_prompt="EDITOR TAG"),
            "editor_other": Tag(name=f"ed2-{s}", user_id=users["editor"].id, custom_prompt="EDITOR OTHER TAG"),
            "group": Tag(name=f"grp-{s}", user_id=users["owner"].id, group_id=group.id,
                         custom_prompt="GROUP TAG", auto_share_on_apply=False, share_with_group_lead=False),
        }
        folder = Folder(name=f"f-{s}", user_id=users["owner"].id, custom_prompt="OWNER FOLDER")
        db.session.add_all(list(tags.values()) + [folder])
        db.session.commit()
        rec = Recording(user_id=users["owner"].id, title="Sync", original_filename="s.wav",
                        status="COMPLETED", transcription=TRANSCRIPT, summary="Old summary")
        db.session.add(rec)
        db.session.commit()
        db.session.add_all([
            InternalShare(recording_id=rec.id, owner_id=users["owner"].id, shared_with_user_id=users["editor"].id,
                          can_edit=True, can_reshare=False, source_type="manual"),
            InternalShare(recording_id=rec.id, owner_id=users["owner"].id, shared_with_user_id=users["viewer"].id,
                          can_edit=False, can_reshare=False, source_type="manual"),
            InternalShare(recording_id=rec.id, owner_id=users["owner"].id, shared_with_user_id=users["member"].id,
                          can_edit=True, can_reshare=False, source_type="manual"),
        ])
        db.session.commit()
        ids = {k: u.id for k, u in users.items()}
        ids.update({f"tag_{k}": t.id for k, t in tags.items()})
        ids.update(folder=folder.id, rec=rec.id, group=group.id)
    yield ids
    with app.app_context():
        db.session.rollback()
        for model in (InternalShare, SharedRecordingState, RecordingTag):
            model.query.filter_by(recording_id=ids["rec"]).delete()
        Recording.query.filter_by(id=ids["rec"]).delete()
        user_ids = [ids[k] for k in ("owner", "editor", "viewer", "member")]
        Tag.query.filter(Tag.user_id.in_(user_ids)).delete(synchronize_session=False)
        Folder.query.filter_by(id=ids["folder"]).delete()
        GroupMembership.query.filter_by(group_id=ids["group"]).delete()
        Group.query.filter_by(id=ids["group"]).delete()
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        SystemSetting.set_setting("enable_folders", "true" if previous_folders else "false",
                                  setting_type="boolean")
        db.session.commit()


def _attach(ids, *tag_keys, folder=False):
    rec = db.session.get(Recording, ids["rec"])
    for order, key in enumerate(tag_keys):
        db.session.add(RecordingTag(recording_id=rec.id, tag_id=ids[f"tag_{key}"], order=order))
    if folder:
        rec.folder_id = ids["folder"]
    db.session.commit()
    return db.session.get(Recording, ids["rec"])


def _user(ids, key):
    return db.session.get(User, ids[key])


def _v1_token(user_id):
    from src.models import APIToken
    from src.utils.token_auth import hash_token
    plain = f"test-token-{uuid.uuid4().hex}"
    db.session.add(APIToken(user_id=user_id, token_hash=hash_token(plain), name="rg-v1"))
    db.session.commit()
    return plain
