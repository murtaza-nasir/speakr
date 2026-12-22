"""What a person who does not own a recording can see, change and cause.

General rules, asked of every route and job type the app registers, so a new
one is covered without a change here:

- what belongs to the owner alone reaches no recipient, by any GET route, any
  answer to a change, or any webhook;
- what a non-owner does lets nobody new see the recording without re-share
  permission, and never changes how long the recording is kept;
- a job does not outlive the access it was started with;
- a list filter answers alike for a value the user cannot see and for one
  that does not exist.

Tests of the single paths follow.

SHARED-DB: the people and recordings are those of tests/test_access_paths.py,
removed there; every other row a test makes is removed by the extras fixture.
"""
import json
import secrets
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.models import (Event, ExportTemplate, Folder, Group, GroupMembership, InternalShare, ProcessingJob,
                        Recording, RecordingTag, Share, SharedRecordingState, SystemSetting, Tag, User, Webhook,
                        WebhookDelivery)
from src.services import job_actions, retention
from src.services.job_queue import JOB_RUNNERS, job_queue
from src.services.recording_access import recipient_ids
from tests.test_access_paths import people, rec  # noqa: F401

RECIPIENTS = ("viewer", "editor", "resharer", "gadmin")
MARK = "zqOwnerOnlyzq"
# Ids no other row has, so an answer that names one is recognized
COPY_ID, TAG_ID, FOLDER_ID = 918273641, 918273642, 918273643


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
    with patch("src.services.llm.call_chat_completion", return_value=completion), \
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


def restore_group_tag(people, rec):  # noqa: F811
    """The group tag of the recording and its shares, which a group admin may
    end: without them the next route would only be asked by a stranger."""
    with app.app_context():
        if db.session.get(RecordingTag, (rec["id"], people["tag"])) is None:
            db.session.add(RecordingTag(recording_id=rec["id"], tag_id=people["tag"], order=0))
        for who, can_edit in (("member", False), ("gadmin", False)):
            if InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people[who]).first() is None:
                db.session.add(InternalShare(
                    recording_id=rec["id"], owner_id=people["owner"], shared_with_user_id=people[who],
                    can_edit=can_edit, source_type="group_tag", source_tag_id=people["tag"]))
        db.session.commit()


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


def end_share(rec, user_id):  # noqa: F811
    with app.app_context():
        db.session.delete(InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=user_id).one())
        db.session.commit()


# --- what belongs to the owner alone ---------------------------------------------------

def plant(people, rec):  # noqa: F811
    """Put the marker into everything on the recording that is the owner's alone."""
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        if db.session.get(Folder, FOLDER_ID) is None:
            db.session.add_all([
                Folder(id=FOLDER_ID, name=f"{MARK}-folder", user_id=people["owner"]),
                Tag(id=TAG_ID, name=f"{MARK}-tag", user_id=people["owner"]),
                Recording(id=COPY_ID, user_id=people["owner"], title=f"{MARK}-copy", status="COMPLETED",
                          file_hash="sb" * 32),
            ])
            db.session.flush()
            db.session.add(RecordingTag(recording_id=r.id, tag_id=TAG_ID, order=3, applied_by_owner=True))
            # A private tag of one more recipient
            other = Tag(name=f"{MARK}-other", user_id=people["member"])
            db.session.add(other)
            db.session.flush()
            db.session.add(RecordingTag(recording_id=r.id, tag_id=other.id, order=4, applied_by_owner=False))
            db.session.add(Share(recording_id=r.id, user_id=people["owner"], public_id=f"{MARK}link"))
        r.file_hash = "sb" * 32
        r.folder_id = FOLDER_ID
        r.notes = f"{MARK}-notes"
        r.resolved_hotwords = f"{MARK}-hotwords"
        r.resolved_initial_prompt = f"{MARK}-prompt"
        r.prompt_variables = {"agenda": f"{MARK}-variable"}
        r.is_highlighted, r.is_archived, r.is_inbox = True, False, False
        r.status, r.transcription, r.summary = "COMPLETED", "We discussed the budget.", "The budget."
        r.audio_path, r.audio_deleted_at = "local://none.wav", None
        db.session.commit()


def leaks(text):
    found = [m for m in (MARK, str(COPY_ID), str(TAG_ID), str(FOLDER_ID)) if m in text]
    try:
        body = json.loads(text)
    except ValueError:
        return found

    def walk(value):
        if isinstance(value, dict):
            for key in ("shared_with_count", "public_share_count"):
                if value.get(key):
                    found.append(key)
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
    walk(body)
    return found


def routes(methods, needs_recording):
    """(method, rule) from the app's url_map; the static files and signing out are left out."""
    out = []
    for rule in app.url_map.iter_rules():
        args = set(rule.arguments)
        if rule.rule.startswith(("/static", "/logout", "/auth/", "/api/v1/docs", "/api/v1/openapi")):
            continue
        if ("recording_id" in args) != needs_recording or args - {"recording_id", "event_id", "tag_id", "folder_id"}:
            continue
        out += [(m, rule) for m in sorted(rule.methods & set(methods))]
    return sorted(out, key=lambda x: (x[1].rule, x[0]))


def address(rule, rec, tag_id=TAG_ID):  # noqa: F811
    values = {"recording_id": rec["id"], "event_id": rec["event"], "tag_id": tag_id, "folder_id": FOLDER_ID}
    path = rule.rule
    for name in rule.arguments:
        for spelled in (f"<int:{name}>", f"<{name}>"):
            path = path.replace(spelled, str(values[name]))
    assert "<" not in path, path
    return path


@pytest.mark.parametrize("who", RECIPIENTS)
def test_no_get_route_gives_a_recipient_what_is_the_owners(people, rec, who):  # noqa: F811
    plant(people, rec)
    asked, bad = 0, []
    try:
        for needs_recording in (True, False):
            for _, rule in routes({"GET"}, needs_recording):
                url = address(rule, rec) + "?scope=all&per_page=100"
                status, text = call(people, who, "get", url, whole=True)
                asked += status == 200
                if leaks(text):
                    bad.append((url, status, leaks(text)))
        # The lists do hold the recording, so an empty list proves nothing here
        for url in ("/api/recordings?per_page=100", "/api/recordings/shared-with-me",
                    "/api/v1/recordings?scope=all&per_page=100"):
            _, body = call(people, who, "get", url)
            rows = body if isinstance(body, list) else body["recordings"]
            assert rec["id"] in {row["id"] for row in rows}, url
    finally:
        _unplant()
    assert not bad, bad
    assert asked > 40, asked


