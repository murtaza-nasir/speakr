"""Fake storage and upload helpers for the sliced/join upload tests.

Moved verbatim out of tests/test_upload_join.py so importing tests no longer
depend on that test module. The app.config line mirrors the source module:
tests that imported the helpers from there got CSRF disabled at import time.
"""
import io
import os
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from src.app import app

app.config["WTF_CSRF_ENABLED"] = False
class _Stored:
    def __init__(self, locator):
        self.locator = locator
        self.key = locator


class _FakeStorage:
    """Upload-side fake: records stored and deleted locators, moves nothing."""

    def __init__(self, staging):
        self.staging = str(staging)
        self.stored = []
        self.deleted = []

    def get_staging_dir(self):
        os.makedirs(self.staging, exist_ok=True)
        return self.staging

    def build_recording_key(self, original_filename, recording_id=None, *, now=None):
        return f"recordings/test/{recording_id}/{uuid.uuid4().hex[:6]}_{original_filename}"

    def upload_local_file(self, local_path, key, *, content_type=None, delete_source=False):
        self.stored.append(key)
        return _Stored(f"local://{key}")

    def delete(self, locator, missing_ok=True):
        self.deleted.append(locator)
        return True

    def exists(self, locator):
        return locator not in self.deleted


@contextmanager
def _upload_mocks(staging, durations=None):
    storage = _FakeStorage(staging)
    durations = list(durations or [])

    def _convert(filepath, **kwargs):
        r = MagicMock()
        r.output_path = filepath
        r.was_converted = r.was_compressed = False
        return r

    def _duration(path, timeout=30, **kwargs):
        return durations.pop(0) if durations else 60.0

    with patch("src.services.recording_ingestion.get_storage_service", return_value=storage), \
         patch("src.services.recording_ingestion.get_codec_info",
               return_value={"has_video": False, "audio_codec": "mp3", "duration": 60.0}), \
         patch("src.services.recording_ingestion.convert_if_needed", side_effect=_convert), \
         patch("src.services.recording_ingestion.get_duration", side_effect=_duration), \
         patch("src.services.recording_ingestion.get_creation_date", return_value=None), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as webhook, \
         patch("src.services.job_queue.job_queue.enqueue", return_value=1) as enqueue:
        yield storage, enqueue, webhook


def _part(client, group, index, count, name=None, payload=None, **form):
    data = {"join_group": group, "join_index": str(index), "join_count": str(count)}
    data.update(form)
    data["file"] = (io.BytesIO(payload or os.urandom(2048)), name or f"meeting_part{index + 1}.mp3")
    return client.post("/upload", data=data, content_type="multipart/form-data")
