"""Every entry point gives the same access answer (src/services/recording_access.py).

One recording, owned by `owner`, is seen by eight people:

    owner      owns it
    editor     manual share with can_edit
    viewer     manual share, view only
    resharer   manual share with can_reshare, no can_edit
    member     member of a group whose sharing tag is on it (group_tag share, view)
    gadmin     admin of that group (group_tag share, edit)
    admin      site admin without a share
    stranger   nobody to it

For each action (view, edit, reprocess, reshare, own, delete) a table of
routes, web and API v1, is asked by each person. Every route of an action
gives each person the same answer: allowed (any status but 403 and 404),
403 (sees the recording, may not do it) or 404 (does not see it). A site
admin has no bypass; the one exception is the API v1 delete (#581).

The listing paths (web list, Shared with me, API v1 list, Inquire scope,
webhook recipients) and the queued jobs (trim, deferred summary) are asked
the same question at the end.

SHARED-DB: users, the group, the tag, tokens, recordings and what the
requests wrote are removed afterwards.
"""

import os
import secrets
import sys
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (APIToken, Event, Group, GroupMembership, InternalShare, ProcessingJob, Recording,
                        RecordingTag, Share, SharedRecordingState, Tag, User)
from src.services import recording_access as access
from src.services.job_queue import job_queue
from src.utils.token_auth import hash_token

app.config["WTF_CSRF_ENABLED"] = False

PEOPLE = ("owner", "editor", "viewer", "resharer", "member", "gadmin", "admin", "stranger")
OK, DENIED, HIDDEN = "ok", 403, 404

# Who may do what (recording_access module docstring)
EXPECTED = {
    "view":      dict(owner=OK, editor=OK, viewer=OK, resharer=OK, member=OK, gadmin=OK, admin=HIDDEN, stranger=HIDDEN),
    "edit":      dict(owner=OK, editor=OK, viewer=DENIED, resharer=DENIED, member=DENIED, gadmin=OK,
                      admin=HIDDEN, stranger=HIDDEN),
    "reshare":   dict(owner=OK, editor=DENIED, viewer=DENIED, resharer=OK, member=DENIED, gadmin=DENIED,
                      admin=HIDDEN, stranger=HIDDEN),
    "own":       dict(owner=OK, editor=DENIED, viewer=DENIED, resharer=DENIED, member=DENIED, gadmin=DENIED,
                      admin=HIDDEN, stranger=HIDDEN),
    "delete":    dict(owner=OK, editor=DENIED, viewer=DENIED, resharer=DENIED, member=DENIED, gadmin=DENIED,
                      admin=HIDDEN, stranger=HIDDEN),
}
EXPECTED["reprocess"] = EXPECTED["edit"]
# The one admin right: deleting through API v1, any recording (#581)
API_DELETE = dict(EXPECTED["delete"], admin=OK)

