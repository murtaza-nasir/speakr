"""Server side of DISABLE_BROWSER_RECORDING (#797).

With the hot setting disable_browser_recording on, no new recording can be
started in the browser, and no upload is exempt from the storage quota as a
recording made in the app. A recorder session opened before the setting was
turned on can still take chunks, be finalized or be deleted, so a recording
left unfinished is not lost. Sliced uploads of files are unaffected.
"""

import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
app.config["WTF_CSRF_ENABLED"] = False
from src.models import Recording, RecordingSession, SystemSetting
from src.utils import system_settings
from tests.recordings_write_support import _do_upload, _upload_mocks
from tests.support import login_clearing as _login
from tests.storage_quota_support import MB, _recorder_session, _staging, _status, world  # noqa: F401

KEY = 'disable_browser_recording'
ENV = 'DISABLE_BROWSER_RECORDING'


@pytest.fixture
def recording_off(world, monkeypatch):
    """Returns a switch for the flag: through .env, with no saved value."""
    monkeypatch.delenv(ENV, raising=False)
    row = SystemSetting.query.filter_by(key=KEY).first()
    saved = row.value if row else None
    if saved is not None:
        system_settings.save(KEY, None)

    def switch(on):
        if on:
            monkeypatch.setenv(ENV, 'true')
        else:
            monkeypatch.delenv(ENV, raising=False)

    yield switch
    db.session.rollback()
    system_settings.save(KEY, saved)


def _client(world, quota_mb=None):
    u = world["user"](quota_mb=quota_mb)
    client = app.test_client()
    _login(client, u)
    return u, client


def test_a_recorder_session_is_refused_while_recording_is_disabled(world, recording_off):
    recording_off(True)
    u, client = _client(world)
    for body in ({"mime_type": "audio/webm"}, None):
        resp = client.post("/upload/session", json=body) if body else client.post("/upload/session")
        assert resp.status_code == 403
        assert resp.get_json()["code"] == "browser_recording_disabled"
        assert resp.get_json()["error"]
    assert RecordingSession.query.filter_by(user_id=u.id).count() == 0


def test_a_sliced_upload_still_opens_while_recording_is_disabled(world, recording_off):
    recording_off(True)
    _, client = _client(world)
    resp = client.post("/upload/session", json={"filename": "talk.mp3", "total_bytes": 1000})
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["kind"] == "sliced_upload"
    assert client.delete(f"/upload/session/{resp.get_json()['session_id']}").status_code == 204


def test_the_saved_setting_applies_without_a_restart(world, recording_off):
    _, client = _client(world)
    system_settings.save(KEY, 'true')
    resp = client.post("/upload/session", json={"mime_type": "audio/webm"})
    assert resp.status_code == 403 and resp.get_json()["code"] == "browser_recording_disabled"
    system_settings.save(KEY, 'false')
    resp = client.post("/upload/session", json={"mime_type": "audio/webm"})
    assert resp.status_code == 201
    client.delete(f"/upload/session/{resp.get_json()['session_id']}")


def test_a_session_opened_before_can_still_be_finished(world, recording_off):
    """A recording left unfinished before the setting was turned on takes its
    last chunks and is finalized into a recording."""
    _, client = _client(world)
    session_id = _recorder_session(client)
    recording_off(True)
    resp = client.post(f"/upload/session/{session_id}/chunks/1", data=b"\x00" * 100,
                       content_type="application/octet-stream")
    assert resp.status_code == 204
    with patch("src.services.job_queue.job_queue.enqueue", return_value=999):
        resp = client.post(f"/upload/session/{session_id}/finalize", json={"title": "Before"})
    assert resp.status_code == 202, resp.get_json()
    recording = db.session.get(Recording, resp.get_json()["recording_id"])
    assert recording is not None and recording.status == "STITCHING"
    from src.api.recording_sessions import _remove_session_dir
    _remove_session_dir(session_id)


def test_a_session_opened_before_can_still_be_deleted(world, recording_off):
    _, client = _client(world)
    session_id = _recorder_session(client)
    client.post(f"/upload/session/{session_id}/chunks/1", data=b"\x00" * 100,
                content_type="application/octet-stream")
    recording_off(True)
    assert client.delete(f"/upload/session/{session_id}").status_code == 204
    assert _status(session_id) == "aborted"


def test_an_upload_from_the_recorder_gets_the_quota_check(world, recording_off):
    """POST /upload: the session no longer exempts the file. It is still used
    up, so that cleanup does not finalize its chunks into a second copy."""
    u, client = _client(world, quota_mb=1)
    session_id = _recorder_session(client)              # started below the quota
    world["rec"](u, MB)                                  # full by the end
    recording_off(True)
    with _upload_mocks(_staging()):
        resp = _do_upload(client, payload=b"\x00" * 4096, from_recorder="true",
                          recording_session_id=session_id)
    assert resp.status_code == 507 and resp.get_json()["code"] == "storage_quota_exceeded"
    assert _status(session_id) == "aborted"


def test_an_upload_from_the_recorder_that_fits_is_accepted(world, recording_off):
    u, client = _client(world, quota_mb=1)
    session_id = _recorder_session(client)
    recording_off(True)
    with _upload_mocks(_staging()):
        resp = _do_upload(client, payload=b"\x00" * 4096, from_recorder="true",
                          recording_session_id=session_id)
    assert resp.status_code == 202
    assert _status(session_id) == "aborted"


def test_a_sliced_upload_from_the_recorder_gets_the_quota_check(world, recording_off):
    u, client = _client(world, quota_mb=1)
    session_id = _recorder_session(client)
    world["rec"](u, MB)
    recording_off(True)
    body = {"filename": "a.webm", "total_bytes": 4 * MB, "from_recorder": True,
            "recording_session_id": session_id}
    resp = client.post("/upload/session", json=body)
    assert resp.status_code == 507
    assert _status(session_id) == "recording"
    client.delete(f"/upload/session/{session_id}")


def test_upload_recorded_in_app_is_false_while_recording_is_disabled(world, recording_off):
    from src.services.recording_ingestion import upload_recorded_in_app
    u, client = _client(world)
    session_id = _recorder_session(client)
    recording_off(True)
    with app.test_request_context("/upload"):
        assert upload_recorded_in_app(u, {"from_recorder": "true",
                                          "recording_session_id": session_id}) is False
    assert _status(session_id) == "aborted"
