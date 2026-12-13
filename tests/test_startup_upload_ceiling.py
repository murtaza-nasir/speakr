"""The request size the server accepts after a start (src/config/startup.py,
run_startup_tasks).

The start is run with SPEAKR_SKIP_BACKGROUND_TASKS set, so it elects nothing
and starts no thread. Read from the application: MAX_CONTENT_LENGTH is the
larger of the upload limit and the limit of a video kept for its audio, which
is four times the upload limit unless it is set.

Other files cover the elections (test_startup_single_instance.py) and the
change of the limit in System Settings (test_cov_admin.py).

SHARED-DB: the two settings are put back afterwards.
"""

import threading

import pytest

from src.app import app, db
from src.config import startup
from src.models import SystemSetting

MB = 1024 * 1024
KEYS = ("max_file_size_mb", "max_audio_only_video_size_mb")


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.setenv("SPEAKR_SKIP_BACKGROUND_TASKS", "true")
    before = app.config.get("MAX_CONTENT_LENGTH")
    with app.app_context():
        saved = {k: (r.value, r.setting_type) for k in KEYS for r in [SystemSetting.query.filter_by(key=k).first()] if r}

        def start_with(**values):
            for key in KEYS:
                if values.get(key) is None:
                    SystemSetting.query.filter_by(key=key).delete()
                    db.session.commit()
                else:
                    SystemSetting.set_setting(key, values[key], setting_type="integer")
            threads = set(threading.enumerate())
            startup.run_startup_tasks(app)
            assert set(threading.enumerate()) == threads
            return app.config["MAX_CONTENT_LENGTH"]

        yield start_with

        db.session.rollback()
        for key in KEYS:
            SystemSetting.query.filter_by(key=key).delete()
            db.session.commit()
            if key in saved:
                SystemSetting.set_setting(key, saved[key][0], setting_type=saved[key][1])
    app.config["MAX_CONTENT_LENGTH"] = before


@pytest.mark.parametrize("upload,video,ceiling", [
    (100, None, 400),      # the video limit defaults to four times the upload limit
    (100, 150, 150),
    (100, 40, 100),        # a smaller video limit does not lower the ceiling
    (None, None, 1000),    # the shipped upload limit is 250 MB
])
def test_the_request_ceiling_is_the_larger_of_the_upload_and_the_audio_only_video_limit(limits, upload, video, ceiling):
    assert limits(max_file_size_mb=upload, max_audio_only_video_size_mb=video) == ceiling * MB