# action: [(path name, method, url, json body)]. {id} is the recording,
# {event} an event of it.
ROUTES = {
    "view": [
        ("web_detail", "get", "/api/recordings/{id}", None),
        ("web_status", "get", "/recording/{id}/status", None),
        ("web_download_transcript", "get", "/recording/{id}/download/transcript", None),
        ("web_download_summary", "get", "/recording/{id}/download/summary?format=md", None),
        ("web_events", "get", "/api/recording/{id}/events", None),
        ("web_events_ics", "get", "/api/recording/{id}/events/ics", None),
        ("web_event_ics", "get", "/api/event/{event}/ics", None),
        ("web_speaker_suggestions", "get", "/speakers/suggestions/{id}", None),
        ("web_toggle_inbox", "post", "/recording/{id}/toggle_inbox", None),
        ("web_save_notes", "post", "/save", {"id": "{id}", "notes": "mine"}),
        ("v1_detail", "get", "/api/v1/recordings/{id}", None),
        ("v1_transcript", "get", "/api/v1/recordings/{id}/transcript", None),
        ("v1_summary", "get", "/api/v1/recordings/{id}/summary", None),
        ("v1_notes", "get", "/api/v1/recordings/{id}/notes", None),
        ("v1_notes_put", "put", "/api/v1/recordings/{id}/notes", {"notes": "mine"}),
        ("v1_flag_patch", "patch", "/api/v1/recordings/{id}", {"is_inbox": False}),
        ("v1_status", "get", "/api/v1/recordings/{id}/status", None),
        ("v1_events", "get", "/api/v1/recordings/{id}/events", None),
        ("v1_speakers", "get", "/api/v1/recordings/{id}/speakers", None),
        ("v1_external_refs", "get", "/api/v1/recordings/{id}/external-refs", None),
        ("v1_chat", "post", "/api/v1/recordings/{id}/chat", {"message": "What was decided?"}),
    ],
    "edit": [
        ("web_save_title", "post", "/save", {"id": "{id}", "title": "New title"}),
        ("web_update_transcription", "post", "/recording/{id}/update_transcription",
         {"transcription": "Edited text"}),
        ("web_tags_reorder", "put", "/api/recordings/{id}/tags/reorder", {"tag_ids": []}),
        ("web_folder_remove", "delete", "/api/recordings/{id}/folder", None),
        ("web_trim_status", "get", "/api/recordings/{id}/trim", None),
        ("web_reset_status", "post", "/recording/{id}/reset_status", None),
        ("web_event_delete", "delete", "/api/event/{event}", None),
        ("v1_title_patch", "patch", "/api/v1/recordings/{id}", {"title": "New title"}),
        ("v1_summary_put", "put", "/api/v1/recordings/{id}/summary", {"summary": "New summary"}),
    ],
    "reprocess": [
        ("web_reprocess_summary", "post", "/recording/{id}/reprocess_summary", {}),
        ("web_generate_summary", "post", "/recording/{id}/generate_summary", {}),
        ("web_regenerate_title", "post", "/recording/{id}/regenerate_title", None),
        ("v1_summarize", "post", "/api/v1/recordings/{id}/summarize", {}),
        ("v1_regenerate_title", "post", "/api/v1/recordings/{id}/regenerate_title", None),
    ],
    "reshare": [
        ("web_shares_internal", "get", "/api/recordings/{id}/shares-internal", None),
        ("web_share_internal", "post", "/api/recordings/{id}/share-internal", {"user_ids": ["{target}"]}),
    ],
    "own": [
        ("web_public_share_get", "get", "/api/recording/{id}/share", None),
        ("v1_public_shares", "get", "/api/v1/recordings/{id}/shares", None),
        ("web_deletion_exempt", "post", "/api/recordings/{id}/toggle_deletion_exempt", None),
        ("web_process_chunks", "post", "/api/recording/{id}/process_chunks", None),
        ("web_trim", "post", "/api/recordings/{id}/trim", {"start": 0, "end": 1}),
        ("web_delete_audio", "post", "/recording/{id}/delete_audio", None),
        ("v1_delete_audio", "post", "/api/v1/recordings/{id}/delete-audio", None),
    ],
    "delete": [
        ("web_delete", "delete", "/recording/{id}", None),
        ("v1_delete", "delete", "/api/v1/recordings/{id}", None),
    ],
}

CASES = [(action, name, method, url, body, who)
         for action, routes in ROUTES.items() for name, method, url, body in routes for who in PEOPLE]


@pytest.fixture(scope="module")
def people():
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


@pytest.fixture
def rec(people):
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


def _fill(value, people, rec):
    if isinstance(value, str):
        out = value.format(id=rec["id"], event=rec["event"], target=people["target"])
        return int(out) if value in ("{id}", "{target}") else out
    if isinstance(value, list):
        return [_fill(v, people, rec) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, people, rec) for k, v in value.items()}
    return value


def _call(people, rec, who, method, url, body):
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
            patch("src.api.recordings.process_recording_chunks", return_value=True), \
            patch("src.services.retention.remove_recording_audio",
                  side_effect=lambda r: setattr(r, "audio_deleted_at", datetime.utcnow())), \
            patch("src.services.recording_deletion.delete_recording_completely"), \
            patch("src.services.recording_deletion.cleanup_orphaned_speakers_quietly"), \
            patch.object(job_queue, "enqueue", return_value=7), \
            app.test_client() as c:
        kwargs = {"headers": {"Authorization": f"Bearer {people['tokens'][who]}"}}
        if body is not None:
            kwargs["json"] = _fill(body, people, rec)
        r = getattr(c, method)(_fill(url, people, rec), **kwargs)
    return r.status_code, r.get_data()[:300].decode("utf-8", "replace")


