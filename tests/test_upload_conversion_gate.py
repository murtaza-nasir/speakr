"""The upload request skips the convert job only when that job would change nothing.

Three cases the gate has to get right, each with the real ffprobe/ffmpeg
binaries and the real local storage:

* a name without ASCII letters has no extension in the staging path, while
  the stored file keeps it, and the convert job reads the stored one;
* the request and the convert job both read the connector of the default
  model (asr_config.default_connector), so the connector of the environment
  does not decide while a default model is saved;
* a convert job that runs again after an in-place MP3 remux does not reuse the
  duration read at upload.

SHARED-DB: every case uses its own owner and removes what it created.
"""

import json
import os
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.database import db
from src.models import ProcessingJob, Recording
from src.services.job_queue import job_queue
from src.services.storage import get_storage_service
from src.services.transcription.base import ConnectorSpecifications
from src.utils.audio_conversion import needs_conversion_for_upload
from tests.ingestion_char_support import knobs, media, world  # noqa: F401
from tests.support import needs_ffmpeg_ffprobe

pytestmark = needs_ffmpeg_ffprobe

DEFERRED = {"convert_workers": 1}
WEBM_PROBE = {"audio_codec": "opus", "format_name": "matroska,webm", "has_video": False, "duration": 2.0}


PLAIN = ConnectorSpecifications()
NO_MP3 = ConnectorSpecifications(unsupported_codecs=frozenset({"mp3"}))


@contextmanager
def _connectors(*, default_model=PLAIN, environment=PLAIN):
    """Pin the specifications of the default model's connector and of the environment's."""
    registry = SimpleNamespace(get_active_connector=lambda: SimpleNamespace(specifications=environment))
    with patch("src.services.recording_ingestion.USE_NEW_TRANSCRIPTION_ARCHITECTURE", True), \
            patch("src.config.app_config.USE_NEW_TRANSCRIPTION_ARCHITECTURE", True), \
            patch("src.services.transcription.registry.get_registry", return_value=registry), \
            patch("src.services.asr_config.default_profile_id", return_value="asr_default"), \
            patch("src.services.asr_config.resolve_asr_connector",
                  return_value=(SimpleNamespace(specifications=default_model), None)), \
            patch("src.services.transcription.registry.asr_endpoint_in_use", return_value=False):
        yield


def _first_job(world):
    jobs = ProcessingJob.query.filter_by(user_id=world.uid).order_by(ProcessingJob.id).all()
    assert len(jobs) == 1
    return jobs[0]


# --- the extension of the stored file ------------------------------------------

NON_ASCII_WEBM = [
    "录音.webm",            # Chinese
    "запись.webm",          # Cyrillic
    "تسجيل.webm",           # Arabic
    "录音.weba",
    "запись.weba",
    "تسجيل.weba",
    "会议 notes 第3次.webm",  # mixed
]


@pytest.mark.parametrize("filename", NON_ASCII_WEBM)
def test_a_webm_with_a_non_ascii_name_keeps_its_convert_job(world, media, filename):
    # Connectors that accept Opus, so only the WebM container asks for the job
    with knobs(**DEFERRED), _connectors():
        resp = world.post_upload(media["webm"], filename)
    assert resp.status_code == 202, resp.get_json()
    rec = db.session.get(Recording, resp.get_json()["id"])
    # The stored file has the extension the convert job will read.
    assert os.path.splitext(rec.audio_path)[1] == os.path.splitext(filename)[1]
    assert _first_job(world).job_type == "convert"


@pytest.mark.parametrize("filename", ["录音.mp3", "запись.mp3", "تسجيل.mp3"])
def test_an_mp3_with_a_non_ascii_name_still_skips_the_convert_job(world, media, filename):
    with knobs(**DEFERRED), _connectors():
        resp = world.post_upload(media["mp3"], filename)
    assert resp.status_code == 202, resp.get_json()
    assert _first_job(world).job_type == "transcribe"


