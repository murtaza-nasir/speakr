"""Every path that stores a client's meeting date, driven through the same cases.

The paths: the web save (POST /save), the API v1 PATCH, the web upload
(POST /upload) and the API v1 upload. Each reads the value with
parse_meeting_date (src/utils/dates.py), so each stores the same datetime
for the same text: a date alone at noon UTC, a datetime with a zone in UTC,
a datetime without a zone as it is (UTC). The watch folder and the ASR Voice
Recorder upload hand their dates to the same ingestion as the web upload,
and the duplicate lookup of an upload reads the date the same way.

The paths differ only in their answer to a value that is not a date: the
API answers 400 invalid_meeting_date and changes nothing, the web save
keeps the stored date and saves the other fields, and the web upload takes
the date from the file.
"""
import io
import os
import sys
from datetime import datetime
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording
from src.utils.dates import MeetingDateError, parse_meeting_date

from tests.test_folder_group_shares import _client, team  # noqa: F401  (fixture)
from tests.test_upload_join import _upload_mocks

app.config["WTF_CSRF_ENABLED"] = False

# text -> the stored naive UTC datetime
VALID = [
    ("2026-03-10", datetime(2026, 3, 10, 12, 0)),
    ("  2026-03-10  ", datetime(2026, 3, 10, 12, 0)),
    ("2026-03-10T09:15:00+02:00", datetime(2026, 3, 10, 7, 15)),
    ("2026-03-10T21:15:00-05:00", datetime(2026, 3, 11, 2, 15)),
    ("2026-03-10T09:15:00Z", datetime(2026, 3, 10, 9, 15)),
    ("2026-03-10T09:15:00", datetime(2026, 3, 10, 9, 15)),
    ("2026-03-10T09:15:00.123456", datetime(2026, 3, 10, 9, 15, 0, 123456)),
    # The ends of the range (src/utils/dates.py, DATE_MIN and DATE_MAX).
    ("1800-01-01", datetime(1800, 1, 1, 12, 0)),
    ("1850-06-01T08:00:00Z", datetime(1850, 6, 1, 8, 0)),
    ("2100-12-31T23:59:59Z", datetime(2100, 12, 31, 23, 59, 59)),
]
INVALID = ["not a date", "2026-02-30", "2026-03-10T25:00", "10/03/2026"]
OUT_OF_RANGE = ["1799-12-31", "2101-01-01T00:00:00Z", "0001-01-01T00:00:00+05:00",
                "9999-12-31T23:00:00-05:00"]
EMPTY = ["", "   ", "\t\n"]

PATCH_PATHS = ["web_save", "v1_patch"]
UPLOAD_PATHS = ["/upload", "/api/v1/recordings/upload"]
# The file date an upload falls back to (file_last_modified), 2020-01-02 03:04:05 UTC.
FILE_MS = 1577934245000
FILE_DATE = datetime(2020, 1, 2, 3, 4, 5)
STORED = datetime(2025, 6, 7, 8, 9)


# ----------------------------------------------------------------- the owner


@pytest.mark.parametrize("text,expected", VALID)
def test_the_owner_reads_a_valid_value(text, expected):
    assert parse_meeting_date(text) == expected


@pytest.mark.parametrize("text", [None] + EMPTY)
def test_the_owner_reads_an_empty_value_as_no_date(text):
    assert parse_meeting_date(text) is None


@pytest.mark.parametrize("value", INVALID + OUT_OF_RANGE + [20260310, ["2026-03-10"]])
def test_the_owner_refuses_a_value_that_is_not_a_date(value):
    with pytest.raises(MeetingDateError):
        parse_meeting_date(value)


def test_a_date_alone_is_the_same_day_from_utc_minus_11_to_plus_11():
    from datetime import timedelta, timezone
    stored = parse_meeting_date("2026-03-10").replace(tzinfo=timezone.utc)
    for hours in range(-11, 12):
        assert stored.astimezone(timezone(timedelta(hours=hours))).date().isoformat() == "2026-03-10"


# ------------------------------------------------------------ edit paths


@pytest.fixture
def owner(team):
    t = team
    yield t


def _recording(t):
    rec = t["recording"]()
    rec.meeting_date = STORED
    db.session.commit()
    return rec


def _edit(path, t, rec_id, value, **extra):
    client = _client(t["owner"])
    body = {"meeting_date": value, **extra}
    with patch("src.api.recordings.export_recording"):
        if path == "web_save":
            return client.post("/save", json={"id": rec_id, **body})
        return client.patch(f"/api/v1/recordings/{rec_id}", json=body)


