"""Storage quota answers that no test read (src/services/storage_quota.py).

A mutation run found them: the quota of a new account while no default is
set, every field of the usage payload (the megabytes of the quota, the room
left at a full quota, the percentage with one decimal, the level of the
meter), the body of the refusal when nothing new may start, the quota notice
and the removal of the chunks of a used recorder session.

SHARED-DB: users, recordings, recording sessions and notifications are
removed afterwards; the default-quota setting is put back.
"""

import json
import os
import secrets

import pytest

from src.app import app, db
from src.models import Notification, Recording, RecordingSession, SystemSetting, User
from src.services import storage_quota as sq
from tests.support import login_client

app.config["WTF_CSRF_ENABLED"] = False
MB = 1024 * 1024


@pytest.fixture
def world():
    made = {"users": []}

    def user(quota_mb=None, used=0, admin=False):
        s = secrets.token_hex(4)
        u = User(username=f"gq_{s}", email=f"gq_{s}@local.test", password="x", is_admin=admin,
                 storage_quota_mb=quota_mb)
        db.session.add(u)
        db.session.commit()
        made["users"].append(u.id)
        if used:
            db.session.add(Recording(user_id=u.id, title="r", status="COMPLETED", original_filename="r.mp3",
                                     file_size=used))
            db.session.commit()
        return u

    with app.app_context():
        made["user"] = user
        yield made
        db.session.rollback()
        for uid in made["users"]:
            Notification.query.filter_by(user_id=uid).delete()
            RecordingSession.query.filter_by(user_id=uid).delete()
            Recording.query.filter_by(user_id=uid).delete()
            User.query.filter_by(id=uid).delete()
        db.session.commit()


@pytest.fixture
def default_quota():
    """Sets the saved default quota for one test and puts the row back."""
    key = "default_storage_quota_mb"
    with app.app_context():
        row = SystemSetting.query.filter_by(key=key).first()
        before = None if row is None else (row.value, row.setting_type)

    def save(value):
        SystemSetting.set_setting(key, value, setting_type="integer")

    yield save
    with app.app_context():
        db.session.rollback()
        if before is None:
            SystemSetting.query.filter_by(key=key).delete()
            db.session.commit()
        else:
            SystemSetting.set_setting(key, before[0], setting_type=before[1])


# --- the default for new accounts ---------------------------------------------

@pytest.mark.parametrize("saved,quota_mb", [(None, None), ("0", None), ("1", 1)])
def test_a_new_account_has_no_quota_unless_a_default_is_set(world, default_quota, saved, quota_mb):
    default_quota(saved)
    client = login_client(app, world["user"](admin=True))
    s = secrets.token_hex(4)
    made = client.post("/admin/users", json={"username": f"gqn_{s}", "email": f"gqn_{s}@local.test",
                                             "password": "Passw0rd!x"})
    assert made.status_code == 201, made.data
    world["users"].append(made.get_json()["id"])
    assert made.get_json()["storage_quota_mb"] == quota_mb
    db.session.expire_all()
    account = db.session.get(User, made.get_json()["id"])
    assert account.storage_quota_mb == quota_mb
    # Without a quota an upload of any size has room
    assert sq.quota_bytes(account) == (quota_mb * MB if quota_mb else None)


# --- what the account page and the API show -------------------------------------

@pytest.mark.parametrize("quota_mb,used,available,percentage,level", [
    (3, MB, 2 * MB, 33.3, None),
    (3, 2 * MB + MB // 2, MB // 2, 83.3, "warning"),
    (3, 3 * MB, 0, 100.0, "exceeded"),
    (3, 4 * MB, 0, 133.3, "exceeded"),
    (None, 4 * MB, None, None, None),
])
def test_the_usage_payload(world, quota_mb, used, available, percentage, level):
    u = world["user"](quota_mb=quota_mb, used=used)
    body = login_client(app, u).get("/api/account/storage").get_json()
    assert body == {
        "used_bytes": used,
        "quota_bytes": quota_mb * MB if quota_mb else None,
        "quota_mb": quota_mb,
        "available_bytes": available,
        "percentage": percentage,
        "level": level,
    }


# --- the refusal ------------------------------------------------------------------

def test_nothing_new_starts_at_a_full_quota(world):
    u = world["user"](quota_mb=1, used=MB)
    full = {
        "error": "Your storage quota is full: 1.0 MB of 1.0 MB used.",
        "code": "storage_quota_exceeded",
        "used_bytes": MB,
        "quota_bytes": MB,
        "file_bytes": 0,
        "available_bytes": 0,
    }
    # A recording about to start in the app
    resp = login_client(app, u).post("/upload/session", json={"mime_type": "audio/webm"})
    assert resp.status_code == 507 and resp.get_json() == full
    with pytest.raises(sq.StorageQuotaExceeded) as refused:
        sq.check_room(u)
    assert refused.value.to_dict() == full


def test_the_refusal_of_a_file_names_its_size_and_never_reports_negative_room(world):
    u = world["user"](quota_mb=1, used=2 * MB)
    with pytest.raises(sq.StorageQuotaExceeded) as refused:
        sq.check_room(u, MB // 2)
    assert refused.value.to_dict() == {
        "error": "This upload would exceed your storage quota: 2.0 MB of 1.0 MB used, and the file is 0.5 MB.",
        "code": "storage_quota_exceeded",
        "used_bytes": 2 * MB,
        "quota_bytes": MB,
        "file_bytes": MB // 2,
        "available_bytes": 0,
    }


# --- the notice of the watch folder ---------------------------------------------

@pytest.mark.parametrize("filename,shown", [("meeting.mp3", "meeting.mp3"), (None, "")])
def test_the_quota_notice_is_a_warning_with_whole_megabytes_and_a_link_to_the_account(world, filename, shown):
    u = world["user"](quota_mb=2, used=2 * MB + MB // 2)
    sq.raise_notice(u, sq.StorageQuotaExceeded(2 * MB + MB // 2, 2 * MB, 4096), filename)
    [notice] = Notification.query.filter_by(user_id=u.id, kind=sq.KIND_STORAGE_QUOTA_REACHED).all()
    assert (notice.level, notice.link) == ("warning", "/account")
    # Compared as JSON text: 2.0 would be shown as "2.0 MB"
    assert json.dumps(notice.params, sort_keys=True) == json.dumps(
        {"filename": shown, "quota_mb": 2, "used_mb": 2}, sort_keys=True)


# --- a used recorder session -------------------------------------------------------

def test_using_a_recorder_session_removes_its_chunks(world):
    from src.api.recording_sessions import _session_dir
    u = world["user"](quota_mb=1)
    opened = login_client(app, u).post("/upload/session", json={"mime_type": "audio/webm"})
    assert opened.status_code == 201, opened.get_json()
    session_id = opened.get_json()["session_id"]
    folder = _session_dir(session_id)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "chunk_0"), "wb") as fh:
        fh.write(b"\x00" * 16)
    assert sq.recorder_session_reserves(u, session_id, use=True) is True
    assert not os.path.exists(folder)
    db.session.expire_all()
    assert db.session.get(RecordingSession, session_id).status == "aborted"