def test_the_owner_still_gets_all_of_it(people, rec):  # noqa: F811
    plant(people, rec)
    try:
        _, web = call(people, "owner", "get", f"/api/recordings/{rec['id']}")
        _, v1 = call(people, "owner", "get", f"/api/v1/recordings/{rec['id']}")
    finally:
        _unplant()
    assert web["duplicate_info"]["total_copies"] == v1["duplicate_info"]["total_copies"] == 2
    assert web["resolved_hotwords"] and web["resolved_initial_prompt"] and web["prompt_variables"]
    assert (web["shared_with_count"], web["public_share_count"]) == (5, 1)
    assert web["folder_id"] == v1["folder_id"] == FOLDER_ID
    assert TAG_ID in {t["id"] for t in web["tags"]} and TAG_ID in {t["id"] for t in v1["tags"]}
    # Nobody's private tag but the owner's own
    assert f"{MARK}-other" not in json.dumps([web, v1])


def _unplant():
    with app.app_context():
        db.session.rollback()
        Recording.query.filter_by(id=COPY_ID).delete()
        RecordingTag.query.filter_by(tag_id=TAG_ID).delete()
        Tag.query.filter_by(id=TAG_ID).delete()
        Recording.query.filter_by(folder_id=FOLDER_ID).update({"folder_id": None})
        Folder.query.filter_by(id=FOLDER_ID).delete()
        db.session.commit()


def change_body(rec, tag_id, folder_id=None):  # noqa: F811
    """One body with what the routes that change a recording read."""
    body = {"title": "New title", "participants": "Ann, Ben", "summary": "New summary", "transcription": "Edited.",
            "transcript": "Edited.", "speaker_map": {}, "tag_id": tag_id, "tag_ids": [tag_id], "is_inbox": True,
            "is_highlighted": False, "message": "What?", "start": 0, "end": 1}
    if folder_id is not None:
        body["folder_id"] = folder_id
    return body


@pytest.mark.parametrize("who", RECIPIENTS)
def test_no_answer_to_a_change_gives_a_recipient_what_is_the_owners(people, rec, who):  # noqa: F811
    own_tag = personal(people, who)
    done, bad = 0, []
    try:
        for method, rule in routes({"POST", "PUT", "PATCH", "DELETE"}, True):
            plant(people, rec)
            restore_group_tag(people, rec)
            url = address(rule, rec, own_tag)
            status, text = call(people, who, method, url, change_body(rec, own_tag), whole=True)
            assert status < 500, (method, url, status, text[:300])
            done += status < 300
            if leaks(text):
                bad.append((method, url, status, leaks(text)))
        plant(people, rec)
        restore_group_tag(people, rec)
        status, text = call(people, who, "post", "/save", {"id": rec["id"], "notes": "mine"}, whole=True)
        assert status == 200 and not leaks(text)
    finally:
        _unplant()
    assert not bad, bad
    assert done >= 5, done


def _deliveries(webhook_id):
    with app.app_context():
        return [(d.event_type, json.loads(d.payload)["data"])
                for d in WebhookDelivery.query.filter_by(webhook_id=webhook_id).order_by(WebhookDelivery.id)]


def test_a_recipients_webhook_hears_nothing_of_the_owners_private_changes(people, rec):  # noqa: F811
    from src.models.webhook import WEBHOOK_EVENT_TYPES
    folder = personal(people, "owner", Folder)
    with app.app_context():
        hooks = [Webhook(user_id=people[who], name=who, url="https://example.invalid/x", secret="s", enabled=True,
                         include_shared=True, events=json.dumps(list(WEBHOOK_EVENT_TYPES)))
                 for who in ("owner", "viewer")]
        db.session.add_all(hooks)
        db.session.commit()
        owner_hook, viewer_hook = (h.id for h in hooks)
    url = f"/api/v1/recordings/{rec['id']}"
    with patch("src.app.ENABLE_PUBLIC_SHARING", True, create=True):
        call(people, "owner", "put", f"{url}/notes", {"notes": f"{MARK} changed"})
        call(people, "owner", "patch", url, {"is_inbox": False, "is_highlighted": True, "is_archived": True})
        call(people, "owner", "patch", url, {"folder_id": folder})
        call(people, "owner", "post", f"/api/recordings/{rec['id']}/toggle_deletion_exempt")
    with app.app_context():
        from src.services import public_shares
        r = db.session.get(Recording, rec["id"])
        r.prompt_variables = {"agenda": MARK}
        db.session.commit()
        link, _, _ = public_shares.get_or_create(r, r.owner, True, True)
        public_shares.revoke(link)
    heard = {event for event, _ in _deliveries(owner_hook)}
    assert {"recording.updated", "recording.share.created", "recording.share.revoked"} <= heard
    assert _deliveries(viewer_hook) == []
    # A change of both kinds names only the shared field
    call(people, "owner", "patch", url, {"title": "Shared title", "is_inbox": True})
    assert [(event, data["fields_changed"]) for event, data in _deliveries(viewer_hook)] \
        == [("recording.updated", ["title"])]
    assert _deliveries(owner_hook)[-1][1]["fields_changed"] == ["is_inbox", "title"]


# --- what a non-owner's action causes ----------------------------------------------------

def _tagging(tag_id, folder_id, rec):  # noqa: F811
    rid = rec["id"]
    return {
        "web_tag": ("post", f"/api/recordings/{rid}/tags", {"tag_id": tag_id}),
        "web_bulk_tags": ("post", "/api/recordings/bulk-tags", {"recording_ids": [rid], "tag_id": tag_id}),
        "v1_tag": ("post", f"/api/v1/recordings/{rid}/tags", {"tag_ids": [tag_id]}),
        "v1_tags_put": ("put", f"/api/v1/recordings/{rid}/tags", {"tag_ids": [tag_id]}),
        "v1_batch_tags": ("patch", "/api/v1/recordings/batch",
                          {"recording_ids": [rid], "updates": {"add_tag_ids": [tag_id]}}),
        "web_folder": ("put", f"/api/recordings/{rid}/folder", {"folder_id": folder_id}),
        "web_bulk_folder": ("post", "/api/recordings/bulk/folder", {"recording_ids": [rid], "folder_id": folder_id}),
        "v1_patch_folder": ("patch", f"/api/v1/recordings/{rid}", {"folder_id": folder_id}),
        "v1_batch_folder": ("patch", "/api/v1/recordings/batch",
                            {"recording_ids": [rid], "updates": {"folder_id": folder_id}}),
    }


TAG_PATHS = ("web_tag", "web_bulk_tags", "v1_tag", "v1_tags_put", "v1_batch_tags")
FOLDER_PATHS = ("web_folder", "web_bulk_folder", "v1_patch_folder", "v1_batch_folder")


