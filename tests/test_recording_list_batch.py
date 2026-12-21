"""GET /api/recordings: SQL cost per page and payload parity (D#483).

The paginated list used to run several queries per row while serializing
it. The payload test compares the route against a frozen copy of the
per-row enrichment as it stood before the batching (``_legacy_rows``, which
also exercises the per-row fallback of ``Recording.to_list_dict``), over a
fixture with every kind of row the list serves: owned, shared with and
without edit, editable through a group-admin role, tagged (personal, group,
hidden group), foldered, duplicated (owner-scoped on shared rows) and
inbox / highlighted / archived for the owner and for a recipient. The
inbox, audio-removed and shared-with-me lists, which serialize through the
same to_list_dict, are compared the same way.

The statement tests count every SQL statement of one request and require
the same count for 25 and for 100 rows, under STATEMENT_BOUND; the v1 list
and shared-with-me are held to the same rule.

GET /recordings (the full to_dict of every owned recording), the tag and
folder lists, the Shared Transcripts overview and a single recording's
detail page are compared with frozen copies of their per-row code in the
same way, and held to the same rule.

SHARED-DB: everything is created under fresh users and removed afterwards;
assertions are scoped to this module's viewers.
"""

import json
import os
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import event, select

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.api.folders as folders_module
import src.api.recordings as rec_module
import src.api.shares as shares_module
from src.app import app, db
from src.models import (
    APIToken, Event, ExportTemplate, Folder, Group, GroupMembership, InternalShare, NamingTemplate, Recording,
    RecordingTag, Share, SharedRecordingState, SystemSetting, Tag, User,
)
from src.utils import system_settings
from src.utils.token_auth import hash_token

app.config["WTF_CSRF_ENABLED"] = False

_PREFIX = "lstb"

# Statements for one page, whatever its size: the login user, the two
# access-id queries, the count, the page, tags and folders (one each), the
# viewer's shares, the two share counts, per-user states, owners,
# duplicates, group memberships, tag counts, folder counts and the
# group-admin check. The richest page measured 17 (25 or 100 shared rows
# with group tags, group folders and duplicates); the enable_folders
# setting, read once per page since a recording's folder is hidden while
# folders are off, adds one (21 on the richest page). 22 leaves room for
# a lookup, while one per-row query would add at least 25.
STATEMENT_BOUND = 22


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

@contextmanager
def count_statements():
    """Collect every SQL statement this thread sends to the database inside the block.

    The test client serves the request in the calling thread. Statements of
    background threads (the webhook dispatcher polls the same engine) are
    left out, so a poll during the request does not change the count.
    """
    statements = []
    thread = threading.get_ident()

    def _before(conn, cursor, statement, parameters, context, executemany):
        if threading.get_ident() == thread:
            statements.append(statement)

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _before)


@contextmanager
def sharing_on():
    with patch("src.app.ENABLE_INTERNAL_SHARING", True), \
         patch.object(rec_module, "ENABLE_INTERNAL_SHARING", True), \
         patch.object(shares_module, "ENABLE_INTERNAL_SHARING", True):
        yield


@contextmanager
def attachments_on():
    """Attachments are off on a new install: turned on as an administrator does."""
    with app.app_context():
        row = SystemSetting.query.filter_by(key='enable_attachments').first()
        before = row.value if row else None
        system_settings.save('enable_attachments', 'true')
    try:
        yield
    finally:
        with app.app_context():
            system_settings.save('enable_attachments', before)


@contextmanager
def folders_on():
    real = SystemSetting.get_setting

    def get_setting(key, default_value=None):
        return True if key == 'enable_folders' else real(key, default_value)

    with patch.object(SystemSetting, "get_setting", staticmethod(get_setting)):
        yield


def _user(tag):
    s = uuid.uuid4().hex[:8]
    u = User(username=f"{_PREFIX}{tag}_{s}"[:20], email=f"{_PREFIX}{tag}_{s}@local.test", password="x")
    db.session.add(u)
    db.session.flush()
    return u


def _rec(user, title, marker, **kw):
    kw.setdefault("status", "COMPLETED")
    kw.setdefault("audio_path", "local://lstb/a.mp3")
    rec = Recording(user_id=user.id, title=title, participants=marker,
                    transcription="hello", summary="sum", original_filename="a.mp3", **kw)
    db.session.add(rec)
    db.session.flush()
    return rec


def _tag(rec, tag, order):
    db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id, order=order))


def _share(rec, recipient, **kw):
    share = InternalShare(recording_id=rec.id, owner_id=rec.user_id, shared_with_user_id=recipient.id, **kw)
    db.session.add(share)
    return share


