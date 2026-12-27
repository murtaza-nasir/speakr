"""Upload/write-path helpers for the recordings API tests.

Moved verbatim out of tests/test_cov_recordings_write.py so importing tests
no longer depend on that test module. The app.config line mirrors the source
module: tests that imported the helpers from there got CSRF disabled at
import time.
"""
import io
import os
import uuid
from contextlib import contextmanager, nullcontext
from unittest.mock import MagicMock, patch

from src.app import app, db
from src.models import Folder, Recording, SystemSetting, Tag, User

app.config["WTF_CSRF_ENABLED"] = False
def _mk_user(prefix="up"):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{prefix[:11]}_{suffix}",
        email=f"{prefix}_{suffix}@local.test",
        password="x",
    )
    db.session.add(user)
    db.session.commit()
    return user


def _mk_tag(user, **kwargs):
    tag = Tag(
        name=f"tag_{uuid.uuid4().hex[:8]}",
        user_id=user.id,
        **kwargs,
    )
    db.session.add(tag)
    db.session.commit()
    return tag


def _mk_folder(user, **kwargs):
    # Folders are used only while the admin has them on
    SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
    folder = Folder(
        name=f"folder_{uuid.uuid4().hex[:8]}",
        user_id=user.id,
        **kwargs,
    )
    db.session.add(folder)
    db.session.commit()
    return folder


def _mk_recording(user, **kwargs):
    rec = Recording(
        user_id=user.id,
        title=kwargs.pop("title", f"rec_{uuid.uuid4().hex[:8]}"),
        status=kwargs.pop("status", "COMPLETED"),
        audio_path=kwargs.pop("audio_path", "local://recordings/x.mp3"),
        original_filename=kwargs.pop("original_filename", "x.mp3"),
        **kwargs,
    )
    db.session.add(rec)
    db.session.commit()
    return rec


class _FakeStoredObject:
    def __init__(self, locator, key):
        self.locator = locator
        self.key = key
        self.size = 1024
        self.content_type = None
        self.etag = None


class _FakeStorage:
    """Drop-in fake for StorageService used by the upload route.

    upload_local_file does NOT move any file (delete_source ignored) and just
    returns a StoredObject with a deterministic locator so audio_path gets set.
    """

    def __init__(self, staging_dir):
        self._staging = staging_dir
        self.uploaded = []

    def get_staging_dir(self):
        os.makedirs(self._staging, exist_ok=True)
        return self._staging

    def build_recording_key(self, original_filename, recording_id=None, *, now=None):
        return f"recordings/test/{recording_id}/{original_filename}"

    def upload_local_file(self, local_path, key, *, content_type=None, delete_source=False):
        self.uploaded.append((local_path, key))
        return _FakeStoredObject(locator=f"local://{key}", key=key)

    def exists(self, locator):
        return any(locator == f"local://{key}" for _path, key in self.uploaded)


@contextmanager
def _upload_mocks(staging_dir, has_video=False, audio_codec="mp3", patch_enqueue=True):
    """Patch all external upload effects. convert_if_needed returns the input
    path untouched (no conversion); storage is faked so no file moves.

    patch_enqueue=False keeps the real job queue in place, for tests that
    run the queued job themselves.
    """
    fake_storage = _FakeStorage(staging_dir)

    def _convert(filepath, **kwargs):
        result = MagicMock()
        result.output_path = filepath
        result.was_converted = False
        result.was_compressed = False
        result.original_codec = audio_codec
        result.final_codec = audio_codec
        result.size_reduction_percent = 0.0
        return result

    enqueue_context = (patch("src.services.job_queue.job_queue.enqueue", return_value=1)
                       if patch_enqueue else nullcontext(None))
    with patch("src.services.recording_ingestion.get_storage_service", return_value=fake_storage), \
         patch("src.services.recording_ingestion.get_codec_info",
               return_value={"has_video": has_video, "audio_codec": audio_codec,
                             "video_codec": "h264" if has_video else None, "duration": 12.0}), \
         patch("src.services.recording_ingestion.convert_if_needed", side_effect=_convert), \
         patch("src.services.recording_ingestion.get_duration", return_value=12.0), \
         patch("src.services.recording_ingestion.get_creation_date", return_value=None), \
         enqueue_context as enqueue_mock:
        yield fake_storage, enqueue_mock


def _do_upload(client, filename="sample.mp3", payload=b"\x00" * 4096, **form):
    data = dict(form)
    data["file"] = (io.BytesIO(payload), filename)
    return client.post("/upload", data=data, content_type="multipart/form-data")


def _latest_rec(user):
    return (Recording.query.filter_by(user_id=user.id)
            .order_by(Recording.id.desc()).first())


def _cleanup(*objs):
    for o in objs:
        try:
            db.session.delete(o)
        except Exception:
            pass
    db.session.commit()
