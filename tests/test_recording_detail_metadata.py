"""GET /api/recordings/<id>?include=metadata returns the detail payload without
the transcript bodies, with has_transcription / has_transcription_translation
flags for the web app's lazy transcript loading. The full detail answer is
unchanged for existing clients, and an unknown include value is a 400."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording
from src.utils.localization import translate
from tests.support import login_client


def _set_transcripts(recording_id, transcription, translation):
    with app.app_context():
        recording = db.session.get(Recording, recording_id)
        recording.transcription = transcription
        recording.transcription_translation = translation
        db.session.commit()


def test_metadata_omits_both_transcript_bodies_and_reports_their_presence(world):
    client = login_client(app, world["owner"])
    _set_transcripts(world["rec"], '{"segments": []}', '{"segments": [{"text": "t"}]}')
    full = client.get(f"/api/recordings/{world['rec']}")
    assert full.status_code == 200
    full_body = full.get_json()
    assert full_body["transcription"] and full_body["transcription_translation"]
    assert "has_transcription" not in full_body
    assert "has_transcription_translation" not in full_body

    meta = client.get(f"/api/recordings/{world['rec']}?include=metadata")
    assert meta.status_code == 200
    body = meta.get_json()
    assert "transcription" not in body
    assert "transcription_translation" not in body
    assert body["has_transcription"] is True
    assert body["has_transcription_translation"] is True
    assert body["title"] == full_body["title"]
    assert body["status"] == full_body["status"]
    assert body["tags"] == full_body["tags"]
    assert body["summary"] == full_body["summary"]
    assert {k: v for k, v in body.items()
            if k not in ("has_transcription", "has_transcription_translation")} == {
        k: v for k, v in full_body.items()
        if k not in ("transcription", "transcription_translation")
    }


def test_metadata_flags_are_false_without_transcripts(world):
    client = login_client(app, world["owner"])
    _set_transcripts(world["rec"], None, None)
    meta = client.get(f"/api/recordings/{world['rec']}?include=metadata")
    assert meta.status_code == 200
    body = meta.get_json()
    assert "transcription" not in body and "transcription_translation" not in body
    assert body["has_transcription"] is False
    assert body["has_transcription_translation"] is False


def test_metadata_etag_is_separate_from_the_full_etag_and_revalidates(world):
    client = login_client(app, world["owner"])
    url = f"/api/recordings/{world['rec']}"
    full = client.get(url)
    meta = client.get(f"{url}?include=metadata")
    assert full.status_code == 200 and meta.status_code == 200
    full_etag, meta_etag = full.headers["ETag"], meta.headers["ETag"]
    assert meta_etag.startswith('W/"') and meta_etag != full_etag
    assert meta.headers["Cache-Control"] == "private, no-store"

    again = client.get(f"{url}?include=metadata", headers={"If-None-Match": meta_etag})
    assert again.status_code == 304 and again.get_data() == b""
    cross = client.get(url, headers={"If-None-Match": meta_etag})
    assert cross.status_code == 200

    with app.app_context():
        recording = db.session.get(Recording, world["rec"])
        recording.title = "Renamed"
        db.session.commit()
    changed = client.get(f"{url}?include=metadata", headers={"If-None-Match": meta_etag})
    assert changed.status_code == 200 and changed.headers["ETag"] != meta_etag
    assert changed.get_json()["title"] == "Renamed"


def test_invalid_include_is_a_localized_400(world):
    client = login_client(app, world["owner"])
    for value in ("full", "", "metadata,transcription"):
        resp = client.get(f"/api/recordings/{world['rec']}?include={value}",
                          headers={"Accept-Language": "en"})
        assert resp.status_code == 400
        assert resp.get_json() == {
            "error": translate("server.apiError.invalid_include", "en"),
            "code": "invalid_parameter",
        }


def test_invalid_include_follows_the_user_language(world):
    from src.models import User
    with app.app_context():
        user = db.session.get(User, world["owner"])
        user.ui_language = "de"
        db.session.commit()
    client = login_client(app, world["owner"])
    resp = client.get(f"/api/recordings/{world['rec']}?include=full")
    assert resp.status_code == 400
    assert resp.get_json() == {
        "error": translate("server.apiError.invalid_include", "de"),
        "code": "invalid_parameter",
    }


def test_metadata_respects_access(world):
    owner = login_client(app, world["owner"])
    other = login_client(app, world["admin"])
    meta = owner.get(f"/api/recordings/{world['rec']}?include=metadata")
    denied = other.get(f"/api/recordings/{world['rec']}?include=metadata",
                       headers={"If-None-Match": meta.headers["ETag"]})
    assert denied.status_code in (403, 404)
    assert "ETag" not in denied.headers
    assert "transcription" not in denied.get_json()