def _cleanup(user_ids, group_ids):
    with app.app_context():
        db.session.rollback()
        rec_ids = [r for (r,) in db.session.query(Recording.id).filter(Recording.user_id.in_(user_ids))]
        if rec_ids:
            for model in (RecordingTag, Share, InternalShare, SharedRecordingState, Event):
                model.query.filter(model.recording_id.in_(rec_ids)).delete(synchronize_session=False)
            Recording.query.filter(Recording.id.in_(rec_ids)).delete(synchronize_session=False)
        Tag.query.filter(Tag.user_id.in_(user_ids)).delete(synchronize_session=False)
        Folder.query.filter(Folder.user_id.in_(user_ids)).delete(synchronize_session=False)
        GroupMembership.query.filter(GroupMembership.user_id.in_(user_ids)).delete(synchronize_session=False)
        if group_ids:
            Group.query.filter(Group.id.in_(group_ids)).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(user_ids)).delete(synchronize_session=False)
        NamingTemplate.query.filter(NamingTemplate.user_id.in_(user_ids)).delete(synchronize_session=False)
        ExportTemplate.query.filter(ExportTemplate.user_id.in_(user_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def _client(user_id):
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return c


def _page(user_id, **params):
    params.setdefault("per_page", 100)
    return _get(user_id, "/api/recordings", **params)


def _get(user_id, path, **params):
    resp = _client(user_id).get(path, query_string=params)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _token(user_id):
    plain = f"tok-{uuid.uuid4().hex}"
    with app.app_context():
        db.session.add(APIToken(user_id=user_id, token_hash=hash_token(plain), name="lstb"))
        db.session.commit()
    return plain


def _v1(token, **params):
    resp = app.test_client().get("/api/v1/recordings", query_string=params,
                                 headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _legacy_rows(viewer_id, ids):
    """The route's per-row enrichment as it was before D#483, verbatim.

    It calls to_list_dict without page lookups, so it also runs the per-row
    fallback that single-row callers keep using.
    """
    from src.app import get_user_recording_status, has_recording_access
    from src.services.recording_state import get_user_archived
    from src.services.recording_deletion import may_delete_recordings

    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        recordings = [db.session.get(Recording, rid) for rid in ids]
        share_map = {}
        for s in InternalShare.query.filter(
            InternalShare.recording_id.in_(ids),
            InternalShare.shared_with_user_id == current_user.id
        ).all():
            share_map[s.recording_id] = s

        enriched_recordings = []
        for recording in recordings:
            rec_dict = recording.to_list_dict(viewer_user=current_user, share_map=share_map)
            is_owner = recording.user_id == current_user.id
            rec_dict['is_owner'] = is_owner
            user_inbox, user_highlighted = get_user_recording_status(recording, current_user)
            rec_dict['is_inbox'] = user_inbox
            rec_dict['is_highlighted'] = user_highlighted
            rec_dict['is_archived'] = get_user_archived(recording, current_user)
            rec_dict['can_edit'] = has_recording_access(recording, current_user, require_edit=True)
            rec_dict['can_delete'] = is_owner and may_delete_recordings(current_user)
            if not is_owner:
                owner = db.session.get(User, recording.user_id)
                rec_dict['owner_username'] = _legacy_owner_username(owner)
                rec_dict['is_shared'] = True
                rec_dict['shared_with_count'] = 0
                rec_dict['public_share_count'] = 0
                share = share_map.get(recording.id)
                if share:
                    rec_dict['share_info'] = {
                        'share_id': share.id,
                        'owner_username': _legacy_owner_username(owner),
                        'can_edit': share.can_edit,
                        'can_reshare': share.can_reshare,
                        'shared_at': share.created_at.isoformat()
                    }
                else:
                    rec_dict['share_info'] = {
                        'can_edit': False,
                        'can_reshare': False
                    }
            else:
                rec_dict['is_shared'] = False
            visible_tags = recording.get_visible_tags(current_user)
            rec_dict['has_group_tags'] = any(tag.is_group_tag for tag in visible_tags)
            enriched_recordings.append(rec_dict)
        return json.loads(json.dumps(enriched_recordings))


def _legacy_plain_rows(viewer_id, ids):
    """/api/inbox_recordings and /api/recordings/audio-removed before D#483."""
    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        return json.loads(json.dumps([db.session.get(Recording, rid).to_list_dict(viewer_user=current_user)
                                      for rid in ids]))


def _legacy_owner_username(owner):
    """The owner's name follows show_usernames_in_ui, as in the shared-with-me list."""
    if not rec_module.SHOW_USERNAMES_IN_UI:
        return None
    return owner.username if owner else "Unknown"


def _legacy_shared_with_me(viewer_id, ids):
    """/api/recordings/shared-with-me before D#483, row by row."""
    SHOW_USERNAMES_IN_UI = shares_module.SHOW_USERNAMES_IN_UI
    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        result = []
        for rid in ids:
            share = InternalShare.query.filter_by(recording_id=rid, shared_with_user_id=viewer_id).one()
            recording = share.recording
            rec_data = recording.to_list_dict(viewer_user=current_user)
            rec_data['is_shared'] = True
            rec_data['owner_username'] = share.owner.username if SHOW_USERNAMES_IN_UI else None
            rec_data['shared_with_count'] = 0
            rec_data['public_share_count'] = 0
            visible_tags = recording.get_visible_tags(current_user)
            rec_data['has_group_tags'] = any(tag.is_group_tag for tag in visible_tags) if visible_tags else False
            rec_data['share_info'] = {
                'share_id': share.id,
                'owner_username': share.owner.username if SHOW_USERNAMES_IN_UI else None,
                'can_edit': share.can_edit,
                'can_reshare': share.can_reshare,
                'shared_at': share.created_at.isoformat()
            }
            result.append(rec_data)
        return json.loads(json.dumps(result))


def _legacy_detail(viewer_id, recording_id):
    """GET /api/recordings/<id> payload before PERF-5, per row."""
    from src.app import get_user_recording_status
    from src.services import recording_access
    from src.services.recording_deletion import delete_refusal
    from src.services.recording_state import get_user_archived

    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        recording = db.session.get(Recording, recording_id)
        rec_dict = recording.to_dict(viewer_user=current_user)
        user_inbox, user_highlighted = get_user_recording_status(recording, current_user)
        rec_dict['is_inbox'] = user_inbox
        rec_dict['is_highlighted'] = user_highlighted
        rec_dict['is_archived'] = get_user_archived(recording, current_user)
        rec_dict['is_owner'] = recording_access.is_owner(recording, current_user)
        if system_settings.get('enable_attachments'):
            rec_dict['attachments'] = [item.to_dict() for item in recording.attachments]
        owns = rec_dict['is_owner']
        rec_dict['can_edit'] = recording_access.has_recording_access(
            recording, current_user, require_edit=True)
        rec_dict['can_delete'] = delete_refusal(current_user, recording, via_api=False) is None
        if not owns:
            owner = db.session.get(User, recording.user_id)
            rec_dict['owner_username'] = _legacy_owner_username(owner)
            rec_dict['is_shared'] = True
            rec_dict['shared_with_count'] = 0
            rec_dict['public_share_count'] = 0
            share = recording_access.share_of(recording, current_user)
            if share:
                rec_dict['share_info'] = {
                    'share_id': share.id,
                    'owner_username': _legacy_owner_username(owner),
                    'can_edit': share.can_edit,
                    'can_reshare': share.can_reshare,
                    'shared_at': share.created_at.isoformat()
                }
            else:
                rec_dict['share_info'] = {
                    'can_edit': False,
                    'can_reshare': False
                }
        else:
            rec_dict['is_shared'] = False
        visible_tags = recording.get_display_tags(current_user)
        has_group_tags = any(tag.is_group_tag for tag in visible_tags) if visible_tags else False
        rec_dict['has_group_tags'] = has_group_tags
        return json.loads(json.dumps(rec_dict))


# --------------------------------------------------------------------------- #
# Rich fixture
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def world():
    marker = f"lstbmark{uuid.uuid4().hex[:8]}"
    with app.app_context():
        viewer, o1, o2, x = _user("v"), _user("o1"), _user("o2"), _user("x")
        sfx = uuid.uuid4().hex[:6]
        g_admin, g_member, g_lead_off, g_out = (Group(name=f"{_PREFIX}_{n}_{sfx}")
                                                for n in ("admin", "member", "leadoff", "out"))
        db.session.add_all([g_admin, g_member, g_lead_off, g_out])
        db.session.flush()
        db.session.add_all([
            GroupMembership(group_id=g_admin.id, user_id=viewer.id, role="admin"),
            GroupMembership(group_id=g_admin.id, user_id=o1.id, role="member"),
            GroupMembership(group_id=g_member.id, user_id=viewer.id, role="member"),
            GroupMembership(group_id=g_member.id, user_id=o1.id, role="admin"),
            GroupMembership(group_id=g_lead_off.id, user_id=viewer.id, role="admin"),
            GroupMembership(group_id=g_out.id, user_id=x.id, role="admin"),
        ])
        nt = NamingTemplate(user_id=viewer.id, name="Naming T", template="{{ai_title}}")
        et = ExportTemplate(user_id=viewer.id, name="Export T", template="{{title}}")
        db.session.add_all([nt, et])
        db.session.flush()

        t_personal = Tag(name="Personal", user_id=viewer.id, color="#111111",
                         naming_template_id=nt.id, export_template_id=et.id)
        t_member = Tag(name="TeamTag", user_id=o1.id, group_id=g_member.id)
        t_out = Tag(name="Outsiders", user_id=x.id, group_id=g_out.id)
        t_o1_private = Tag(name="O1Private", user_id=o1.id)
        t_admin = Tag(name="AdminTag", user_id=o1.id, group_id=g_admin.id, auto_share_on_apply=True)
        t_lead_off = Tag(name="LeadOff", user_id=o1.id, group_id=g_lead_off.id,
                         auto_share_on_apply=False, share_with_group_lead=False)
        f_personal = Folder(name="MyFolder", user_id=viewer.id, naming_template_id=nt.id,
                            export_template_id=et.id)
        f_o1 = Folder(name="O1Folder", user_id=o1.id)
        f_group = Folder(name="TeamFolder", user_id=o2.id, group_id=g_member.id)
        db.session.add_all([t_personal, t_member, t_out, t_o1_private, t_admin, t_lead_off,
                            f_personal, f_o1, f_group])
        db.session.flush()

        base = datetime(2026, 3, 1, 9, 0, 0)
        when = iter(base + timedelta(minutes=i) for i in range(100))

        # --- owned by the viewer
        a = _rec(viewer, "A", marker, folder_id=f_personal.id, file_hash="h1" + sfx, created_at=next(when),
                 is_inbox=False, is_highlighted=True, notes="owner notes", meeting_date=base,
                 audio_duration_seconds=61.5, mime_type="audio/mpeg", file_size=1234)
        b = _rec(viewer, None, marker, folder_id=f_personal.id, file_hash="h1" + sfx, created_at=next(when),
                 is_archived=True)
        c = _rec(viewer, "C", marker, folder_id=f_personal.id, created_at=next(when), audio_deleted_at=base,
                 mime_type="video/mp4", deletion_exempt=True, keep_audio_only=True)
        d = _rec(viewer, "D", marker, file_hash="h2" + sfx, created_at=next(when), completed_at=base)
        e = _rec(viewer, "E", marker, folder_id=f_personal.id, file_hash="h2" + sfx, created_at=next(when),
                 status="PROCESSING")
        v1 = _rec(viewer, "V1", marker, file_hash="h3" + sfx, created_at=next(when))
        v2 = _rec(viewer, "V2", marker, file_hash="h3" + sfx, created_at=next(when))
        _tag(a, t_personal, 0)
        _tag(a, t_member, 1)
        _tag(a, t_out, 2)
        _tag(a, t_o1_private, 3)        # an editor's personal tag: hidden from the owner
        _tag(b, t_personal, 0)
        _tag(c, t_personal, 0)
        _tag(e, t_member, 0)
        _tag(e, t_personal, 1)
        db.session.add(Event(recording_id=a.id, title="Kickoff", start_datetime=base, location="Room 1"))
        _share(a, o1, can_edit=True)
        _share(a, o2)
        db.session.add(Share(recording_id=a.id, user_id=viewer.id))

        # --- shared with the viewer
        s1 = _rec(o1, "S1", marker, folder_id=f_o1.id, file_hash="h3" + sfx, created_at=next(when))
        s1_copy = _rec(o1, "S1 copy", marker, file_hash="h3" + sfx, created_at=next(when))
        _tag(s1, t_o1_private, 0)
        _share(s1, viewer, can_edit=True, can_reshare=True)
        db.session.add(SharedRecordingState(recording_id=s1.id, user_id=viewer.id,
                                            is_inbox=False, is_highlighted=True, is_archived=False))
        db.session.add(Share(recording_id=s1.id, user_id=o1.id))
        _share(s1, x)

        s2 = _rec(o1, "S2", marker, created_at=next(when))
        _tag(s2, t_admin, 0)
        _tag(s2, t_o1_private, 1)
        _share(s2, viewer, can_edit=False, source_type="group_tag", source_tag_id=t_admin.id)

        s3 = _rec(o1, "S3", marker, created_at=next(when))
        _tag(s3, t_member, 0)
        _share(s3, viewer, can_edit=False)

        s4 = _rec(o1, "S4", marker, created_at=next(when))
        _tag(s4, t_lead_off, 0)
        _share(s4, viewer, can_edit=False, source_type="group_tag", source_tag_id=t_lead_off.id)

        s5 = _rec(o2, "S5", marker, folder_id=f_group.id, created_at=next(when))
        _rec(o2, "S5 sibling", marker, folder_id=f_group.id, created_at=next(when))
        _share(s5, viewer, source_type="group_folder", source_folder_id=f_group.id)
        db.session.add(SharedRecordingState(recording_id=s5.id, user_id=viewer.id, is_archived=True,
                                            personal_notes="mine"))

        s6 = _rec(o2, "S6", marker, created_at=next(when), file_hash="h4" + sfx)
        _tag(s6, t_out, 0)
        _share(s6, viewer, can_reshare=True)
        db.session.add(SharedRecordingState(recording_id=s6.id, user_id=viewer.id,
                                            is_inbox=True, is_highlighted=False))
        db.session.commit()

        ids = dict(viewer=viewer.id, o1=o1.id, o2=o2.id, x=x.id, a=a.id, b=b.id, c=c.id, d=d.id, e=e.id,
                   v1=v1.id, v2=v2.id, s1=s1.id, s1_copy=s1_copy.id, s2=s2.id, s3=s3.id, s4=s4.id,
                   s5=s5.id, s6=s6.id, marker=marker,
                   t_personal=t_personal.id, t_member=t_member.id, t_admin=t_admin.id,
                   f_personal=f_personal.id, f_group=f_group.id)
        groups = [g_admin.id, g_member.id, g_lead_off.id, g_out.id]
    ids["token"] = _token(ids["viewer"])
    with sharing_on():
        yield ids
    _cleanup([ids["viewer"], ids["o1"], ids["o2"], ids["x"]], groups)


VIEWS = [
    pytest.param({}, id="default"),
    pytest.param({"archived": "true"}, id="archived"),
    pytest.param({"q": "MARKER"}, id="search"),
    pytest.param({"shared": "true"}, id="shared"),
    pytest.param({"starred": "true"}, id="starred"),
    pytest.param({"inbox": "true"}, id="inbox"),
    pytest.param({"per_page": 3, "page": 2}, id="page2"),
    pytest.param({"q": "tag:teamtag"}, id="tag-filter"),
]


@pytest.mark.parametrize("show_usernames", [True, False])
@pytest.mark.parametrize("params", VIEWS)
def test_payload_matches_the_per_row_path(world, params, show_usernames):
    params = {k: (world["marker"] if v == "MARKER" else v) for k, v in params.items()}
    # Folders on, so the recordings' folders are part of the payload
    with patch.object(rec_module, "SHOW_USERNAMES_IN_UI", show_usernames), folders_on():
        body = _page(world["viewer"], **params)
        rows = body["recordings"]
        assert rows, "every view of the fixture lists something"
        assert rows == _legacy_rows(world["viewer"], [r["id"] for r in rows])
    shared = [r for r in rows if not r["is_owner"]]
    if not show_usernames:
        assert all(r["owner_username"] is None and r["share_info"]["owner_username"] is None for r in shared)
    else:
        assert all(r["owner_username"].startswith(_PREFIX) for r in shared)


def test_fixture_covers_every_kind_of_row(world):
    """Guards the parity test against a fixture that stopped exercising a case."""
    w = world
    with patch.object(rec_module, "SHOW_USERNAMES_IN_UI", True), folders_on():
        rows = {r["id"]: r for r in _page(w["viewer"], q=w["marker"])["recordings"]}
    assert set(rows) == {w[k] for k in ("a", "b", "c", "d", "e", "v1", "v2", "s1", "s2", "s3", "s4", "s5", "s6")}
    default_ids = {r["id"] for r in _page(w["viewer"])["recordings"]}
    assert default_ids == set(rows) - {w["b"], w["s5"]}           # archived by owner / by recipient

    a, b, s1, s2, s3, s4, s5, s6 = (rows[w[k]] for k in ("a", "b", "s1", "s2", "s3", "s4", "s5", "s6"))
    # owned: tags in order, counts over all recordings; the group tag of a
    # group the owner is not in is shown last, marked, with name, colour and
    # group only
    assert [t["name"] for t in a["tags"]] == ["Personal", "TeamTag", "Outsiders"]
    outsiders = a["tags"][2]
    assert outsiders["is_foreign"] is True and outsiders["group_name"]
    assert "custom_prompt" not in outsiders and "recording_count" not in outsiders
    assert a["tags"][0]["recording_count"] == 4 and a["tags"][0]["naming_template_name"] == "Naming T"
    assert a["tags"][1]["group_name"].startswith(f"{_PREFIX}_member_") and a["tags"][1]["recording_count"] == 3
    assert a["folder"]["recording_count"] == 4 and a["folder"]["export_template_name"] == "Export T"
    assert [t["name"] for t in rows[w["e"]]["tags"]] == ["TeamTag", "Personal"]
    assert (a["shared_with_count"], a["public_share_count"]) == (2, 1)
    assert (a["is_inbox"], a["is_highlighted"], a["has_group_tags"]) == (False, True, True)
    assert [c["id"] for c in a["duplicate_info"]["copies"]] == [w["a"], w["b"]]
    assert b["duplicate_info"]["copies"][1]["title"] == f"#{w['b']}" and b["is_archived"] is True
    # shared: owner-scoped duplicates, recipient state, edit rights
    assert [c["id"] for c in s1["duplicate_info"]["copies"]] == [w["s1"], w["s1_copy"]]
    assert [c["id"] for c in rows[w["v1"]]["duplicate_info"]["copies"]] == [w["v1"], w["v2"]]
    assert (s1["is_inbox"], s1["is_highlighted"], s1["can_edit"]) == (False, True, True)
    assert s1["tags"] == [] and s1["folder"] is None
    assert (s1["shared_with_count"], s1["public_share_count"]) == (0, 0)
    assert s1["share_info"]["can_reshare"] is True and s1["owner_username"].startswith(f"{_PREFIX}o1")
    assert (s2["can_edit"], s2["share_info"]["can_edit"]) == (True, False)   # group admin
    assert [t["name"] for t in s2["tags"]] == ["AdminTag"] and s2["tags"][0]["is_foreign"] is True
    assert (s3["can_edit"], s3["tags"], s3["has_group_tags"]) == (False, [], True)  # member only
    assert s4["can_edit"] is False                                                  # lead flags off
    assert s5["folder"]["is_foreign"] is True and s5["folder"]["recording_count"] == 2
    assert (s5["is_archived"], s5["is_inbox"]) == (True, True)
    assert (s6["is_inbox"], s6["is_highlighted"], s6["duplicate_info"]) == (True, False, None)
    assert (s6["tags"], s6["has_group_tags"]) == ([], False)
    assert s6["owner_username"].startswith(f"{_PREFIX}o2")
    assert all(r["can_delete"] == r["is_owner"] for r in rows.values())


def test_other_lists_match_the_per_row_path(world):
    w = world
    inbox = _get(w["viewer"], "/api/inbox_recordings")
    assert [r["id"] for r in inbox] == [w["e"]] and inbox[0]["duplicate_info"]["total_copies"] == 2
    assert inbox == _legacy_plain_rows(w["viewer"], [w["e"]])
    removed = _get(w["viewer"], "/api/recordings/audio-removed")
    assert [r["id"] for r in removed] == [w["c"]] and removed[0]["tags"][0]["recording_count"] == 4
    assert removed == _legacy_plain_rows(w["viewer"], [w["c"]])
    for show in (False, True):
        with patch.object(shares_module, "SHOW_USERNAMES_IN_UI", show):
            shared = _get(w["viewer"], "/api/recordings/shared-with-me")
            assert {r["id"] for r in shared} == {w[k] for k in ("s1", "s2", "s3", "s4", "s5", "s6")}
            assert shared == _legacy_shared_with_me(w["viewer"], [r["id"] for r in shared])
    by_id = {r["id"]: r for r in shared}
    assert by_id[w["s2"]]["has_group_tags"] is True and by_id[w["s1"]]["owner_username"].startswith(f"{_PREFIX}o1")


def test_v1_list_tags_of_shared_rows(world):
    # The v1 list reads the viewer's group memberships once for the page
    w = world
    rows = {r["id"]: r for r in _v1(w["token"], scope="all", per_page=100)["recordings"]}
    assert [t["name"] for t in rows[w["s2"]]["tags"]] == ["AdminTag"]       # O1's personal tag hidden
    assert [t["name"] for t in rows[w["s3"]]["tags"]] == ["TeamTag"]
    assert [t["name"] for t in rows[w["s4"]]["tags"]] == ["LeadOff"]
    assert rows[w["s6"]]["tags"] == []                                     # viewer not in that group


# --------------------------------------------------------------------------- #
# Recording detail: payload and statements
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("show_usernames", [True, False])
def test_detail_payload_matches_the_per_row_path(world, show_usernames):
    w = world
    keys = ("a", "s1", "s2", "s3", "s4", "s5", "s6")
    with patch.object(rec_module, "SHOW_USERNAMES_IN_UI", show_usernames), folders_on():
        bodies = {}
        for key in keys:
            body = bodies[key] = _get(w["viewer"], f"/api/recordings/{w[key]}")
            assert body == _legacy_detail(w["viewer"], w[key]), key
            assert body["is_owner"] is (key == "a"), key
            assert body["can_edit"] is (key in ("a", "s1", "s2")), key
        s1 = bodies["s1"]
        assert s1["is_shared"] is True and s1["is_inbox"] is False and s1["is_highlighted"] is True
        if show_usernames:
            assert s1["owner_username"].startswith(f"{_PREFIX}o1")
        else:
            assert s1["owner_username"] is None
        assert s1["share_info"]["owner_username"] == s1["owner_username"]


def test_detail_not_found_for_missing_and_unshared(world):
    w = world
    for client, rid in ((_client(w["viewer"]), 999999999), (_client(w["x"]), w["a"])):
        resp = client.get(f"/api/recordings/{rid}")
        assert resp.status_code == 404
        assert resp.get_json()["code"] == "recording_not_found"


DETAIL_STATEMENT_BOUND = 24


def test_detail_statements_are_bounded(world):
    """One detail read does not repeat the share and user-state lookups."""
    w = world
    with folders_on():
        for key in ("a", "s1", "s2", "s3", "s5"):
            client = _client(w["viewer"])
            client.get(f"/api/recordings/{w[key]}")             # warm-up
            with count_statements() as statements:
                resp = client.get(f"/api/recordings/{w[key]}")
            assert resp.status_code == 200, key
            assert len(statements) <= DETAIL_STATEMENT_BOUND, (key, len(statements))
            share_lookups = sum(1 for sql in statements if "internal_share" in sql.lower())
            assert share_lookups <= 1, (key, share_lookups)


# --------------------------------------------------------------------------- #
# Statements per page
# --------------------------------------------------------------------------- #

def _build_scenario(kind, n):
    """A fresh viewer whose list holds n rows of one kind; returns the ids to clean up."""
    with app.app_context():
        viewer = _user("sv")
        users, groups = [viewer.id], []
        base = datetime(2026, 4, 1, 9, 0, 0)
        if kind.startswith("owned"):
            for i in range(n):
                rec = _rec(viewer, f"own {i}", "m", created_at=base + timedelta(seconds=i))
                if kind == "owned_rich":
                    folder = Folder(name=f"f{i}", user_id=viewer.id)
                    tag = Tag(name=f"t{i}", user_id=viewer.id)
                    db.session.add_all([folder, tag])
                    db.session.flush()
                    rec.folder_id = folder.id
                    rec.file_hash = f"hash{i // 2}-{viewer.id}"    # pairs of duplicates
                    rec.notes = f"notes {i}"
                    _tag(rec, tag, 0)
                    db.session.add(Event(recording_id=rec.id, title=f"e{i}", start_datetime=base))
        else:
            group = Group(name=f"{_PREFIX}_sc_{uuid.uuid4().hex[:8]}")
            db.session.add(group)
            db.session.flush()
            groups.append(group.id)
            db.session.add(GroupMembership(group_id=group.id, user_id=viewer.id, role="admin"))
            for i in range(n):
                owner = _user("so")
                users.append(owner.id)
                rec = _rec(owner, f"shared {i}", "m", created_at=base + timedelta(seconds=i))
                if kind == "shared_rich":
                    folder = Folder(name=f"gf{i}", user_id=owner.id, group_id=group.id)
                    tag = Tag(name=f"gt{i}", user_id=owner.id, group_id=group.id)
                    db.session.add_all([folder, tag])
                    db.session.flush()
                    rec.folder_id = folder.id
                    rec.file_hash = f"shash-{owner.id}"
                    _rec(owner, f"copy {i}", "m", file_hash=rec.file_hash, created_at=base)
                    _tag(rec, tag, 0)
                    _share(rec, viewer, can_edit=False, source_type="group_tag", source_tag_id=tag.id)
                    db.session.add(SharedRecordingState(recording_id=rec.id, user_id=viewer.id,
                                                        is_inbox=False, is_highlighted=bool(i % 2)))
                else:
                    _share(rec, viewer, can_edit=(kind == "shared_edit"))
        db.session.commit()
        return viewer.id, users, groups


def _statements(fetch, rows):
    fetch()                                                 # warm-up
    with count_statements() as statements:
        body = fetch()
    assert len(body["recordings"] if isinstance(body, dict) else body) == rows
    return len(statements)


def _statements_for_page(viewer_id, per_page):
    return _statements(lambda: _page(viewer_id, per_page=per_page), per_page)


@pytest.mark.parametrize("kind", ["owned_plain", "owned_rich", "shared_edit", "shared_view", "shared_rich"])
def test_statements_per_page_do_not_grow_with_rows(kind):
    small_viewer, small_users, small_groups = _build_scenario(kind, 25)
    large_viewer, large_users, large_groups = _build_scenario(kind, 100)
    try:
        with sharing_on():
            small = _statements_for_page(small_viewer, 25)
            large = _statements_for_page(large_viewer, 100)
        print(f"{kind}: 25 rows -> {small} statements, 100 rows -> {large} statements")
        assert large == small
        assert small <= STATEMENT_BOUND
    finally:
        _cleanup(small_users + large_users, small_groups + large_groups)


@pytest.mark.parametrize("kind", ["owned_rich", "shared_rich"])
def test_v1_and_shared_with_me_statements_do_not_grow_with_rows(kind):
    small_viewer, small_users, small_groups = _build_scenario(kind, 25)
    large_viewer, large_users, large_groups = _build_scenario(kind, 100)
    try:
        counts = {}
        with sharing_on():
            for viewer, n in ((small_viewer, 25), (large_viewer, 100)):
                token = _token(viewer)
                counts["v1", n] = _statements(lambda: _v1(token, scope="all", per_page=n), n)
                if kind.startswith("shared"):
                    counts["shared-with-me", n] = _statements(
                        lambda: _get(viewer, "/api/recordings/shared-with-me"), n)
        print(kind, counts)
        for (name, n), count in counts.items():
            assert count == counts[name, 25], (name, counts)
            assert count <= STATEMENT_BOUND
    finally:
        _cleanup(small_users + large_users, small_groups + large_groups)


# --------------------------------------------------------------------------- #
# GET /recordings, tag and folder lists, Shared Transcripts overview
# --------------------------------------------------------------------------- #

def _legacy_get_recordings(viewer_id):
    """GET /recordings before the batching, verbatim.

    The simple list now answers without rendered Markdown, so the reference
    rows use the same contract: the HTML keys stay present but empty.
    """
    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        stmt = select(Recording).where(Recording.user_id == current_user.id).order_by(Recording.created_at.desc())
        recordings = db.session.execute(stmt).scalars().all()
        dup_map = Recording.get_duplicate_info_map(current_user.id)
        return json.loads(json.dumps([
            recording.to_dict(include_html=False, viewer_user=current_user, duplicate_info_map=dup_map)
            for recording in recordings
        ]))


def _legacy_tags(viewer_id):
    """GET /api/tags before the batching, verbatim."""
    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        user_tags = Tag.query.filter_by(user_id=current_user.id, group_id=None).order_by(Tag.name).all()
        memberships = GroupMembership.query.filter_by(user_id=current_user.id).all()
        team_roles = {m.group_id: m.role for m in memberships}
        team_ids = list(team_roles.keys())
        team_tags = []
        if team_ids:
            team_tags = Tag.query.filter(Tag.group_id.in_(team_ids)).order_by(Tag.name).all()
        result = []
        for tag in user_tags:
            tag_dict = tag.to_dict()
            tag_dict['can_edit'] = True
            tag_dict['user_role'] = None
            result.append(tag_dict)
        for tag in team_tags:
            tag_dict = tag.to_dict()
            user_role = team_roles.get(tag.group_id, 'member')
            tag_dict['can_edit'] = (user_role == 'admin')
            tag_dict['user_role'] = user_role
            result.append(tag_dict)
        return json.loads(json.dumps(result))


def _legacy_folder_dict(folder):
    """Folder.to_dict on the per-row path, with the recursive count the
    folder endpoints add (#585), counted for this folder alone."""
    from src.services.folder_tree import subtree_recording_count
    return folder.to_dict(total_recording_count=subtree_recording_count(folder))


def _legacy_folders(viewer_id):
    """GET /api/folders before the batching, verbatim (folders enabled)."""
    with app.app_context():
        current_user = db.session.get(User, viewer_id)
        user_folders = Folder.query.filter_by(user_id=current_user.id, group_id=None).order_by(Folder.name).all()
        memberships = GroupMembership.query.filter_by(user_id=current_user.id).all()
        team_roles = {m.group_id: m.role for m in memberships}
        team_ids = list(team_roles.keys())
        team_folders = []
        if team_ids:
            team_folders = Folder.query.filter(Folder.group_id.in_(team_ids)).order_by(Folder.name).all()
        result = []
        for folder in user_folders:
            folder_dict = _legacy_folder_dict(folder)
            folder_dict['can_edit'] = True
            folder_dict['user_role'] = None
            result.append(folder_dict)
        for folder in team_folders:
            folder_dict = _legacy_folder_dict(folder)
            user_role = team_roles.get(folder.group_id, 'member')
            folder_dict['can_edit'] = (user_role == 'admin')
            folder_dict['user_role'] = user_role
            result.append(folder_dict)
        return json.loads(json.dumps(result))


def _legacy_overview(viewer_id, show_usernames):
    """GET /api/shares/overview before the batching, verbatim apart from the
    id tie-breakers both versions now use for shares created in the same instant.
    show_usernames is the expected setting, whatever the implementation
    reads: when it is False, the recipients are named only on a recording the
    viewer owns, and no owner is named."""
    from src.api.shares import ENABLE_PUBLIC_SHARING
    ENABLE_INTERNAL_SHARING = shares_module.ENABLE_INTERNAL_SHARING
    with app.app_context():
        current_user = db.session.get(User, viewer_id)

        def _source(share):
            if share.source_type == 'group_tag' and share.source_tag is not None:
                return {'type': 'group_tag', 'name': share.source_tag.name}
            if share.source_type == 'group_folder' and share.source_folder_id:
                folder = db.session.get(Folder, share.source_folder_id)
                return {'type': 'group_folder', 'name': folder.name if folder else None}
            return {'type': 'manual', 'name': None}

        public_links = [s.to_dict() for s in
                        Share.query.filter_by(user_id=current_user.id)
                        .order_by(Share.created_at.desc(), Share.id.desc()).all()]
        shared_by_me, shared_with_me = [], []
        if ENABLE_INTERNAL_SHARING:
            def _grantable(recording):
                if recording.user_id == current_user.id:
                    return {'can_edit': True, 'can_reshare': True}
                held = InternalShare.query.filter_by(
                    recording_id=recording.id, shared_with_user_id=current_user.id).first()
                if held is None:
                    return {'can_edit': False, 'can_reshare': False}
                return {'can_edit': bool(held.can_edit and held.can_reshare),
                        'can_reshare': bool(held.can_reshare)}

            by_recording = {}
            for share in (InternalShare.query.filter_by(owner_id=current_user.id)
                          .order_by(InternalShare.created_at.desc(), InternalShare.id.desc()).all()):
                recording = share.recording
                if recording is None:
                    continue
                entry = by_recording.setdefault(recording.id, {
                    'recording_id': recording.id,
                    'recording_title': recording.title or recording.original_filename or f'#{recording.id}',
                    'grantable': _grantable(recording),
                    'recipients': [],
                })
                source = _source(share)
                entry['recipients'].append({
                    'share_id': share.id,
                    'user_id': share.shared_with_user_id,
                    'username': (share.shared_with.username
                                 if (show_usernames or recording.user_id == current_user.id) and share.shared_with
                                 else None),
                    'can_edit': bool(share.can_edit),
                    'can_reshare': bool(share.can_reshare),
                    'source': source,
                    'revocable': source['type'] == 'manual',
                    'permissions_editable': (share.source_type or 'manual') == 'manual',
                    'created_at': share.created_at.isoformat() if share.created_at else None,
                })
            shared_by_me = list(by_recording.values())

            for share in (InternalShare.query.filter_by(shared_with_user_id=current_user.id)
                          .order_by(InternalShare.created_at.desc(), InternalShare.id.desc()).all()):
                recording = share.recording
                if recording is None:
                    continue
                shared_with_me.append({
                    'share_id': share.id,
                    'recording_id': recording.id,
                    'recording_title': recording.title or recording.original_filename or f'#{recording.id}',
                    'owner_username': share.owner.username if show_usernames and share.owner else None,
                    'can_edit': bool(share.can_edit),
                    'can_reshare': bool(share.can_reshare),
                    'source': _source(share),
                    'status': recording.status,
                    'created_at': share.created_at.isoformat() if share.created_at else None,
                })

        return json.loads(json.dumps({
            'public_sharing_enabled': ENABLE_PUBLIC_SHARING,
            # Added with #685: the per-user answer the share dialogs use
            'can_share_publicly': bool(ENABLE_PUBLIC_SHARING and current_user.can_share_publicly),
            # Files on public links need both attachment switches; attachments are off by default.
            'can_share_attachments': bool(ENABLE_PUBLIC_SHARING and current_user.can_share_publicly
                                          and system_settings.get('enable_attachments')
                                          and system_settings.get('allow_public_attachments')),
            'internal_sharing_enabled': ENABLE_INTERNAL_SHARING,
            'public_links': public_links,
            'shared_by_me': shared_by_me,
            'shared_with_me': shared_with_me,
        }))


def test_get_recordings_matches_the_per_row_path(world):
    w = world
    with folders_on():
        rows = _get(w["viewer"], "/recordings")
        assert [r["id"] for r in rows] == [w[k] for k in ("v2", "v1", "e", "d", "c", "b", "a")]
        assert rows == _legacy_get_recordings(w["viewer"])
    a = rows[-1]
    assert a["events"][0]["title"] == "Kickoff" and a["notes"] == "owner notes" and a["transcription"] == "hello"
    assert [t["name"] for t in a["tags"]] == ["Personal", "TeamTag", "Outsiders"] \
        and a["tags"][0]["recording_count"] == 4
    assert (a["shared_with_count"], a["public_share_count"]) == (2, 1)
    assert a["duplicate_info"]["total_copies"] == 2 and a["folder"]["recording_count"] == 4


def test_tag_and_folder_lists_match_the_per_row_path(world):
    w = world
    tags = _get(w["viewer"], "/api/tags")
    assert tags == _legacy_tags(w["viewer"])
    by_name = {t["name"]: t for t in tags}
    assert by_name["Personal"]["recording_count"] == 4 and by_name["Personal"]["naming_template_name"] == "Naming T"
    assert by_name["TeamTag"]["recording_count"] == 3 and by_name["AdminTag"]["can_edit"] is True
    assert "Outsiders" not in by_name
    with folders_on():
        folders = _get(w["viewer"], "/api/folders")
        assert folders == _legacy_folders(w["viewer"])
        by_name = {f["name"]: f for f in folders}
        assert by_name["MyFolder"]["recording_count"] == 4 and by_name["MyFolder"]["export_template_name"] == "Export T"
        assert by_name["TeamFolder"]["recording_count"] == 2 and by_name["TeamFolder"]["can_edit"] is False
        with app.app_context():
            group_id = db.session.get(Folder, w["f_group"]).group_id
            legacy_folders = json.loads(json.dumps(
                [_legacy_folder_dict(f) for f in sorted(Folder.query.filter_by(group_id=group_id).all(), key=lambda f: f.id)]))
            legacy_tags = json.loads(json.dumps(
                [t.to_dict() for t in sorted(Tag.query.filter_by(group_id=group_id).all(), key=lambda t: t.id)]))
        assert _get(w["viewer"], f"/api/groups/{group_id}/folders")["folders"] == legacy_folders
    assert _get(w["viewer"], f"/api/groups/{group_id}/tags")["tags"] == legacy_tags
    assert [t["name"] for t in legacy_tags] == ["TeamTag"]


def test_shares_overview_matches_the_per_row_path(world):
    w = world
    for show in (False, True):
        with patch.object(shares_module, "SHOW_USERNAMES_IN_UI", show):
            body = _get(w["viewer"], "/api/shares/overview")
            assert body == _legacy_overview(w["viewer"], show)
            assert body["can_share_attachments"] is False
            if not show:
                # The viewer owns the one recording in shared_by_me.
                assert all(r["username"] for e in body["shared_by_me"] for r in e["recipients"])
                assert all(s["owner_username"] is None for s in body["shared_with_me"])
            with attachments_on():
                with_files = _get(w["viewer"], "/api/shares/overview")
                assert with_files == _legacy_overview(w["viewer"], show)
                assert with_files["can_share_attachments"] is True
    assert [e["recording_id"] for e in body["shared_by_me"]] == [w["a"]]
    assert len(body["shared_by_me"][0]["recipients"]) == 2 and len(body["public_links"]) == 1
    sources = {s["recording_id"]: s["source"] for s in body["shared_with_me"]}
    assert sources[w["s2"]] == {"type": "group_tag", "name": "AdminTag"}
    assert sources[w["s5"]] == {"type": "group_folder", "name": "TeamFolder"}
    assert sources[w["s1"]] == {"type": "manual", "name": None}


@pytest.mark.parametrize("kind", ["owned_rich", "shared_rich"])
def test_full_list_tag_folder_and_overview_statements_do_not_grow_with_rows(kind):
    small_viewer, small_users, small_groups = _build_scenario(kind, 25)
    large_viewer, large_users, large_groups = _build_scenario(kind, 100)
    paths = ["/api/tags", "/api/folders", "/api/shares/overview"]
    if kind.startswith("owned"):
        paths.append("/recordings")
    try:
        counts = {}
        with sharing_on(), folders_on():
            for viewer, n in ((small_viewer, 25), (large_viewer, 100)):
                for path in paths:
                    resp = lambda: _get(viewer, path)
                    resp()
                    with count_statements() as statements:
                        body = resp()
                    assert body, path
                    counts[path, n] = len(statements)
        print(kind, counts)
        for (path, n), count in counts.items():
            assert count == counts[path, 25], (path, counts)
            assert count <= STATEMENT_BOUND
    finally:
        _cleanup(small_users + large_users, small_groups + large_groups)


# --------------------------------------------------------------------------- #
# Kept span of each copy (#761)
# --------------------------------------------------------------------------- #

@pytest.fixture
def span_copies():
    """Recordings of one owner and one file hash, one per (start, end, duration)."""
    owners = []

    def make(*spans):
        with app.app_context():
            owner = _user("span")
            owners.append(owner.id)
            file_hash = uuid.uuid4().hex
            base = datetime(2026, 1, 1, 9, 0)
            ids = []
            for i, (start, end, duration) in enumerate(spans):
                rec = _rec(owner, f"Copy {i}", "spans", file_hash=file_hash, upload_trim_start=start,
                           upload_trim_end=end, audio_duration_seconds=duration,
                           created_at=base + timedelta(minutes=i))
                ids.append(rec.id)
            db.session.commit()
            return owner.id, ids

    yield make
    _cleanup(owners, [])


def _copies_by_path(owner_id, row_id):
    """duplicate_info of one row from the page (batch), GET /recordings (map) and the per-row path."""
    page = next(r for r in _page(owner_id)["recordings"] if r["id"] == row_id)
    full = next(r for r in _get(owner_id, "/recordings") if r["id"] == row_id)
    per_row = _legacy_plain_rows(owner_id, [row_id])[0]
    return {"page": page["duplicate_info"], "map": full["duplicate_info"], "per_row": per_row["duplicate_info"]}


def test_duplicate_entries_carry_the_kept_span_and_length(span_copies):
    owner, (a, b, c) = span_copies((1, 4, 3.0), (1, 4, 3.0), (3, 5, 2.0))
    for path, info in _copies_by_path(owner, a).items():
        assert info["total_copies"] == 3, path
        assert [e["id"] for e in info["copies"]] == [a, b, c], path
        spans = {e["id"]: (e["upload_trim_start"], e["upload_trim_end"], e["kept_seconds"]) for e in info["copies"]}
        assert spans == {a: (1, 4, 3), b: (1, 4, 3), c: (3, 5, 2)}, path


def test_duplicate_entries_mark_only_the_same_span(span_copies):
    owner, (a, b, c) = span_copies((1, 4, 3.0), (1, 4, 3.0), (3, 5, 2.0))
    for path, info in _copies_by_path(owner, a).items():
        assert {e["id"]: e["is_same_span"] for e in info["copies"]} == {a: True, b: True, c: False}, path
        assert {e["id"]: e["is_self"] for e in info["copies"]} == {a: True, b: False, c: False}, path
    for path, info in _copies_by_path(owner, c).items():
        assert {e["id"]: e["is_same_span"] for e in info["copies"]} == {a: False, b: False, c: True}, path


def test_untrimmed_copies_mark_each_other(span_copies):
    # The stored duration is the kept audio: an upload of a 60 s file that
    # keeps from 0:05 stores 55 s.
    owner, (a, b, c) = span_copies((None, None, 60.0), (None, None, 60.0), (5, None, 55.0))
    for path, info in _copies_by_path(owner, a).items():
        assert {e["id"]: e["is_same_span"] for e in info["copies"]} == {a: True, b: True, c: False}, path
        assert {e["id"]: e["kept_seconds"] for e in info["copies"]} == {a: 60, b: 60, c: 55}, path
    for path, info in _copies_by_path(owner, c).items():
        assert {e["id"]: e["is_same_span"] for e in info["copies"]} == {a: False, b: False, c: True}, path


def test_a_blank_start_is_the_start_of_the_file(span_copies):
    owner, (a, b) = span_copies((None, 4, 4.0), (0, 4, 4.0))
    for path, info in _copies_by_path(owner, a).items():
        assert all(e["is_same_span"] for e in info["copies"]), path