def _outcome(status):
    return status if status in (DENIED, HIDDEN) else OK


@pytest.mark.parametrize("action,name,method,url,body,who", CASES,
                         ids=[f"{c[0]}-{c[1]}-{c[5]}" for c in CASES])
def test_every_route_of_an_action_gives_each_person_the_same_answer(people, rec, action, name, method, url,
                                                                     body, who):
    expected = (API_DELETE if name == "v1_delete" else EXPECTED[action])[who]
    status, text = _call(people, rec, who, method, url, body)
    assert status < 500, (status, text)
    assert _outcome(status) == expected, (status, text)


def test_the_owner_answers_what_the_routes_answer(people, rec):
    """recording_access.decide for each person and action, the table above."""
    want = {OK: None, DENIED: access.DENIED, HIDDEN: access.NOT_FOUND}
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        for action, table in EXPECTED.items():
            if action in ("own", "reshare"):
                continue  # every effect of WHO["owner"] and WHO["resharer"] below
            for who, expected in table.items():
                user = db.session.get(User, people[who])
                assert access.decide(user, recording, action) == want[expected], (action, who)
        admin = db.session.get(User, people["admin"])
        assert access.decide(admin, recording, access.DELETE, access.API) is None


# The effects by who may cause them, as people of the table above. A new effect,
# or another answer to who may cause one, is a decision: change this on purpose.
WHO = {
    "viewer": ("view", {"view", "play", "ask_model", "own_state", "personal_tag"}),
    "editor": ("edit", {"edit", "name_speakers", "order_tags", "delete_event", "reprocess", "reset", "see_trim",
                        "group_tag", "move"}),
    "resharer": ("reshare", {"see_shares", "share_user", "share_group"}),
    "owner": ("own", {"trim", "end_job", "unshare_group", "public_link", "keeping", "add_file", "remove_file",
                      "merge", "index", "delete_audio"}),
    "owner_or_api_admin": ("delete", {"delete"}),
}
# Asked with a share or a job; shown by the tests that follow
WITH_FACTS = {"share_maker": {"change_share"}, "share_maker_or_owner": {"lower_share"}, "link_maker": {"change_link"},
              "job_starter": {"own_job"}}


def test_every_effect_is_for_the_people_named_here(people, rec):
    want = {**{who: effects for who, (_, effects) in WHO.items()}, **WITH_FACTS}
    got = {}
    for effect, rule in access.EFFECTS.items():
        got.setdefault(rule.who.__name__, set()).add(effect)
    assert got == want
    answers = {OK: None, DENIED: access.DENIED, HIDDEN: access.NOT_FOUND}
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        users = {who: db.session.get(User, people[who]) for who in PEOPLE}
        for action, effects in WHO.values():
            for effect in effects:
                for who, expected in EXPECTED[action].items():
                    assert access.decide(users[who], recording, effect) == answers[expected], (effect, who)
                    assert access.can(users[who], recording, effect) == (expected == OK), (effect, who)
                    assert access.decide(users[who], None, effect) == access.NOT_FOUND


def test_deleting_follows_the_setting(people, rec):
    with app.app_context(), patch("src.services.recording_deletion.users_can_delete", return_value=False):
        recording = db.session.get(Recording, rec["id"])
        owner, viewer, admin = (db.session.get(User, people[who]) for who in ("owner", "viewer", "admin"))
        for effect in ("delete", "delete_audio"):
            assert access.decide(owner, recording, effect) == access.NOT_ALLOWED
            assert access.decide(owner, recording, effect, may_delete=True) is None
            assert access.decide(viewer, recording, effect) == access.DENIED
        assert access.decide(admin, recording, "delete", access.API) is None