@pytest.mark.parametrize("settings", [{"auto_share_on_apply": True}, {"auto_share_on_apply": False},
                                      {"auto_share_on_apply": False, "share_with_group_lead": False}],
                         ids=["everyone", "leads", "nobody_yet"])
@pytest.mark.parametrize("path", TAG_PATHS + FOLDER_PATHS)
def test_an_editor_brings_a_recording_into_a_group_only_with_reshare(people, rec, path, settings):  # noqa: F811
    for who, allowed in (("editor", False), ("resharer", True)):
        _, tag, folder = make_group(people, who, ["target", "owner"], **settings)
        before = seen_by(rec)
        call(people, who, *_tagging(tag, folder, rec)[path])
        with app.app_context():
            arrived = tag in tags_on(rec) or db.session.get(Recording, rec["id"]).folder_id == folder
        assert arrived == allowed, who
        expected = {people["target"]} if allowed and settings["auto_share_on_apply"] else set()
        assert seen_by(rec) - before == expected, who


@pytest.mark.parametrize("who", ("viewer", "editor", "gadmin"))
def test_no_route_lets_a_recipient_without_reshare_widen_access_or_change_retention(people, rec, who):  # noqa: F811
    """Every route that changes one recording, with a tag and a folder of a
    group the person administers."""
    for settings in ({"auto_share_on_apply": True, "protect_from_deletion": True},
                     {"auto_share_on_apply": True, "retention_days": 1}):
        _, tag, folder = make_group(people, who, ["target", "owner"], **settings)
        before = seen_by(rec), kept(rec)
        for method, rule in routes({"POST", "PUT", "PATCH", "DELETE"}, True):
            call(people, who, method, address(rule, rec, tag), change_body(rec, tag, folder))
            assert seen_by(rec) <= before[0] and kept(rec) == before[1], (method, rule.rule)
            restore_group_tag(people, rec)
        for path, request in _tagging(tag, folder, rec).items():
            call(people, who, *request)
            assert (seen_by(rec), kept(rec)) == before, path


@pytest.mark.parametrize("settings,own", [({"retention_days": 1}, (False, 1)),
                                          ({"protect_from_deletion": True}, (True, None))],
                         ids=["short", "protected"])
def test_only_a_tag_the_owner_put_on_decides_how_long_a_recording_is_kept(people, rec, settings, own):  # noqa: F811
    _, tag, folder = make_group(people, "resharer", ["owner"], auto_share_on_apply=True, **settings)
    with patch.object(retention, "GLOBAL_RETENTION_DAYS", 0, create=True):
        for path in TAG_PATHS:
            assert call(people, "resharer", *_tagging(tag, folder, rec)[path])[0] == 200
            assert tag in tags_on(rec) and kept(rec) == (False, None), path
            assert call(people, "owner", "delete", f"/api/recordings/{rec['id']}/tags/{tag}")[0] == 200
        for path in TAG_PATHS:
            assert call(people, "owner", *_tagging(tag, folder, rec)[path])[0] == 200
            assert kept(rec) == own, path
            # Nor does anyone else end it
            for url in (f"/api/recordings/{rec['id']}/tags/{tag}", f"/api/v1/recordings/{rec['id']}/tags/{tag}"):
                assert call(people, "resharer", "delete", url)[0] == 403
            call(people, "resharer", "post", "/api/recordings/bulk-tags",
                 {"recording_ids": [rec["id"]], "tag_id": tag, "action": "remove"})
            call(people, "resharer", "patch", "/api/v1/recordings/batch",
                 {"recording_ids": [rec["id"]], "updates": {"remove_tag_ids": [tag]}})
            call(people, "resharer", "put", f"/api/v1/recordings/{rec['id']}/tags", {"tag_ids": []})
            assert kept(rec) == own, path
            assert call(people, "owner", "delete", f"/api/recordings/{rec['id']}/tags/{tag}")[0] == 200


def test_the_cleanup_does_not_delete_for_a_tag_someone_else_put_on(people, rec):  # noqa: F811
    _, tag, _ = make_group(people, "resharer", ["owner"], auto_share_on_apply=True, retention_days=1)
    with app.app_context():
        db.session.get(Recording, rec["id"]).created_at = datetime(2020, 1, 1)
        db.session.commit()
    deleted = []
    for by_owner in (False, True):
        with app.app_context():
            RecordingTag.query.filter_by(recording_id=rec["id"], tag_id=tag).delete()
            db.session.commit()
        put_on(rec, tag, by_owner)
        with app.app_context(), patch.object(retention, "ENABLE_AUTO_DELETION", True, create=True), \
                patch.object(retention, "GLOBAL_RETENTION_DAYS", 0, create=True), \
                patch.object(retention, "DELETION_MODE", "full_recording", create=True), \
                patch("src.services.speaker_cleanup.cleanup_orphaned_speakers", side_effect=RuntimeError), \
                patch("src.services.recording_deletion.delete_recording_completely",
                      side_effect=lambda r, **kw: deleted.append(r.id)):
            retention.process_auto_deletion()
        assert (rec["id"] in deleted) == by_owner


def test_a_group_tag_of_unknown_origin(people, rec):  # noqa: F811
    """It may keep the recording for longer, and never has it deleted earlier."""
    for global_days, settings, expected in (
            (0, {"retention_days": 1}, (False, None)), (30, {"retention_days": 1}, (False, 30)),
            (30, {"retention_days": 90}, (False, 90)), (0, {"protect_from_deletion": True}, (True, None))):
        with patch.object(retention, "GLOBAL_RETENTION_DAYS", global_days, create=True):
            _, tag, _ = make_group(people, "editor", ["owner"], **settings)
            put_on(rec, tag, None)
            assert kept(rec) == expected, settings
            # The owner's own tag decides alone
            if global_days:
                short = personal(people, "owner", retention_days=7)
                put_on(rec, short, True)
                assert kept(rec) == (False, 7)
                with app.app_context():
                    RecordingTag.query.filter_by(tag_id=short).delete()
                    db.session.commit()
            # Only a change that could shorten the period is left to the owner
            with app.app_context():
                r, t = db.session.get(Recording, rec["id"]), db.session.get(Tag, tag)
                assert retention.tag_decides_retention(r, t) == (settings != {"retention_days": 1})
            # Put on again by the owner, it has its full effect
            url = f"/api/recordings/{rec['id']}/tags"
            assert call(people, "owner", "post", url, {"tag_id": tag})[0] == 200
            days = settings.get("retention_days")
            assert kept(rec) == ((False, days) if days else (True, global_days or None))
            with app.app_context():
                RecordingTag.query.filter_by(tag_id=tag).delete()
                db.session.commit()


