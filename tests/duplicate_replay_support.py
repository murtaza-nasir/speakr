"""The System Setting replay_duplicate_uploads, pinned for one test.

``replay_setting(True)`` and ``replay_setting(False)`` pin the value the
upload pipeline reads, whatever is saved or set in the environment of the
test run. tests/test_duplicate_replay_setting.py also saves the setting and
sets the environment variable once each, to show both reach the pipeline.
"""

from contextlib import contextmanager
from unittest.mock import patch

KEY = "replay_duplicate_uploads"
ENV = "REPLAY_DUPLICATE_UPLOADS"


@contextmanager
def replay_setting(on):
    # A hot setting is read as a module attribute; a test may set it there.
    with patch("src.services.recording_ingestion.REPLAY_DUPLICATE_UPLOADS", bool(on), create=True):
        yield