def test_the_stored_extension_decides_when_the_staging_path_has_none(tmp_path):
    staged = tmp_path / "20260101_abc_webm"
    staged.write_bytes(b"media")
    assert needs_conversion_for_upload(str(staged), codec_info=WEBM_PROBE, stored_extension=".webm") is True
    assert needs_conversion_for_upload(str(staged), codec_info=WEBM_PROBE, stored_extension=".WEBA") is True
    # Opus in an Ogg file is stored as it arrived
    ogg = {**WEBM_PROBE, "format_name": "ogg"}
    assert needs_conversion_for_upload(str(staged), codec_info=ogg, stored_extension=".ogg") is False


# --- the two connectors ----------------------------------------------------------

def _upload_with_connectors(world, media, *, default_model, environment):
    """Upload an MP3 while the default model's connector and the environment's are as given."""
    with knobs(**DEFERRED), _connectors(default_model=default_model, environment=environment):
        resp = world.post_upload(media["mp3"], "memo.mp3")
    assert resp.status_code == 202, resp.get_json()
    return _first_job(world).job_type


def test_the_environment_connector_does_not_decide_while_a_default_model_is_saved(world, media):
    # The convert job read the environment connector on its own (#809): the
    # request then kept a job that the recording's connector did not need.
    assert _upload_with_connectors(world, media, default_model=PLAIN, environment=NO_MP3) == "transcribe"


def test_the_convert_job_is_kept_when_only_the_default_model_connector_would_convert(world, media):
    assert _upload_with_connectors(world, media, default_model=NO_MP3, environment=PLAIN) == "convert"


def test_the_convert_job_is_skipped_when_neither_connector_would_convert(world, media):
    assert _upload_with_connectors(world, media, default_model=PLAIN, environment=PLAIN) == "transcribe"


# --- a convert job run again after the in-place MP3 remux ------------------------

def _mp3_without_vbr_header(tmp_path):
    path = tmp_path / "noxing.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:a", "libmp3lame", "-b:a", "64k", "-write_xing", "0", str(path)],
                   check=True, capture_output=True)
    return path.read_bytes()


def test_a_convert_job_run_again_after_the_mp3_remux_reads_the_duration_again(world, tmp_path):
    from src.services.upload_conversion import convert_uploaded_recording
    from src.utils.ffmpeg_utils import remux_mp3_in_place
    from src.utils.ffprobe import mp3_duration_is_estimated

    with knobs(**DEFERRED):
        resp = world.post_upload(_mp3_without_vbr_header(tmp_path), "memo.mp3")
    assert resp.status_code == 202, resp.get_json()
    rid = resp.get_json()["id"]
    job = _first_job(world)
    assert job.job_type == "convert"
    params = json.loads(job.params)
    assert params["codec_info"]["audio_codec"] == "mp3"

    # The first run remuxed the stored file and stopped before its commit.
    with get_storage_service().materialize(db.session.get(Recording, rid).audio_path) as stored:
        assert mp3_duration_is_estimated(stored.local_path)
        remux_mp3_in_place(stored.local_path)
        assert not mp3_duration_is_estimated(stored.local_path)

    # The duration carried from the upload no longer describes the file.
    params["duration"] = 999.0
    params["codec_info"]["duration"] = 999.0
    with patch.object(job_queue, "enqueue") as enqueue:
        convert_uploaded_recording(rid, params)
    enqueue.assert_called_once()
    db.session.expire_all()
    assert db.session.get(Recording, rid).audio_duration_seconds == pytest.approx(3.0, abs=0.2)


def test_a_convert_job_still_reuses_the_probe_of_a_file_it_cannot_rewrite(world, media):
    from src.services.upload_conversion import convert_uploaded_recording

    with knobs(**DEFERRED):
        resp = world.post_upload(media["webm"], "meeting.webm")
    rid = resp.get_json()["id"]
    unchanged = lambda path, **kwargs: SimpleNamespace(  # noqa: E731
        output_path=path, was_converted=False, was_compressed=False,
        original_codec="opus", final_codec="opus")
    with patch("src.utils.audio_conversion.convert_if_needed", side_effect=unchanged), \
            patch("src.utils.ffprobe.get_duration") as duration, \
            patch.object(job_queue, "enqueue"):
        convert_uploaded_recording(rid, {"transcribe": {}, "codec_info": WEBM_PROBE, "duration": 123.4})
    duration.assert_not_called()
    db.session.expire_all()
    assert db.session.get(Recording, rid).audio_duration_seconds == 123.4
