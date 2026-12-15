"""Uploads are staged and hashed in 1 MiB pieces (#711).

Werkzeug copies an upload in 16 KiB pieces by default and the hash read 8 KiB
at a time; both are slow on Docker Desktop bind mounts and SMB/NFS shares.
Every HTTP upload is staged through ``FileStorageSource.save`` (web, API v1,
share target, recording sessions), the incognito route saves its temporary
file itself, and both now pass a 1 MiB buffer.

SHARED-DB: the incognito user is removed afterwards.
"""
import hashlib
import io
import os
import uuid
from unittest.mock import patch

import pytest
from werkzeug.datastructures import FileStorage

import src.api.recordings as rec_api
from src.app import app, db
from src.models import Recording, User
from src.services.recording_source import UPLOAD_BUFFER_BYTES, FileStorageSource, PathSource
from src.utils import file_hash
from src.utils.file_hash import HASH_CHUNK_BYTES, compute_file_sha256

app.config["WTF_CSRF_ENABLED"] = False

MIB = 1024 * 1024


def test_the_buffers_are_one_mebibyte():
    assert UPLOAD_BUFFER_BYTES == MIB
    assert HASH_CHUNK_BYTES == MIB


def test_an_upload_is_staged_with_the_large_buffer(tmp_path):
    payload = os.urandom(MIB * 2 + 123)
    storage = FileStorage(stream=io.BytesIO(payload), filename="talk.mp4")
    seen = {}
    original = FileStorage.save

    def save(self, dst, buffer_size=16384):
        seen["buffer_size"] = buffer_size
        return original(self, dst, buffer_size=buffer_size)

    target = tmp_path / "staged.mp4"
    with patch.object(FileStorage, "save", save):
        FileStorageSource(storage).save(str(target))
    assert seen["buffer_size"] == MIB
    assert target.read_bytes() == payload


def test_an_upload_is_staged_and_hashed_with_the_large_buffer_in_one_pass(tmp_path):
    payload = os.urandom(MIB * 2 + 123)
    storage = FileStorage(stream=io.BytesIO(payload), filename="talk.mp4")
    seen = {}
    original = FileStorage.save

    def save(self, dst, buffer_size=16384):
        seen["buffer_size"] = buffer_size
        return original(self, dst, buffer_size=buffer_size)

    target = tmp_path / "staged.mp4"
    with patch.object(FileStorage, "save", save):
        digest = FileStorageSource(storage).save_and_hash(str(target))
    assert seen["buffer_size"] == MIB
    assert target.read_bytes() == payload
    assert digest == hashlib.sha256(payload).hexdigest()
    assert storage.stream.tell() == len(payload)


def test_a_path_source_is_staged_and_hashed_in_hash_chunks(tmp_path):
    payload = os.urandom(MIB * 2 + 7)
    source = tmp_path / "source.bin"
    source.write_bytes(payload)
    target = tmp_path / "staged.bin"
    sizes = []
    real_open = open

    class Recorder:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()
            return False

        def read(self, size=-1):
            sizes.append(size)
            return self._handle.read(size)

        def write(self, data):
            return self._handle.write(data)

    def fake_open(name, mode="r", *args, **kwargs):
        handle = real_open(name, mode, *args, **kwargs)
        if os.fspath(name) == str(source) and "r" in mode:
            return Recorder(handle)
        return handle

    with patch("builtins.open", fake_open):
        digest = PathSource(str(source)).save_and_hash(str(target))
    assert digest == hashlib.sha256(payload).hexdigest()
    assert target.read_bytes() == payload
    assert set(sizes) == {MIB}
    assert len(sizes) == 4  # three reads with data, one empty read at the end


def test_the_hash_reads_large_chunks_and_matches_hashlib(tmp_path):
    payload = os.urandom(MIB * 3 + 7)
    path = tmp_path / "big.bin"
    path.write_bytes(payload)
    sizes = []
    real_open = open

    class Recorder:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()
            return False

        def read(self, size=-1):
            sizes.append(size)
            return self._handle.read(size)

    def fake_open(name, mode="r", *args, **kwargs):
        return Recorder(real_open(name, mode, *args, **kwargs))

    with patch("builtins.open", fake_open):
        digest = compute_file_sha256(str(path))
    assert digest == hashlib.sha256(payload).hexdigest()
    assert set(sizes) == {MIB}
    assert len(sizes) == 5  # four reads with data, one empty read at the end
    # An explicit chunk size is still honoured.
    assert file_hash.compute_file_sha256(str(path), chunk_size=4096) == digest


@pytest.fixture
def incognito_client(tmp_path, monkeypatch):
    monkeypatch.setenv("INCOGNITO_TEMP_DIR", str(tmp_path / "incognito"))
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f"incbuf_{suffix}", email=f"incbuf_{suffix}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        uid = user.id
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    yield client
    with app.app_context():
        db.session.rollback()
        Recording.query.filter_by(user_id=uid).delete()
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


def test_an_incognito_upload_is_saved_with_the_large_buffer(incognito_client):
    seen = {}
    original = FileStorage.save

    def save(self, dst, buffer_size=16384):
        seen["buffer_size"] = buffer_size
        return original(self, dst, buffer_size=buffer_size)

    def transcribe(filepath, **kwargs):
        seen["size"] = os.path.getsize(filepath)
        return {"transcription": "ok", "title": "Incognito Recording"}

    payload = b"RIFF" + os.urandom(4096)
    data = {"file": (io.BytesIO(payload), "clip.wav")}
    with patch.object(FileStorage, "save", save), \
         patch.object(rec_api, "ENABLE_INCOGNITO_MODE", True), \
         patch("src.tasks.processing.transcribe_incognito", side_effect=transcribe):
        response = incognito_client.post("/api/recordings/incognito", data=data,
                                         content_type="multipart/form-data")
    assert response.status_code == 200, response.get_data(as_text=True)
    assert seen["buffer_size"] == MIB
    assert seen["size"] == len(payload)