def test_an_admin_adds_a_second_tag_of_a_group_that_has_the_recording(people, rec):  # noqa: F811
    """No re-share permission needed: the group's first tag shares as widely."""
    with app.app_context():
        same, wider = (Tag(name="sb-" + secrets.token_hex(4), user_id=people["gadmin"], group_id=people["group"],
                           auto_share_on_apply=wide) for wide in (False, True))
        db.session.add_all([same, wider])
        db.session.commit()
        same, wider, before = same.id, wider.id, seen_by(rec)
    url = f"/api/recordings/{rec['id']}/tags"
    assert call(people, "gadmin", "post", url, {"tag_id": same})[0] == 200
    assert call(people, "gadmin", "post", url, {"tag_id": wider})[0] == 200
    assert seen_by(rec) == before
    # With only the admins' tag left, one for every member would share wider
    with app.app_context():
        RecordingTag.query.filter(RecordingTag.recording_id == rec["id"], RecordingTag.tag_id != same).delete()
        db.session.commit()
    status, body = call(people, "gadmin", "post", url, {"tag_id": wider})
    assert status == 403 and body["code"] == "recording_share_denied"


def test_regrouping_a_tag_or_folder_needs_reshare_on_other_peoples_recordings(people, rec):  # noqa: F811
    group, _, _ = make_group(people, "editor", ["target"])
    tag = personal(people, "editor", auto_share_on_apply=True)
    folder = personal(people, "editor", Folder, auto_share_on_apply=True)
    put_on(rec, tag, False)
    put_in(rec, folder)
    before = seen_by(rec)
    for method, url in (("put", f"/api/tags/{tag}"), ("put", f"/api/v1/tags/{tag}"),
                        ("put", f"/api/folders/{folder}"), ("patch", f"/api/v1/folders/{folder}")):
        status, body = call(people, "editor", method, url, {"group_id": group})
        assert (status, body["code"]) == (403, "recording_share_denied"), url
        assert seen_by(rec) == before
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["editor"]).update(
            {"can_reshare": True})
        db.session.commit()
    assert call(people, "editor", "put", f"/api/tags/{tag}", {"group_id": group})[0] == 200
    assert seen_by(rec) - before == {people["target"]}


def test_merging_keeps_who_put_a_tag_on(people, rec):  # noqa: F811
    """A short tag that somebody else put on a source does not bind the merged recording."""
    _, others, _ = make_group(people, "resharer", ["owner"], retention_days=1)
    _, own, _ = make_group(people, "resharer", ["owner"], retention_days=30)
    put_on(rec, others, False)
    put_on(rec, own, True)
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        r.audio_path = "local://a.wav"
        second = Recording(user_id=people["owner"], title="Second", status="COMPLETED", audio_path="local://b.wav",
                           transcription="More.")
        db.session.add(second)
        db.session.commit()
        ids = [rec["id"], second.id]
    storage = MagicMock()
    storage.exists.return_value = True
    with patch("src.services.recording_merge.get_storage_service", return_value=storage, create=True), \
            patch("src.api.recordings.get_storage_service", return_value=storage, create=True), \
            patch.object(job_queue, "enqueue", return_value=7), app.test_client() as c:
        r = c.post("/api/recordings/merge", json={"recording_ids": ids, "ordered_ids": ids},
                   headers={"Authorization": f"Bearer {people['tokens']['owner']}"})
    assert r.status_code in (200, 201, 202), r.get_data(as_text=True)
    with app.app_context():
        merged = Recording.query.filter_by(user_id=people["owner"], processing_source="merge").one()
        assert {a.tag_id: a.applied_by_owner for a in merged.tag_associations if a.tag_id in (others, own)} \
            == {others: False, own: True}
        assert [t.id for t in retention.retention_tags(merged)
                if t.retention_days] == [own]


# --- leaving a folder ----------------------------------------------------------------------

LEAVE = {
    "web_delete": lambda rid: ("delete", f"/api/recordings/{rid}/folder", None),
    "web_put_null": lambda rid: ("put", f"/api/recordings/{rid}/folder", {"folder_id": None}),
    "web_bulk_null": lambda rid: ("post", "/api/recordings/bulk/folder", {"recording_ids": [rid], "folder_id": None}),
    "v1_patch_null": lambda rid: ("patch", f"/api/v1/recordings/{rid}", {"folder_id": None}),
    "v1_batch_null": lambda rid: ("patch", "/api/v1/recordings/batch",
                                  {"recording_ids": [rid], "updates": {"folder_id": None}}),
}


@pytest.mark.parametrize("path", LEAVE)
def test_a_recording_leaves_only_a_folder_the_editor_administers(people, rec, path):  # noqa: F811
    _, _, foreign = make_group(people, "owner", ["editor"], auto_share_on_apply=True)
    _, _, protecting = make_group(people, "editor", [], protect_from_deletion=True)
    _, _, plain = make_group(people, "editor", [])
    private = personal(people, "owner", Folder)

    def folder_after(who):
        call(people, who, *LEAVE[path](rec["id"]))
        with app.app_context():
            return db.session.get(Recording, rec["id"]).folder_id

    for folder in (private, foreign, protecting):
        put_in(rec, folder)
        before = kept(rec)
        assert folder_after("editor") == folder
        assert kept(rec) == before
        assert folder_after("owner") is None
    put_in(rec, plain)
    assert folder_after("editor") is None


def test_a_move_into_another_folder_is_a_leave_too(people, rec):  # noqa: F811
    _, tag, target = make_group(people, "resharer", [])
    _, _, protecting = make_group(people, "resharer", [], protect_from_deletion=True)
    private = personal(people, "owner", Folder)
    for path in FOLDER_PATHS:
        for start, end in ((private, target), (protecting, target), (None, protecting)):
            put_in(rec, start)
            call(people, "resharer", *_tagging(tag, end, rec)[path])
            with app.app_context():
                assert db.session.get(Recording, rec["id"]).folder_id == start, (path, start, end)


# --- jobs --------------------------------------------------------------------------------------

def _lose(people, rec, how):  # noqa: F811
    if how == "revoked":
        return end_share(rec, people["editor"])
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["editor"]).update(
            {"can_edit": False})
        db.session.commit()


def _job(people, rec, job_type, who="editor", **fields):  # noqa: F811
    with app.app_context():
        job = ProcessingJob(user_id=people[who], recording_id=rec["id"], job_type=job_type,
                            params=json.dumps({"user_id": people[who]}), **fields)
        db.session.add(job)
        db.session.commit()
        return job.id