def test_the_maker_of_a_share_and_the_owner_control_it(people, rec):
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        users = {who: db.session.get(User, people[who]) for who in PEOPLE}
        by_hand = InternalShare(recording_id=rec["id"], owner_id=people["resharer"], source_type="manual")
        by_group = InternalShare(recording_id=rec["id"], owner_id=people["owner"], source_type="group_tag")
        for share, change, lower in ((by_hand, {"resharer"}, {"resharer", "owner"}), (by_group, set(), {"owner"})):
            assert {w for w, u in users.items() if access.can(u, recording, "change_share", share=share)} == change
            assert {w for w, u in users.items() if access.can(u, recording, "lower_share", share=share)} == lower
        link = Share(recording_id=rec["id"], user_id=people["owner"])
        assert {w for w, u in users.items() if access.can(u, None, "change_link", share=link)} == {"owner"}
        job = ProcessingJob(recording_id=rec["id"], user_id=people["editor"])
        assert {w for w, u in users.items() if access.can(u, None, "own_job", job=job)} == {"editor", "admin"}


@pytest.mark.parametrize("ask", [
    lambda: access.decide(1, None, "edit_everything"), lambda: access.can(1, None, "edit_everything"),
    lambda: access.find(None, 1, "edit_everything"), lambda: access.scope_refusal("edit_everything")])
def test_an_unknown_effect_is_an_error(ask):
    with app.app_context(), pytest.raises(RuntimeError, match="edit_everything"):
        ask()


# --- lists, Inquire and webhooks -------------------------------------------------

LISTED = {"owner", "editor", "viewer", "resharer", "member", "gadmin"}


def _listed_by_route(people, who, url, key):
    with app.test_client() as c:
        r = c.get(url, headers={"Authorization": f"Bearer {people['tokens'][who]}"})
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    body = r.get_json()
    items = body if key is None else body[key]
    return {item["id"] for item in items}


LIST_PATHS = [
    ("web_list", "/api/recordings?per_page=100", "recordings"),
    ("v1_list_all", "/api/v1/recordings?scope=all&per_page=100", "recordings"),
]


@pytest.mark.parametrize("who", PEOPLE)
@pytest.mark.parametrize("path,url,key", LIST_PATHS, ids=[p[0] for p in LIST_PATHS])
def test_every_list_shows_the_recording_to_the_same_people(people, rec, who, path, url, key):
    assert (rec["id"] in _listed_by_route(people, who, url, key)) == (who in LISTED)


@pytest.mark.parametrize("who", PEOPLE)
def test_shared_with_me_lists_it_for_every_recipient(people, rec, who):
    got = rec["id"] in _listed_by_route(people, who, "/api/recordings/shared-with-me", None)
    assert got == (who in LISTED - {"owner"})


@pytest.mark.parametrize("who", PEOPLE)
def test_inquire_and_search_scope_follow_the_lists(people, rec, who):
    from src.services.inquire_agent import resolve_allowed_recording_ids
    with app.app_context():
        assert (rec["id"] in access.get_accessible_recording_ids(people[who])) == (who in LISTED)
        assert (rec["id"] in resolve_allowed_recording_ids(people[who], {})) == (who in LISTED)
        listed = {r.id for r in Recording.query.filter(access.listed_condition(people[who], "all"))}
        assert (rec["id"] in listed) == (who in LISTED)


# (status, transcript, completed earlier, listed for recipients): hidden
# only before its first transcript (status in TRANSCRIPT_NOT_READY_STATUSES,
# no transcript, never completed)
LIST_STATES = [
    ("COMPLETED", "We discussed the budget.", True, True),
    ("QUEUED", None, False, False),
    ("PROCESSING", None, False, False),
    ("STITCHING", None, False, False),
    ("PROCESSING", "An earlier transcript.", False, True),
    ("QUEUED", "An earlier transcript.", False, True),
    # a transcription reprocess of a recording that completed earlier stays listed
    ("QUEUED", None, True, True),
    ("PROCESSING", None, True, True),
    ("SUMMARIZING", "We discussed the budget.", True, True),
    ("FAILED", None, False, True),
]


