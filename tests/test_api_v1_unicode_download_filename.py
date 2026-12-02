"""API v1 audio download keeps the original (possibly non-ASCII) filename (#755).

An uploaded recording stores its uploader's name in
``Recording.original_filename``. The API v1 download used to run it through
``werkzeug.utils.secure_filename``, which drops every non-ASCII character:
``Запись-стерео.mp3`` was offered as ``-.mp3`` and ``Запись.mp3`` as a bare
``mp3``. The object-storage branch, which formats the presigned
Content-Disposition itself, sent no ``filename*`` at all.

The download is now the original name minus the characters illegal in a
filename, advertised as ``filename="<ascii fallback>"; filename*=UTF-8''...``
(local branch: the response header; object storage: the presigned
``ResponseContentDisposition`` parameter).

SHARED-DB: the user, token and recordings this test creates are removed
afterwards.
"""

import os
import secrets
import sys
import tempfile
from urllib.parse import unquote

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.api.api_v1 as api_v1
from src.app import app, db
from src.models import APIToken, Recording, User
from src.services.storage.service import StorageService
from src.utils.token_auth import hash_token

NAMES = [
    ("Запись-стерео.mp3", ".mp3"),
    ("case13_unicode-Запись-日本語.mp3", ".mp3"),
    ("case14_unicode_only-Запись.mp3", ".mp3"),
    ("Запись.mp3", ".mp3"),
]


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        user = User(username=f"dl755_{s}", email=f"dl755_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        token = f"tok-{secrets.token_urlsafe(16)}"
        db.session.add(APIToken(user_id=user.id, token_hash=hash_token(token), name="dl755"))
        db.session.commit()
        ids = dict(user=user.id, token=token, recordings=[])
    yield ids
    with app.app_context():
        db.session.rollback()
        Recording.query.filter(Recording.id.in_(ids["recordings"] or [-1])).delete(synchronize_session=False)
        APIToken.query.filter_by(user_id=ids["user"]).delete(synchronize_session=False)
        User.query.filter_by(id=ids["user"]).delete(synchronize_session=False)
        db.session.commit()


def _add_recording(world, original_filename, audio_path):
    with app.app_context():
        rec = Recording(user_id=world["user"], title=None, status="COMPLETED",
                        original_filename=original_filename, audio_path=audio_path,
                        mime_type="audio/mpeg", transcription="t")
        db.session.add(rec)
        db.session.commit()
        world["recordings"].append(rec.id)
        return rec.id


@pytest.fixture
def local_audio():
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.write(fd, b"ID3bytes")
    os.close(fd)
    yield path
    os.remove(path)


@pytest.mark.parametrize("original,extension", NAMES)
def test_local_download_keeps_non_ascii_name(world, local_audio, monkeypatch, original, extension):
    """The local branch's header carries the original name in filename*."""
    service = StorageService()          # real local backend
    monkeypatch.setattr(api_v1, "get_storage_service", lambda: service)
    rid = _add_recording(world, original, local_audio)

    with app.test_client() as c:
        resp = c.get(f"/api/v1/recordings/{rid}/audio?download=true",
                     headers={"Authorization": f"Bearer {world['token']}"})

    assert resp.status_code == 200
    disposition = resp.headers["Content-Disposition"]
    assert disposition.startswith("attachment; ")
    marker = "filename*=UTF-8''"
    # The ASCII fallback is the recording id, so two Cyrillic names never
    # collapse into the same "-.mp3".
    assert f'filename="recording-{rid}{extension}"' in disposition
    assert unquote(disposition.split(marker, 1)[1]) == original
    assert "-.mp3" not in disposition


@pytest.mark.parametrize("original,extension", NAMES)
def test_object_storage_presign_keeps_non_ascii_name(world, monkeypatch, original, extension):
    """The presigned ResponseContentDisposition carries filename* too."""
    captured = {}

    class _FakeS3:
        def presign_get_url(self, locator, *, expires_seconds, response_content_type=None,
                            response_content_disposition=None, endpoint_url=None):
            captured["disposition"] = response_content_disposition
            return "https://s3.example/x?signature=1"

    service = StorageService()
    service.s3 = _FakeS3()
    monkeypatch.setattr(api_v1, "get_storage_service", lambda: service)
    rid = _add_recording(world, original, "s3://bucket/audio/x.mp3")

    with app.test_client() as c:
        resp = c.get(f"/api/v1/recordings/{rid}/audio?download=true",
                     headers={"Authorization": f"Bearer {world['token']}"})

    assert resp.status_code == 302
    disposition = captured["disposition"]
    assert f'filename="recording-{rid}{extension}"' in disposition
    assert unquote(disposition.split("filename*=UTF-8''", 1)[1]) == original


def test_ascii_name_is_sent_plain_without_filename_star(world, local_audio, monkeypatch):
    """An ASCII name stays a plain filename= parameter, unchanged."""
    service = StorageService()
    monkeypatch.setattr(api_v1, "get_storage_service", lambda: service)
    rid = _add_recording(world, "team sync.mp3", local_audio)

    with app.test_client() as c:
        resp = c.get(f"/api/v1/recordings/{rid}/audio?download=true",
                     headers={"Authorization": f"Bearer {world['token']}"})

    assert resp.headers["Content-Disposition"] == 'attachment; filename="team sync.mp3"'


def test_download_name_drops_only_illegal_characters():
    from src.utils.content_disposition import clean_download_name, download_names

    assert clean_download_name('a/b:c"d|e?f*g.mp3') == "abcdefg.mp3"
    name, fallback = download_names("Запись-стерео.mp3", 42)
    assert (name, fallback) == ("Запись-стерео.mp3", "recording-42.mp3")


def test_download_name_falls_back_when_nothing_survives():
    """`Запись.mp3` used to become a bare `mp3`: no dot, no extension."""
    from src.utils.content_disposition import download_names

    assert download_names("<>:.mp3", 7) == ("recording-7.mp3", "recording-7.mp3")
    assert download_names(None, 7) == ("recording-7.mp3", "recording-7.mp3")
    assert download_names("notes.wav", 7) == ("notes.wav", "recording-7.wav")


def test_content_disposition_escapes_quotes_in_the_fallback():
    from src.utils.content_disposition import content_disposition

    header = content_disposition("Запись.txt", 'rec"ording.txt')
    assert 'filename="rec\\"ording.txt"' in header
    assert header.endswith("filename*=UTF-8''%D0%97%D0%B0%D0%BF%D0%B8%D1%81%D1%8C.txt")