@pytest.mark.parametrize("how", ("revoked", "lowered"))
@pytest.mark.parametrize("job_type", sorted(JOB_RUNNERS))
def test_no_job_is_retried_or_run_after_its_user_lost_edit_access(people, rec, job_type, how):  # noqa: F811
    url = "/api/recordings/jobs/{}/retry"
    failed = _job(people, rec, job_type, status="failed")
    _lose(people, rec, how)
    asked = 0
    for who in ("editor", "admin"):
        for prefix in ("", "/api/v1"):
            if prefix and not any(r.rule == "/api/v1/recordings/jobs/<int:job_id>/retry"
                                  for r in app.url_map.iter_rules()):
                continue
            status, _ = call(people, who, "post", prefix + url.format(failed))
            asked += 1
            assert status == 403, (who, prefix)
    v1_retry = any(r.rule == "/api/v1/recordings/jobs/<int:job_id>/retry"
                   for r in app.url_map.iter_rules())
    assert asked == 2 * (2 if v1_retry else 1), asked
    with app.app_context():
        assert db.session.get(ProcessingJob, failed).status == "failed"
        ProcessingJob.query.filter_by(id=failed).delete()
        db.session.commit()
    waiting = _job(people, rec, job_type, status="queued", retry_count=1, retry_after_at=datetime(2030, 1, 1))
    with app.app_context():
        outcome = job_actions.retry_now(waiting, db.session.get(User, people["editor"]))
        assert (outcome.error, outcome.status) == ("access_denied", 403)
        db.session.get(ProcessingJob, waiting).status = "processing"
        db.session.commit()
    with patch.object(job_queue, JOB_RUNNERS[job_type]) as runner, app.app_context():
        r = db.session.get(Recording, rec["id"])
        before = (r.title, r.transcription, r.summary, r.status)
        job_queue._process_job(db.session.get(ProcessingJob, waiting))
        db.session.expire_all()
        r = db.session.get(Recording, rec["id"])
        assert (r.title, r.transcription, r.summary, r.status) == before
        assert db.session.get(ProcessingJob, waiting) is None
    assert not runner.called


@pytest.mark.parametrize("who", ("owner", "editor", "gadmin"))
def test_a_job_runs_and_is_retried_while_its_user_may_edit(people, rec, who):  # noqa: F811
    job = _job(people, rec, "translate_transcription", who, status="failed")
    assert call(people, who, "post", f"/api/recordings/jobs/{job}/retry")[0] == 200
    with patch.object(job_queue, "_run_translation") as runner, app.app_context():
        job_queue._process_job(db.session.get(ProcessingJob, job))
    assert runner.called


def test_a_summary_dropped_for_lost_access_comes_back(people, rec):  # noqa: F811
    """The editor's request had cleared the summary before the share ended."""
    from src.services.job_cancel import snapshot_for_reprocess
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        state = snapshot_for_reprocess(r, "summary")
        r.summary, r.status = None, "SUMMARIZING"
        Event.query.filter_by(recording_id=r.id).delete()
        db.session.commit()
    job = _job(people, rec, "reprocess_summary", status="processing", restore_state=json.dumps(state))
    end_share(rec, people["editor"])
    with patch.object(job_queue, "_run_reprocess_summary") as runner, app.app_context():
        job_queue._process_job(db.session.get(ProcessingJob, job))
        db.session.expire_all()
        r = db.session.get(Recording, rec["id"])
        assert (r.summary, r.status, len(r.events)) == ("The budget.", "COMPLETED", 1)
    assert not runner.called


def test_the_job_list_names_only_recordings_the_user_can_view(people, rec):  # noqa: F811
    job = _job(people, rec, "summarize", status="failed", completed_at=datetime.utcnow(), error_message="Budget text")

    def row():
        _, body = call(people, "editor", "get", "/api/recordings/job-queue-status")
        return next(j for j in body["jobs"] if j["id"] == job)

    assert row()["recording_title"] == "Budget" and row()["error_message"] == "Budget text"
    end_share(rec, people["editor"])
    assert row()["recording_title"] is None and row()["error_message"] is None


# --- filters -------------------------------------------------------------------------------------

def test_a_filter_answers_alike_for_an_invisible_and_a_missing_value(people, rec):  # noqa: F811
    from src.services.inquire_agent import resolve_allowed_recording_ids
    plant(people, rec)
    missing = 2_000_000_000

    def ids(who, url):
        status, body = call(people, who, "get", url)
        assert status == 200, (url, body)
        rows = body.get("recordings", body.get("results"))
        return sorted(row.get("id", row.get("recording_id")) for row in rows)

    try:
        for who in RECIPIENTS + ("member",):
            for url, hidden, absent in (
                    ("/api/recordings?per_page=100&q=tag:{}", f"{MARK}-tag", f"{MARK}-none"),
                    ("/api/recordings?per_page=100&folder={}", FOLDER_ID, missing),
                    ("/api/v1/recordings?scope=all&per_page=100&tag_id={}", TAG_ID, missing),
                    ("/api/v1/recordings?scope=all&per_page=100&folder_id={}", FOLDER_ID, missing),
                    ("/api/v1/search?scope=all&q=budget&tag_id={}", TAG_ID, missing),
                    ("/api/v1/search?scope=all&q=budget&folder_id={}", FOLDER_ID, missing)):
                assert ids(who, url.format(hidden)) == ids(who, url.format(absent)), (who, url)
            with app.app_context():
                for key, hidden in (("tag_ids", TAG_ID), ("folder_ids", FOLDER_ID)):
                    assert resolve_allowed_recording_ids(people[who], {key: [hidden]}) \
                        == resolve_allowed_recording_ids(people[who], {key: [missing]}), (who, key)
            # "No folder": alike whether the owner has the recording in a folder or not
            none = ("/api/recordings?per_page=100&folder=none", "/api/v1/recordings?scope=all&folder_id=none",
                    "/api/v1/search?scope=all&q=budget&folder_id=none")
            put_in(rec, FOLDER_ID)
            inside = [ids(who, url) for url in none]
            put_in(rec, None)
            assert inside == [ids(who, url) for url in none], who
            assert all(rec["id"] in found for found in inside)
        put_in(rec, FOLDER_ID)
        # The owner's own filters still work
        assert ids("owner", f"/api/recordings?per_page=100&q=tag:{MARK}-tag") == [rec["id"]]
        assert rec["id"] not in ids("owner", "/api/recordings?per_page=100&folder=none")
        assert ids("owner", f"/api/recordings?per_page=100&folder={FOLDER_ID}") == [rec["id"]]
    finally:
        _unplant()


