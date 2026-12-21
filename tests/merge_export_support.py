"""Fake storage and endpoint mocks for the merge/export tests.

Moved verbatim out of tests/test_merge_export_features.py so importing tests
no longer depend on that test module. The app.config line mirrors the source
module: tests that imported the helpers from there got CSRF disabled at
import time.
"""
import uuid
from contextlib import contextmanager
from unittest.mock import patch

from src.app import app

app.config["WTF_CSRF_ENABLED"] = False
class _FakeStoredObject:
    def __init__(self, locator, key):
        self.locator = locator
        self.key = key
        self.size = 1024
        self.content_type = None
        self.etag = None


class _FakeMaterialized:
    def __init__(self, path):
        self.local_path = path


class _FakeStorage:
    def __init__(self):
        self.deleted = []

    def exists(self, locator):
        return True

    @contextmanager
    def materialize(self, locator):
        yield _FakeMaterialized(f"/tmp/{uuid.uuid4().hex}.wav")

    def build_recording_key(self, original_filename, recording_id=None, *, now=None):
        return f"recordings/test/{recording_id}/{original_filename}"

    def upload_local_file(self, local_path, key, *, content_type=None, delete_source=False):
        return _FakeStoredObject(locator=f"local://{key}", key=key)

    def delete(self, locator, missing_ok=True):
        self.deleted.append(locator)
        return True


@contextmanager
def _endpoint_mocks():
    """Mock only the enqueue for the request-phase (create_merge_recording).
    The endpoint does NO ffmpeg — that is deferred to the worker."""
    with patch("src.services.recording_merge.get_storage_service", return_value=_FakeStorage()), \
         patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue_mock:
        yield enqueue_mock
