"""Trim upload helpers shared by the trim tests.

Moved verbatim out of tests/test_upload_trim.py so importing tests no longer
depend on that test module.
"""
import io
import secrets
import subprocess

from src.app import app, db
from src.models import APIToken
from src.utils.token_auth import hash_token
HEAD_HZ = 220


TAIL_HZ = 880


def _two_tone_mp3(path):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"sine=frequency={HEAD_HZ}:duration=3",
         "-f", "lavfi", "-i", f"sine=frequency={TAIL_HZ}:duration=3",
         "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1",
         "-c:a", "libmp3lame", "-b:a", "128k", str(path)],
        check=True, capture_output=True)
    return path.read_bytes()


def _post_upload(uid, payload, filename, fields=None):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    data = {"file": (io.BytesIO(payload), filename)}
    if fields:
        data.update(fields)
    return client.post("/upload", data=data, content_type="multipart/form-data")


def _post_api(token, payload, filename, fields=None):
    client = app.test_client()
    data = {"file": (io.BytesIO(payload), filename)}
    if fields:
        data.update(fields)
    return client.post("/api/v1/recordings/upload", data=data, content_type="multipart/form-data",
                       headers={"X-API-Token": token})


def _token(uid):
    plaintext = f"trim-{secrets.token_urlsafe(16)}"
    db.session.add(APIToken(user_id=uid, token_hash=hash_token(plaintext), name="trim"))
    db.session.commit()
    return plaintext