# --- a recipient's personal tags -------------------------------------------------------------------

def _export(rec):  # noqa: F811
    from src.file_exporter import generate_markdown_content
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        return generate_markdown_content(r, r.owner)


def test_a_recipients_tag_leaves_the_owners_export_as_it_was(people, rec):  # noqa: F811
    before = _export(rec)
    with app.app_context():
        template = ExportTemplate(user_id=people["viewer"], name="sb", template="VIEWER TEMPLATE {{tags}}")
        db.session.add(template)
        db.session.commit()
        template = template.id
    tag = personal(people, "viewer", export_template_id=template, custom_prompt="viewer prompt", retention_days=1)
    assert call(people, "viewer", "post", f"/api/recordings/{rec['id']}/tags", {"tag_id": tag})[0] == 200
    assert _export(rec) == before
    # A tag of the owner's own does count, by name and with its template
    own = personal(people, "owner")
    put_on(rec, own)
    with app.app_context():
        assert db.session.get(Tag, own).name in _export(rec)
        db.session.get(Tag, own).export_template_id = template
        db.session.commit()
    assert "VIEWER TEMPLATE" in _export(rec)


def test_a_recipients_personal_tags_go_with_the_share(people, rec):  # noqa: F811
    """By revoke, down the chain, and by leaving the group; notes stay."""
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["viewer"]).update(
            {"owner_id": people["resharer"]})
        db.session.commit()
        share = InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["resharer"]).one().id
    tags = {who: personal(people, who) for who in ("viewer", "resharer", "member", "editor", "owner")}
    for who, tag in tags.items():
        assert call(people, who, "post", f"/api/recordings/{rec['id']}/tags", {"tag_id": tag})[0] == 200
        call(people, who, "put", f"/api/v1/recordings/{rec['id']}/notes", {"notes": f"notes of {who}"})
    assert call(people, "owner", "delete", f"/api/internal-shares/{share}")[0] == 200
    assert tags_on(rec) == {people["tag"], tags["member"], tags["editor"], tags["owner"]}
    call(people, "admin", "delete", f"/api/admin/groups/{people['group']}/members/{people['member']}")
    try:
        assert people["member"] not in seen_by(rec)
        assert tags_on(rec) == {people["tag"], tags["editor"], tags["owner"]}
        with app.app_context():
            assert SharedRecordingState.query.filter_by(
                recording_id=rec["id"], user_id=people["viewer"]).one().personal_notes == "notes of viewer"
    finally:
        with app.app_context():
            if not GroupMembership.query.filter_by(group_id=people["group"], user_id=people["member"]).count():
                db.session.add(GroupMembership(group_id=people["group"], user_id=people["member"], role="member"))
                db.session.commit()


def test_the_migration_settles_the_personal_tags(people, rec):  # noqa: F811
    from src.init_db import _settle_recording_tag_origin
    tags = {who: personal(people, who) for who in ("owner", "viewer", "stranger")}
    for tag in tags.values():
        put_on(rec, tag, None)

    def origins():
        with app.app_context():
            return {a.tag_id: a.applied_by_owner for a in RecordingTag.query.filter_by(recording_id=rec["id"])}

    for _ in range(2):  # a second run changes nothing
        with app.app_context():
            _settle_recording_tag_origin(db.engine, app)
        assert origins() == {people["tag"]: None, tags["owner"]: True, tags["viewer"]: False}


@pytest.mark.parametrize("case,settled", [
    ("no share", True), ("own admin", True), ("share of the tag", True), ("younger share", True),
    ("view share", True), ("share of a member", False), ("share of a stranger", False),
    ("older share, now of the tag", False), ("older edit share", False), ("undated tag", False),
    ("ended share", False), ("ended long ago", False), ("ended share of a member", False), ("owner no member", None)])
def test_the_migration_settles_a_group_tag_nobody_else_could_have_added(people, rec, case, settled):  # noqa: F811
    from datetime import timedelta
    from src.init_db import _settle_group_tag_origin
    from src.models import RecordingTombstone
    from tests.support import make_user
    day = datetime(2026, 6, 1)
    with app.app_context():
        for model in (RecordingTombstone, SharedRecordingState):  # of an earlier recording with this id (SQLite)
            model.query.filter_by(recording_id=rec["id"]).delete()
        admin, member = make_user("sbadm").id, make_user("sbmem").id
        group = Group(name="sb-" + secrets.token_hex(4))
        db.session.add(group)
        db.session.flush()
        tag = Tag(name="sb-" + secrets.token_hex(4), user_id=admin, group_id=group.id, retention_days=1)
        db.session.add(tag)
        db.session.flush()
        for user, role in ((admin, "admin"), (member, "member"), (people["owner"], "admin")):
            if case == "owner no member" and user == people["owner"]:
                continue
            db.session.add(GroupMembership(group_id=group.id, user_id=user, role=role))
        db.session.add(RecordingTag(recording_id=rec["id"], tag_id=tag.id, order=9,
                                    added_at=None if case == "undated tag" else day))

        def share(user, days, can_edit=True, source=None):
            db.session.add(InternalShare(
                recording_id=rec["id"], owner_id=people["owner"], shared_with_user_id=user, can_edit=can_edit,
                created_at=day + timedelta(days=days), source_tag_id=source,
                source_type="group_tag" if source else "manual"))
        if case == "share of the tag":
            share(admin, 0, source=tag.id)
        elif case == "younger share":
            share(admin, 1)
        elif case == "view share":
            share(admin, -1, can_edit=False)
        elif case == "share of a member":  # an admin at the time, or a bulk change before v0.10.20
            share(member, -1)
        elif case == "share of a stranger":
            share(people["stranger"], -1)
        elif case == "older share, now of the tag":
            share(admin, -1, source=tag.id)
        elif case in ("older edit share", "undated tag"):
            share(admin, -1)
        elif case.startswith("ended share"):
            db.session.add(RecordingTombstone(recording_id=rec["id"], user_id=member if "member" in case else admin, deleted_at=day,
                                              reason="access_revoked"))
        elif case == "ended long ago":
            db.session.add(SharedRecordingState(recording_id=rec["id"], user_id=admin))
        db.session.commit()
        tag_id = tag.id
    for _ in range(2):  # a second run changes nothing
        with app.app_context():
            _settle_group_tag_origin(db.engine, app)
            row = db.session.get(RecordingTag, (rec["id"], tag_id))
            assert row.applied_by_owner is (True if settled else None)
    with app.app_context():
        SharedRecordingState.query.filter_by(user_id=admin).delete()
        RecordingTombstone.query.filter(RecordingTombstone.user_id.in_([admin, member])).delete(
            synchronize_session=False)
        InternalShare.query.filter(InternalShare.shared_with_user_id.in_([admin, member, people["stranger"]])).delete(
            synchronize_session=False)
        db.session.commit()


