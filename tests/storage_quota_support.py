"""World fixture and helpers for the storage quota tests.

Moved verbatim out of tests/test_storage_quota.py so importing tests no
longer depend on that test module. The app.config line mirrors the source
module: tests that imported the helpers from there got CSRF disabled at
import time.
"""
import os
import secrets
import uuid
from datetime import datetime

import pytest

from src.app import app, db
from src.models import APIToken, Notification, Recording, RecordingSession, User

app.config["WTF_CSRF_ENABLED"] = False
MB = 1024 * 1024


@pytest.fixture
def world():
    made = {"users": []}

    def user(quota_mb=None, admin=False):
        s = secrets.token_hex(4)
        u = User(username=f"q_{s}", email=f"q_{s}@local.test", password="x", is_admin=admin,
                 storage_quota_mb=quota_mb)
        db.session.add(u)
        db.session.commit()
        made["users"].append(u.id)
        return u

    def rec(u, size, removed=False):
        r = Recording(user_id=u.id, title="r", status="COMPLETED", original_filename="r.mp3", file_size=size,
                      audio_deleted_at=datetime.utcnow() if removed else None)
        db.session.add(r)
        db.session.commit()
        return r

    with app.app_context():
        made.update(user=user, rec=rec)
        yield made
        db.session.rollback()
        for uid in made["users"]:
            Notification.query.filter_by(user_id=uid).delete()
            APIToken.query.filter_by(user_id=uid).delete()
            RecordingSession.query.filter_by(user_id=uid).delete()
            Recording.query.filter_by(user_id=uid).delete()
            User.query.filter_by(id=uid).delete()
        db.session.commit()


def _staging():
    return os.path.join(app.config["UPLOAD_FOLDER"], f"stg_{uuid.uuid4().hex[:6]}")


def _recorder_session(client):
    """The session the recorder opens when a recording starts below the quota."""
    resp = client.post("/upload/session", json={"mime_type": "audio/webm"})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["session_id"]


def _status(session_id):
    db.session.expire_all()
    return db.session.get(RecordingSession, session_id).status
