"""Weak ETags on the web recording list and detail routes."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording
from tests.support import login_client


def _rename(recording_id, title):
    with app.app_context():
        recording = db.session.get(Recording, recording_id)
        recording.title = title
        db.session.commit()


def test_list_answers_304_until_a_recording_changes(world):
    client = login_client(app, world["owner"])
    first = client.get("/api/recordings")
    etag = first.headers.get("ETag")
    assert first.status_code == 200 and etag and etag.startswith('W/"')
    assert first.headers["Cache-Control"] == "private, no-store"

    again = client.get("/api/recordings", headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.get_data() == b""
    assert again.headers["ETag"] == etag
    assert again.headers["Cache-Control"] == "private, no-store"

    _rename(world["rec"], "Sync, renamed")
    after = client.get("/api/recordings", headers={"If-None-Match": etag})
    assert after.status_code == 200 and after.headers["ETag"] != etag
    assert after.get_json()["recordings"][0]["title"] == "Sync, renamed"


def test_list_etag_follows_the_query_parameters(world):
    client = login_client(app, world["owner"])
    plain = client.get("/api/recordings").headers["ETag"]
    filtered = client.get("/api/recordings?per_page=10")
    assert filtered.status_code == 200
    assert filtered.headers["ETag"] != plain
    same_url = client.get("/api/recordings?per_page=10", headers={"If-None-Match": filtered.headers["ETag"]})
    assert same_url.status_code == 304


def test_detail_answers_304_until_the_recording_changes(world):
    client = login_client(app, world["owner"])
    url = f"/api/recordings/{world['rec']}"
    first = client.get(url)
    etag = first.headers.get("ETag")
    assert first.status_code == 200 and etag and etag.startswith('W/"')
    assert first.headers["Cache-Control"] == "private, no-store"

    again = client.get(url, headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.get_data() == b""
    assert again.headers["ETag"] == etag

    _rename(world["rec"], "New title")
    after = client.get(url, headers={"If-None-Match": etag})
    assert after.status_code == 200 and after.headers["ETag"] != etag
    assert after.get_json()["title"] == "New title"


def test_no_access_never_gets_304(world):
    owner = login_client(app, world["owner"])
    other = login_client(app, world["admin"])
    detail_etag = owner.get(f"/api/recordings/{world['rec']}").headers["ETag"]
    list_etag = owner.get("/api/recordings").headers["ETag"]

    denied = other.get(f"/api/recordings/{world['rec']}",
                       headers={"If-None-Match": detail_etag})
    assert denied.status_code in (403, 404) and "ETag" not in denied.headers

    theirs = other.get("/api/recordings", headers={"If-None-Match": list_etag})
    assert theirs.status_code == 200 and theirs.headers["ETag"] != list_etag
    assert theirs.get_json()["recordings"] == []