# --- deleting a user, deleting a group ---------------------------------------------------------------

def test_deleting_a_user_ends_the_whole_chain_below(people, rec):  # noqa: F811
    from tests.support import make_user
    with app.app_context():
        b, c, d, e = (make_user("sb" + x).id for x in "bcde")
        for giver, taker in ((people["owner"], b), (b, c), (c, d), (people["owner"], e)):
            db.session.add(InternalShare(recording_id=rec["id"], owner_id=giver, shared_with_user_id=taker,
                                         can_reshare=True))
        db.session.commit()
    before = seen_by(rec)
    assert call(people, "admin", "delete", f"/admin/users/{b}")[0] == 200
    assert before - seen_by(rec) == {b, c, d}
    with app.app_context():
        assert db.session.get(User, b) is None
        owner = people["owner"]
        shares = {s.shared_with_user_id: s.owner_id for s in InternalShare.query.filter_by(recording_id=rec["id"])}
        for user in shares:  # every share leads back to the owner
            while user != owner:
                user = shares[user]


def test_deleting_a_group_deletes_its_tags_and_folders(people, rec):  # noqa: F811
    group, tag, folder = make_group(people, "editor", ["owner"], protect_from_deletion=True)
    put_on(rec, tag, True)
    put_in(rec, folder)
    with app.app_context():
        lone = Recording(user_id=people["owner"], title="No protection", status="COMPLETED")
        exempt_by_folder = Recording(user_id=people["viewer"], title="Folder", status="COMPLETED", folder_id=folder)
        not_bound = Recording(user_id=people["viewer"], title="Tag of others", status="COMPLETED")
        db.session.add_all([lone, exempt_by_folder, not_bound])
        db.session.flush()
        db.session.add(RecordingTag(recording_id=not_bound.id, tag_id=tag, order=1, applied_by_owner=False))
        db.session.commit()
        ids = [lone.id, exempt_by_folder.id, not_bound.id]
    assert call(people, "admin", "delete", f"/api/admin/groups/{group}")[0] == 200
    with app.app_context():
        assert db.session.get(Group, group) is None
        assert db.session.get(Tag, tag) is None and db.session.get(Folder, folder) is None
        assert RecordingTag.query.filter_by(tag_id=tag).count() == 0
        r = db.session.get(Recording, rec["id"])
        assert r is not None and r.folder_id is None
        # What the group alone protected stays protected, by the owner's own switch
        assert r.deletion_exempt is True
        assert [bool(db.session.get(Recording, i).deletion_exempt) for i in ids] == [False, True, False]


# --- the same answer on the web and API v1 -------------------------------------------------------------

@pytest.mark.parametrize("color,ok", [("#3B82F6", True), (None, True), ("#fff", None), ("red", False),
                                      ("url(https://example.invalid/x)", False), (7, False), ("", None)])
def test_tag_colors_are_checked_alike_on_the_web_and_api_v1(people, rec, color, ok):  # noqa: F811
    tag = personal(people, "owner", color="#111111")

    def statuses(method, web, v1):
        return [call(people, "owner", method, url, {"name": "sb-" + secrets.token_hex(4), "color": color})[0]
                for url in (web, v1)]

    created = statuses("post", "/api/tags", "/api/v1/tags")
    changed = statuses("put", f"/api/tags/{tag}", f"/api/v1/tags/{tag}")
    assert (created[0] < 300) == (created[1] < 300) and changed[0] == changed[1], (created, changed)
    if ok is not None:
        assert (created[1] < 300, changed[1] < 300) == (ok, ok)


def test_the_v1_patch_answers_with_the_folder_the_caller_sees(people, rec):  # noqa: F811
    folder = personal(people, "owner", Folder)
    put_in(rec, folder)
    url = f"/api/v1/recordings/{rec['id']}"
    assert call(people, "editor", "patch", url, {"title": "T"})[1]["recording"]["folder_id"] is None
    assert call(people, "owner", "patch", url, {"title": "T"})[1]["recording"]["folder_id"] == folder


def test_an_editors_summary_keeps_the_owners_prompt_variables(people, rec):  # noqa: F811
    """The editor is not shown them, so a request without them does not clear them."""
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        r.prompt_variables = {"agenda": "owner", "place": "owner"}
        db.session.commit()
    url = f"/recording/{rec['id']}/reprocess_summary"

    def stored(who, variables):
        assert call(people, who, "post", url, {"prompt_variables": variables})[0] < 300
        with app.app_context():
            r = db.session.get(Recording, rec["id"])
            r.status, values = "COMPLETED", r.prompt_variables
            r.summary = "The budget."
            db.session.commit()
            return values

    assert stored("editor", {}) == {"agenda": "owner", "place": "owner"}
    assert stored("editor", {"agenda": "editor"}) == {"agenda": "editor", "place": "owner"}
    assert stored("owner", {"agenda": "new"}) == {"agenda": "new"}


# --- a tag or folder that goes for a reason the owner did not choose -----------------------------

@pytest.mark.parametrize("settings,exempt", [
    ({"protect_from_deletion": True}, True), ({"retention_days": -1}, True), ({"retention_days": 365}, True),
    ({"retention_days": 7}, False), ({}, False)])
@pytest.mark.parametrize("how", ["group", "account", "personal"])
def test_no_recording_is_deleted_earlier_when_a_group_tag_goes(people, rec, how, settings, exempt, monkeypatch):  # noqa: F811
    monkeypatch.setattr(retention, "GLOBAL_RETENTION_DAYS", 30, raising=False)
    group, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=False, **settings)
    put_on(rec, tag, True)
    if how == "account":
        with app.app_context():
            maker = User(username="sb" + secrets.token_hex(4), email=f"{secrets.token_hex(6)}@local.test", password="x")
            db.session.add(maker)
            db.session.flush()
            db.session.get(Tag, tag).user_id = maker.id
            db.session.commit()
            url = f"/admin/users/{maker.id}"
        assert call(people, "admin", "delete", url)[0] == 200
    elif how == "group":
        assert call(people, "admin", "delete", f"/api/admin/groups/{group}")[0] == 200
    else:
        assert call(people, "admin", "put", f"/api/tags/{tag}", {"group_id": None})[0] == 200
    assert tag not in tags_on(rec)
    with app.app_context():
        assert bool(db.session.get(Recording, rec["id"]).deletion_exempt) is exempt