def _stored(rec_id):
    db.session.expire_all()
    return db.session.get(Recording, rec_id)


@pytest.mark.parametrize("path", PATCH_PATHS)
@pytest.mark.parametrize("text,expected", VALID)
def test_an_edit_stores_the_parsed_date(owner, path, text, expected):
    rec = _recording(owner)
    resp = _edit(path, owner, rec.id, text)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(rec.id).meeting_date == expected


@pytest.mark.parametrize("path", PATCH_PATHS)
@pytest.mark.parametrize("value", [None] + EMPTY)
def test_an_empty_or_blank_edit_clears_the_date(owner, path, value):
    rec = _recording(owner)
    resp = _edit(path, owner, rec.id, value)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _stored(rec.id).meeting_date is None


@pytest.mark.parametrize("text", INVALID + OUT_OF_RANGE)
def test_the_v1_patch_refuses_a_bad_date_and_changes_nothing(owner, text):
    rec = _recording(owner)
    resp = _edit("v1_patch", owner, rec.id, text, title="changed")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "invalid_meeting_date"
    stored = _stored(rec.id)
    assert stored.meeting_date == STORED
    assert stored.title == "r"


@pytest.mark.parametrize("text", INVALID + OUT_OF_RANGE)
def test_the_web_save_keeps_the_stored_date_and_saves_the_rest(owner, text):
    rec = _recording(owner)
    resp = _edit("web_save", owner, rec.id, text, title="changed")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    stored = _stored(rec.id)
    assert stored.meeting_date == STORED
    assert stored.title == "changed"


# ---------------------------------------------------------- upload paths


def _upload(t, url, value):
    data = {"file_last_modified": str(FILE_MS),
            "file": (io.BytesIO(os.urandom(2048)), "meeting.mp3")}
    if value is not None:
        data["meeting_date"] = value
    before = {r.id for r in Recording.query.filter_by(user_id=t["owner"].id).all()}
    with _upload_mocks(t["tmp"]):
        resp = _client(t["owner"]).post(url, data=data, content_type="multipart/form-data")
    db.session.expire_all()
    new = [r for r in Recording.query.filter_by(user_id=t["owner"].id).all() if r.id not in before]
    return resp, new


@pytest.mark.parametrize("url", UPLOAD_PATHS)
@pytest.mark.parametrize("text,expected", VALID)
def test_an_upload_stores_the_parsed_date(owner, url, text, expected):
    resp, new = _upload(owner, url, text)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    assert [r.meeting_date for r in new] == [expected]


@pytest.mark.parametrize("url", UPLOAD_PATHS)
@pytest.mark.parametrize("value", [None] + EMPTY)
def test_an_upload_without_a_date_takes_the_file_date(owner, url, value):
    resp, new = _upload(owner, url, value)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    assert [r.meeting_date for r in new] == [FILE_DATE]


@pytest.mark.parametrize("text", INVALID + OUT_OF_RANGE)
def test_the_v1_upload_refuses_a_bad_date_and_stores_nothing(owner, text):
    resp, new = _upload(owner, "/api/v1/recordings/upload", text)
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "invalid_meeting_date"
    assert new == []


@pytest.mark.parametrize("text", INVALID + OUT_OF_RANGE)
def test_the_web_upload_takes_the_file_date_for_a_bad_date(owner, text):
    resp, new = _upload(owner, "/upload", text)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    assert [r.meeting_date for r in new] == [FILE_DATE]


# ------------------------------------------------------- duplicate lookup


@pytest.mark.parametrize("text,expected", VALID)
def test_the_duplicate_lookup_reads_the_date_as_the_upload_stores_it(owner, tmp_path, text, expected):
    """An ASR Voice Recorder retry (reuse_duplicate) finds the recording its
    first delivery stored only when both read the date alike."""
    from src.services.recording_ingestion import lookup_duplicate
    t = owner
    rec = t["recording"]()
    rec.meeting_date = expected
    rec.file_hash = "f" * 64
    rec.processing_source = "upload"
    rec.original_filename = "meeting.mp3"
    db.session.commit()
    with app.test_request_context():
        found = lookup_duplicate(owner=t["owner"], filepath=str(tmp_path / "x"), form={"meeting_date": text},
                                 processing_source="upload", original_filename="meeting.mp3",
                                 reuse_duplicate=True, file_hash="f" * 64)
    assert found.existing is not None and found.existing.id == rec.id