def _listed_everywhere(people, who, rec_id):
    """{list path: whether rec_id is in it} for one person."""
    from src.services.inquire_agent import resolve_allowed_recording_ids
    got = {
        "web_list": rec_id in _listed_by_route(people, who, "/api/recordings?per_page=100", "recordings"),
        "v1_list_all": rec_id in _listed_by_route(people, who, "/api/v1/recordings?scope=all&per_page=100",
                                                  "recordings"),
    }
    if who != "owner":
        got["shared_with_me"] = rec_id in _listed_by_route(people, who, "/api/recordings/shared-with-me", None)
    with app.app_context():
        got["accessible_ids"] = rec_id in access.get_accessible_recording_ids(people[who])
        got["inquire_scope"] = rec_id in resolve_allowed_recording_ids(people[who], {})
    return got


@pytest.mark.parametrize("status,transcript,completed,listed", LIST_STATES,
                         ids=[f"{s}-{'transcript' if t else 'none'}{'-completed' if c else ''}"
                              for s, t, c, _l in LIST_STATES])
def test_every_list_path_hides_a_shared_recording_only_before_its_first_transcript(people, rec, status,
                                                                                   transcript, completed, listed):
    with app.app_context():
        r = db.session.get(Recording, rec["id"])
        r.status, r.transcription = status, transcript
        r.completed_at = datetime(2026, 11, 30, 9, 0) if completed else None
        db.session.commit()
    for who in PEOPLE:
        want = who == "owner" or (who in LISTED and listed)
        got = _listed_everywhere(people, who, rec["id"])
        assert got == {path: want for path in got}, (who, got)
    # Hidden from the lists, it still opens by id
    status_code, _ = _call(people, rec, "viewer", "get", "/api/recordings/{id}", None)
    assert status_code == 200


def test_the_lists_agree_with_the_table(people, rec):
    from src.services.job_actions import listed_jobs_condition, may_end
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        db.session.add_all([ProcessingJob(recording_id=rec["id"], user_id=people[who], job_type=kind, status="failed")
                            for who, kind in (("owner", "transcribe"), ("editor", "summarize"))])
        db.session.commit()
        jobs = ProcessingJob.query.filter_by(recording_id=rec["id"]).all()
        for who in PEOPLE:
            user = db.session.get(User, people[who])

            def found(condition):
                return Recording.query.filter(Recording.id == rec["id"], condition).count() == 1
            assert found(access.listed_condition(user, "all")) == access.can(user, recording, "view"), who
            assert found(access.owned_condition(user)) == access.can(user, recording, "trim"), who
            assert (access.allowed_ids([recording], user, "edit") == {rec["id"]}) == access.can(user, recording, "edit")
            if who != "admin":  # an administrator lists the jobs of others in the administration
                listed = ProcessingJob.query.filter(ProcessingJob.recording_id == rec["id"],
                                                    listed_jobs_condition(user)).all()
                assert {j.id for j in listed} == {j.id for j in jobs if may_end(user, j)}, who


def test_webhooks_and_the_change_feed_reach_the_recipients(people, rec):
    with app.app_context():
        recipients = set(access.recipient_ids(rec["id"]))
    assert recipients == {people[k] for k in LISTED - {"owner"}}


# --- queued jobs -------------------------------------------------------------------

@pytest.mark.parametrize("who", PEOPLE)
def test_a_queued_trim_runs_for_the_owner_only(people, rec, who):
    from src.services.recording_trim import _requester_may_trim
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        assert _requester_may_trim(recording, {"user_id": people[who]}) == (EXPECTED["own"][who] == OK)


@pytest.mark.parametrize("who", PEOPLE)
def test_a_deferred_summary_runs_for_the_people_who_may_reprocess(people, rec, who):
    from src.services import reprocessing
    with app.app_context():
        recording = db.session.get(Recording, rec["id"])
        recording.follow_up_summary_user_id = people[who]
        db.session.commit()
        with patch.object(reprocessing, "queue_follow_up_summary", return_value=9) as queued:
            result = reprocessing.run_deferred_follow_up_summary(rec["id"])
    assert (result == 9) == (EXPECTED["reprocess"][who] == OK)
    assert queued.called == (EXPECTED["reprocess"][who] == OK)


# --- the decisions of the refactor ---------------------------------------------------