def test_the_shares_of_a_group_tag_end_with_the_account_that_made_it(people, rec):  # noqa: F811
    group, tag, _ = make_group(people, "admin", ["owner"], auto_share_on_apply=True)
    with app.app_context():
        maker, reader = (User(username="sb" + secrets.token_hex(4), email=f"{secrets.token_hex(6)}@local.test",
                              password="x") for _ in range(2))
        db.session.add_all([maker, reader])
        db.session.flush()
        db.session.get(Tag, tag).user_id = maker.id
        db.session.add(GroupMembership(group_id=group, user_id=reader.id, role="member"))
        db.session.add(InternalShare(recording_id=rec["id"], owner_id=people["owner"], shared_with_user_id=reader.id,
                                     source_type="group_tag", source_tag_id=tag))
        db.session.commit()
        maker_id, reader_id = maker.id, reader.id
    put_on(rec, tag, True)
    assert reader_id in seen_by(rec)
    assert call(people, "admin", "delete", f"/admin/users/{maker_id}")[0] == 200
    assert reader_id not in seen_by(rec)


@pytest.mark.parametrize("url", ["/api/recordings/{}/tags", "/api/v1/recordings/{}/tags"])
def test_the_owner_takes_over_a_protecting_tag_someone_else_put_on(people, rec, url):  # noqa: F811
    _, tag, _ = make_group(people, "editor", ["owner"], protect_from_deletion=True)
    put_on(rec, tag, False)
    assert kept(rec)[0] is False
    body = {"tag_id": tag}
    assert call(people, "owner", "post", url.format(rec["id"]), body)[0] == 200
    assert kept(rec)[0] is True


def test_a_webhook_hears_of_a_personal_tag_only_from_its_owner(people, rec):  # noqa: F811
    group, shared_tag, _ = make_group(people, "editor", ["owner"], auto_share_on_apply=False)
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["viewer"]).one()
        hooks = {}
        for who in ("owner", "viewer", "editor"):
            hook = Webhook(user_id=people[who], name="sb", url="https://example.invalid/", secret="s", enabled=True,
                           include_shared=True, events=json.dumps(["recording.updated"]))
            db.session.add(hook)
            db.session.flush()
            hooks[hook.id] = who
        db.session.commit()

    def told():
        with app.app_context():
            rows = WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(hooks)).all()
            result = {hooks[d.webhook_id] for d in rows if "tags" in json.loads(d.payload)["data"]["fields_changed"]}
            for d in rows:
                assert json.loads(d.payload)["data"]["fields_changed"]
                db.session.delete(d)
            db.session.commit()
            return result

    url = f"/api/recordings/{rec['id']}/tags"
    with patch("src.services.webhook_dispatch._global_enabled", return_value=True):
        for who in ("owner", "viewer"):
            tag = personal(people, who)
            assert call(people, who, "post", url, {"tag_id": tag})[0] == 200
            assert told() == {who}
            assert call(people, who, "delete", f"{url}/{tag}")[0] == 200
            assert told() == {who}
        assert call(people, "owner", "post", url, {"tag_id": shared_tag})[0] == 200
        assert told() == {"owner", "viewer", "editor"}


# --- the interface offers what the server accepts ----------------------------------------------------

@pytest.mark.parametrize("who", ["owner", "viewer", "editor", "resharer", "gadmin", "member"])
def test_every_offered_tag_and_folder_is_accepted_and_no_other(people, rec, who):  # noqa: F811
    """GET /options against the answers of the routes that make the change."""
    url = f"/api/recordings/{rec['id']}"
    own_tag, own_folder = personal(people, who), personal(people, who, Folder)
    asked = {own_tag}, {own_folder, None}
    for settings in ({"auto_share_on_apply": True}, {"protect_from_deletion": True}):
        for admin, members in ((who, ["target"]), ("target", [who]), ("target", [])):
            _, tag, folder = make_group(people, admin, members, **settings)
            asked[0].add(tag)
            asked[1].add(folder)
    with app.app_context():
        held = next(iter(asked[0] - {own_tag}))
    put_on(rec, held, True)

    def reset():
        with app.app_context():
            RecordingTag.query.filter(RecordingTag.recording_id == rec["id"], RecordingTag.tag_id.in_(
                asked[0])).delete(synchronize_session=False)
            before = InternalShare.query.filter(InternalShare.recording_id == rec["id"],
                                                InternalShare.id.notin_(shares))
            before.delete(synchronize_session=False)
            db.session.commit()
        put_on(rec, held, True)
        put_in(rec, None)

    with app.app_context():
        shares = [s.id for s in InternalShare.query.filter_by(recording_id=rec["id"])]
    status, offered = call(people, who, "get", f"{url}/options")
    assert status == 200
    for tag in asked[0] - {held}:
        ok = call(people, who, "post", f"{url}/tags", {"tag_id": tag})[0] == 200
        assert ok == (tag in offered["tag_ids"]), tag
        reset()
    assert held not in offered["tag_ids"]
    if held in offered["removable_tag_ids"]:
        assert call(people, who, "delete", f"{url}/tags/{held}")[0] == 200
        reset()
    else:
        assert call(people, who, "delete", f"{url}/tags/{held}")[0] in (403, 404)
    for folder in asked[1]:
        ok = call(people, who, "put", f"{url}/folder", {"folder_id": folder})[0] == 200
        assert ok == (offered["no_folder"] if folder is None else folder in offered["folder_ids"]), folder
        reset()


def test_the_options_do_not_reveal_a_folder_the_caller_cannot_see(people, rec):  # noqa: F811
    url = f"/api/recordings/{rec['id']}/options"
    without = call(people, "editor", "get", url)
    put_in(rec, personal(people, "owner", Folder))
    assert call(people, "editor", "get", url) == without


def test_a_group_folder_the_caller_sees_but_does_not_administer_cannot_be_left(people, rec):  # noqa: F811
    _, _, folder = make_group(people, "owner", ["editor"])
    put_in(rec, folder)
    with app.app_context():
        InternalShare.query.filter_by(recording_id=rec["id"], shared_with_user_id=people["editor"]).update(
            {"source_type": "group_folder", "source_folder_id": folder})
        db.session.commit()
    url = f"/api/recordings/{rec['id']}"
    assert call(people, "editor", "get", f"{url}/options")[1]["no_folder"] is False
    assert call(people, "editor", "put", f"{url}/folder", {"folder_id": None})[0] == 403


def test_options_of_a_recording_are_hidden_from_a_stranger(people, rec):  # noqa: F811
    assert call(people, "stranger", "get", f"/api/recordings/{rec['id']}/options")[0] == 404
