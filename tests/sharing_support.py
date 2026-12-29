"""People, a recording owned by one of them, and the sharing helpers.

The rows made here are removed after the tests. The extras fixture applies
to every test of a module that imports the fixture.
"""

import os
import secrets
import sys
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, Event, ExportTemplate, Folder, Group, GroupMembership, InternalShare, ProcessingJob,
                        Recording, RecordingTag, Share, SharedRecordingState, SystemSetting, Tag, User, Webhook,
                        WebhookDelivery)
from src.services import retention
from src.services.job_queue import job_queue
from src.services.recording_access import recipient_ids
from src.utils.token_auth import hash_token

app.config["WTF_CSRF_ENABLED"] = False

PEOPLE = ("owner", "editor", "viewer", "resharer", "member", "gadmin", "admin", "stranger")


@contextmanager
def make_people():
    with app.app_context():
        s = secrets.token_hex(4)
        users = {key: User(username=f"ap{key[:4]}_{s}", email=f"ap{key}_{s}@local.test", password="x",
                           is_admin=(key == "admin"))
                 for key in PEOPLE + ("target",)}
        db.session.add_all(users.values())
        db.session.commit()
        group = Group(name=f"ap-team-{s}")
        db.session.add(group)
        db.session.commit()
        db.session.add_all([GroupMembership(group_id=group.id, user_id=users["member"].id, role="member"),
                            GroupMembership(group_id=group.id, user_id=users["gadmin"].id, role="admin")])
        tag = Tag(name=f"ap-team-{s}", user_id=users["owner"].id, group_id=group.id,
                  auto_share_on_apply=True, share_with_group_lead=True)
        db.session.add(tag)
        tokens = {}
        for key, user in users.items():
            plain = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=user.id, token_hash=hash_token(plain), name=f"ap-{key}"))
            tokens[key] = plain
        db.session.commit()
        ids = {key: u.id for key, u in users.items()}
        ids.update(group=group.id, tag=tag.id, tokens=tokens)
    # The owner reads the setting through src.app; the share routes gate
    # their feature on their own copy of the same hot setting.
    with patch("src.app.ENABLE_INTERNAL_SHARING", True), patch("src.api.shares.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        user_ids = [ids[k] for k in PEOPLE + ("target",)]
        _remove_recordings(Recording.query.filter(Recording.user_id.in_(user_ids)).all())
        RecordingTag.query.filter(RecordingTag.tag_id == ids["tag"]).delete(synchronize_session=False)
        Tag.query.filter(Tag.id == ids["tag"]).delete(synchronize_session=False)
        GroupMembership.query.filter(GroupMembership.group_id == ids["group"]).delete(synchronize_session=False)
        Group.query.filter(Group.id == ids["group"]).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(user_ids)).delete(synchronize_session=False)
        from src.models import Notification, RecordingTombstone
        Notification.query.filter(Notification.user_id.in_(user_ids)).delete(synchronize_session=False)
        RecordingTombstone.query.filter(RecordingTombstone.user_id.in_(user_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def _remove_recordings(recordings):
    ids = [r.id for r in recordings]
    if not ids:
        return
    for model in (Event, RecordingTag, SharedRecordingState, InternalShare, ProcessingJob, Share):
        model.query.filter(model.recording_id.in_(ids)).delete(synchronize_session=False)
    Recording.query.filter(Recording.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()


@contextmanager
def make_recording(people):
    """A completed recording of owner with its shares, a group tag and an event."""
    with app.app_context():
        r = Recording(user_id=people["owner"], title="Budget", status="COMPLETED", original_filename="a.wav",
                      transcription="We discussed the budget.", summary="The budget.", notes="Owner notes",
                      participants="Ann")
        db.session.add(r)
        db.session.commit()
        db.session.add(RecordingTag(recording_id=r.id, tag_id=people["tag"], order=0))
        for who, source, can_edit, can_reshare in (("editor", "manual", True, False),
                                                    ("viewer", "manual", False, False),
                                                    ("resharer", "manual", False, True),
                                                    ("member", "group_tag", False, False),
                                                    ("gadmin", "group_tag", True, False)):
            db.session.add(InternalShare(recording_id=r.id, owner_id=people["owner"],
                                         shared_with_user_id=people[who], can_edit=can_edit,
                                         can_reshare=can_reshare, source_type=source,
                                         source_tag_id=people["tag"] if source == "group_tag" else None))
        event = Event(recording_id=r.id, title="Review", start_datetime=datetime(2026, 12, 1, 10, 0))
        db.session.add(event)
        db.session.commit()
        ids = dict(id=r.id, event=event.id)
    yield ids
    with app.app_context():
        db.session.rollback()
        _remove_recordings(Recording.query.filter(Recording.id == ids["id"]).all())


@pytest.fixture(autouse=True)
def extras(people, rec):  # noqa: F811
    """Folders on, the resharer may edit too, and what a test adds is removed."""
    models = (Tag, Folder, Group, Webhook, ExportTemplate, User)
    with app.app_context():
        previous = SystemSetting.get_setting("enable_folders", False)
        SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
        before = {m: {i for (i,) in db.session.query(m.id)} for m in models}
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["resharer"]).update(
            {"can_edit": True})
        db.session.commit()
    with patch("src.api.groups.ENABLE_INTERNAL_SHARING", True), \
            patch("src.app.ENABLE_INTERNAL_SHARING", True), \
            patch("src.api.tags.ENABLE_INTERNAL_SHARING", True), \
            patch("src.api.recordings.ENABLE_INTERNAL_SHARING", True):
        yield
    with app.app_context():
        db.session.rollback()
        SystemSetting.set_setting("enable_folders", "true" if previous else "false", setting_type="boolean")
        new = {m: [i for (i,) in db.session.query(m.id) if i not in before[m]] for m in models}
        RecordingTag.query.filter(RecordingTag.tag_id.in_(new[Tag])).delete(synchronize_session=False)
        Recording.query.filter(Recording.folder_id.in_(new[Folder])).update(
            {"folder_id": None}, synchronize_session=False)
        WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(new[Webhook])).delete(synchronize_session=False)
        GroupMembership.query.filter(GroupMembership.group_id.in_(new[Group])).delete(synchronize_session=False)
        ProcessingJob.query.filter_by(recording_id=rec["id"]).delete(synchronize_session=False)
        for m in models:
            m.query.filter(m.id.in_(new[m])).delete(synchronize_session=False)
        db.session.commit()


def call(people, who, method, url, body=None, whole=False):  # noqa: F811
    storage = MagicMock()
    storage.exists.return_value = True
    completion = MagicMock()
    completion.choices = [MagicMock(message=MagicMock(content="The budget."))]
    with patch("src.services.ambrose_answer.collect.call_chat_completion", return_value=completion), \
            patch("src.services.ambrose_answer.stream.call_chat_completion", return_value=completion), \
            patch("src.services.ambrose_answer.legacy.call_chat_completion", return_value=completion), \
            patch("src.services.storage.get_storage_service", return_value=storage), \
            patch("src.services.llm_config.is_configured", return_value=True), \
            patch("src.services.titling.needs_ai_title", return_value=False), \
            patch("src.services.titling.compute_title", return_value="New title"), \
            patch("src.api.recordings.reindex_recording_chunks_async"), \
            patch("src.api.recordings.export_recording"), \
            patch("src.file_exporter.export_recording"), \
            patch.object(job_queue, "enqueue", return_value=7), \
            app.test_client() as c:
        kwargs = {"headers": {"Authorization": f"Bearer {people['tokens'][who]}"}}
        if body is not None:
            kwargs["json"] = body
        r = getattr(c, method.lower())(url, **kwargs)
        text = "" if r.is_streamed and "event-stream" in (r.content_type or "") else r.get_data(as_text=False)
    if whole:
        return r.status_code, text.decode("utf-8", "replace") if isinstance(text, bytes) else text
    return r.status_code, r.get_json(silent=True)


def make_group(people, admin, members=(), **settings):  # noqa: F811
    """(group id, tag id, folder id) of a new group, with the settings on its tag and folder."""
    folder_settings = {k: v for k, v in settings.items()
                       if k in ("auto_share_on_apply", "share_with_group_lead", "protect_from_deletion")}
    with app.app_context():
        group = Group(name="sb-" + secrets.token_hex(4))
        db.session.add(group)
        db.session.flush()
        db.session.add(GroupMembership(group_id=group.id, user_id=people[admin], role="admin"))
        for member in members:
            db.session.add(GroupMembership(group_id=group.id, user_id=people[member], role="member"))
        tag = Tag(name="sb-" + secrets.token_hex(4), user_id=people[admin], group_id=group.id, **settings)
        folder = Folder(name="sb-" + secrets.token_hex(4), user_id=people[admin], group_id=group.id, **folder_settings)
        db.session.add_all([tag, folder])
        db.session.commit()
        return group.id, tag.id, folder.id


def personal(people, who, model=Tag, **fields):  # noqa: F811
    with app.app_context():
        row = model(name="sb-" + secrets.token_hex(4), user_id=people[who], **fields)
        db.session.add(row)
        db.session.commit()
        return row.id


def put_on(rec, tag_id, by_owner=True):  # noqa: F811
    with app.app_context():
        db.session.add(RecordingTag(recording_id=rec["id"], tag_id=tag_id, order=5, applied_by_owner=by_owner))
        db.session.commit()


def put_in(rec, folder_id):  # noqa: F811
    with app.app_context():
        db.session.query(Recording).filter_by(id=rec["id"]).update({"folder_id": folder_id})
        db.session.commit()


def seen_by(rec):  # noqa: F811
    with app.app_context():
        return set(recipient_ids(rec["id"], any_setting=True))


def kept(rec):  # noqa: F811
    """(protected from deletion, retention period) of the recording."""
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        return retention.is_recording_exempt_from_deletion(r), retention.get_retention_days_for_recording(r)


def tags_on(rec):  # noqa: F811
    with app.app_context():
        return {t for (t,) in db.session.query(RecordingTag.tag_id).filter_by(recording_id=rec["id"])}