def test_a_recipient_downloads_their_own_notes_not_the_owners(people, rec):
    status, _ = _call(people, rec, "viewer", "get", "/recording/{id}/download/notes", None)
    assert status == 400                                    # no personal notes yet
    _call(people, rec, "viewer", "post", "/save", {"id": "{id}", "notes": "Viewer notes"})
    with patch("src.api.recordings.process_markdown_to_docx") as render:
        status, _ = _call(people, rec, "viewer", "get", "/recording/{id}/download/notes", None)
    assert status == 200
    assert render.call_args.args[1] == "Viewer notes"


def test_with_internal_sharing_off_only_the_owner_sees_it(people, rec):
    with patch("src.app.ENABLE_INTERNAL_SHARING", False), patch("src.api.shares.ENABLE_INTERNAL_SHARING", False):
        for who in PEOPLE:
            status, _ = _call(people, rec, who, "get", "/api/recordings/{id}", None)
            assert _outcome(status) == (OK if who == "owner" else HIDDEN), who


# --- notes: the requesting user's own, never the owner's -------------------------------

def _search_v1(people, who, q, scope="all"):
    with app.test_client() as c:
        r = c.get(f"/api/v1/search?q={q}&scope={scope}&fields=notes",
                  headers={"Authorization": f"Bearer {people['tokens'][who]}"})
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    return r.get_json()["results"]


def _set_personal_notes(people, rec, who, text):
    status, _ = _call(people, rec, who, "post", "/save", {"id": "{id}", "notes": text})
    assert status == 200


@pytest.mark.parametrize("who", sorted(LISTED - {"owner"}))
def test_a_recipient_never_finds_a_word_of_the_owners_notes(people, rec, who):
    """API v1 keyword search and Ambrose's text search, notes field."""
    from src.services.inquire_tools import ToolContext, tool_search_text
    assert _search_v1(people, who, "Owner") == []
    with app.app_context():
        ctx = ToolContext(people[who], {}, {rec["id"]}, {"summaries": True, "notes": True})
        result = tool_search_text(ctx, {"query": "Owner", "fields": ["notes"]})
    assert not [h for h in result.get("results", []) if h.get("recording_id") == rec["id"]], result
    # The owner finds the word in their own notes
    assert {h["recording_id"] for h in _search_v1(people, "owner", "Owner")} == {rec["id"]}


def test_a_recipient_finds_a_word_of_their_own_notes(people, rec):
    from src.services.inquire_tools import ToolContext, tool_search_text
    _set_personal_notes(people, rec, "viewer", "Viewer remembers the forecast")
    assert {h["recording_id"] for h in _search_v1(people, "viewer", "forecast")} == {rec["id"]}
    assert _search_v1(people, "owner", "forecast") == []
    with app.app_context():
        ctx = ToolContext(people["viewer"], {}, {rec["id"]}, {"summaries": True, "notes": True})
        result = tool_search_text(ctx, {"query": "forecast", "fields": ["notes"]})
    hits = [h for h in result.get("results", []) if h.get("recording_id") == rec["id"]]
    assert hits and all("Owner" not in (h.get("snippet") or "") for h in hits), result


def test_ambrose_reports_the_recipients_own_notes(people, rec):
    """get_notes, the metadata and the recording list say what the asking user wrote."""
    from src.services.inquire_tools import (ToolContext, tool_get_notes, tool_get_recording_metadata,
                                            tool_list_recordings)

    def ask(who):
        with app.app_context():
            ctx = ToolContext(people[who], {}, {rec["id"]}, {"summaries": True, "notes": True})
            listed = [r for r in tool_list_recordings(ctx, {})["recordings"] if r["recording_id"] == rec["id"]]
            return (tool_get_notes(ctx, {"recording_id": rec["id"]}),
                    tool_get_recording_metadata(ctx, {"recording_id": rec["id"]}), listed[0])

    notes, meta, listed = ask("viewer")
    assert "error" in notes and "notes" not in notes            # no notes of the viewer yet
    assert meta["has_notes"] is False and listed["has_notes"] is False
    _set_personal_notes(people, rec, "viewer", "Viewer notes")
    notes, meta, listed = ask("viewer")
    assert notes["notes"] == "Viewer notes"
    assert meta["has_notes"] is True and listed["has_notes"] is True
    notes, meta, _listed = ask("owner")
    assert notes["notes"] == "Owner notes" and meta["has_notes"] is True
