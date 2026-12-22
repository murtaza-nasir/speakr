"""Every way of putting a recording in a group folder shares it the same way (#515).

The web move (PUT /api/recordings/<id>/folder) applied the folder's sharing
settings; the v1 update, the v1 batch update, uploads and joined uploads set
folder_id without them.
"""
import io
import os
import sys
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (Recording)
from src.models.upload_join import UploadJoinPart
from src.services import upload_join as uj

from tests.upload_join_support import _upload_mocks

app.config["WTF_CSRF_ENABLED"] = False


from tests.folder_shares_support import _client, team, _shares  # noqa: F401  (fixture)








def _assert_group_shared(t, recording_id, folder):
    shares = _shares(recording_id)
    assert set(shares) == {t["other_admin"].id, t["member"].id}
    assert shares[t["other_admin"].id].can_edit is True
    assert shares[t["member"].id].can_edit is False
    assert all(s.source_type == "group_folder" and s.source_folder_id == folder.id
               and s.owner_id == t["owner"].id for s in shares.values())


def test_web_move_still_shares(team):
    t = team
    f, r = t["folder"](), t["recording"]()
    resp = _client(t["owner"]).put(f"/api/recordings/{r.id}/folder", json={"folder_id": f.id})
    assert resp.status_code == 200
    _assert_group_shared(t, r.id, f)


def test_v1_patch_shares(team):
    t = team
    f, r = t["folder"](), t["recording"]()
    resp = _client(t["owner"]).patch(f"/api/v1/recordings/{r.id}", json={"folder_id": f.id})
    assert resp.status_code == 200
    _assert_group_shared(t, r.id, f)


def test_v1_patch_follows_the_folder_settings(team):
    t = team
    lead_only, neither = t["folder"](auto=False, lead=True), t["folder"](auto=False, lead=False)
    r1, r2 = t["recording"](), t["recording"]()
    client = _client(t["owner"])
    assert client.patch(f"/api/v1/recordings/{r1.id}", json={"folder_id": lead_only.id}).status_code == 200
    assert client.patch(f"/api/v1/recordings/{r2.id}", json={"folder_id": neither.id}).status_code == 200
    assert set(_shares(r1.id)) == {t["other_admin"].id}
    assert _shares(r2.id) == {}


def test_v1_patch_into_a_personal_folder_shares_nothing(team):
    t = team
    personal, r = t["folder"](group_id=None), t["recording"]()
    assert _client(t["owner"]).patch(f"/api/v1/recordings/{r.id}", json={"folder_id": personal.id}).status_code == 200
    assert _shares(r.id) == {}


def test_v1_batch_shares_and_clearing_does_not_fail(team):
    t = team
    f, r1, r2 = t["folder"](), t["recording"](), t["recording"]()
    client = _client(t["owner"])
    resp = client.patch("/api/v1/recordings/batch",
                        json={"recording_ids": [r1.id, r2.id], "updates": {"folder_id": f.id}})
    assert resp.status_code == 200
    _assert_group_shared(t, r1.id, f)
    _assert_group_shared(t, r2.id, f)

    resp = client.patch("/api/v1/recordings/batch",
                        json={"recording_ids": [r1.id], "updates": {"folder_id": None}})
    assert resp.status_code == 200
    assert db.session.get(Recording, r1.id).folder_id is None


@pytest.mark.parametrize("url", ["/upload", "/api/v1/recordings/upload"])
def test_upload_into_a_group_folder_shares(team, url):
    t = team
    f = t["folder"]()
    data = {"folder_id": str(f.id), "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post(url, data=data, content_type="multipart/form-data")
    assert resp.status_code == 202, resp.get_data(as_text=True)
    rec = Recording.query.filter_by(user_id=t["owner"].id, folder_id=f.id).one()
    _assert_group_shared(t, rec.id, f)


def test_joined_upload_into_a_group_folder_shares(team):
    t = team
    f = t["folder"]()
    group_id = uuid.uuid4().hex
    parts = []
    for i in range(2):
        p = UploadJoinPart(user_id=t["owner"].id, group_id=group_id, part_index=i, part_count=2,
                           audio_path=f"local://p{i}", original_filename=f"p{i}.wav",
                           file_size=10, audio_duration_seconds=1.0)
        db.session.add(p)
        parts.append(p)
    db.session.commit()
    assert uj.claim_group(t["owner"].id, group_id, 2) is not None
    with patch("src.services.job_queue.job_queue.enqueue", return_value=1):
        rec = uj.create_joined_recording(t["owner"], parts, folder=f)
    _assert_group_shared(t, rec.id, f)
