"""An AAC upload is converted for an ASR endpoint chosen by ASR_BASE_URL (#754).

The conversion used to depend on the deprecated USE_ASR_ENDPOINT flag, so an
instance configured with ASR_BASE_URL alone sent AAC to the service as it
arrived. It now follows the active connector.
"""
import io
import shutil
import subprocess
import uuid
from unittest.mock import patch

import pytest

from src.app import app
from src.database import db
from src.models import ProcessingJob, Recording, User
from src.services.job_queue import CONVERT_JOBS, job_queue
from src.services.storage import get_storage_service
from src.services.transcription import get_registry
from src.services.transcription.connectors import asr_endpoint as asr_endpoint_module
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
from src.services.transcription.connectors.openai_whisper import OpenAIWhisperConnector
from src.utils.audio_conversion import convert_if_needed, get_codec_info
from tests.test_upload_conversion_job import _jobs

app.config["WTF_CSRF_ENABLED"] = False

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg and ffprobe are not installed",
)


def _ffmpeg(path, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True, capture_output=True)
    return path.read_bytes()


def _aac(tmp_path):
    return _ffmpeg(tmp_path / "in.m4a", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac")


def _mp3(tmp_path):
    return _ffmpeg(tmp_path / "in.mp3", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "libmp3lame")


def _use_connector(monkeypatch, connector):
    monkeypatch.delenv("USE_ASR_ENDPOINT", raising=False)
    monkeypatch.setattr("src.api.recordings.USE_ASR_ENDPOINT", False)
    monkeypatch.setattr("src.utils.audio_conversion.AUDIO_CODEC", "mp3")
    registry = get_registry()
    monkeypatch.setattr(registry, "_active_connector", connector)
    monkeypatch.setattr(registry, "_connector_name", "test")


@pytest.fixture
def asr_endpoint(monkeypatch):
    _use_connector(monkeypatch, ASREndpointConnector({"base_url": "http://asr.test:9000"}))


@pytest.fixture
def openai_whisper(monkeypatch):
    _use_connector(monkeypatch, OpenAIWhisperConnector({"api_key": "sk-test", "model": "whisper-1"}))


@pytest.fixture
def user():
    job_queue.init_app(app)
    with app.app_context():
        for job in ProcessingJob.query.filter(ProcessingJob.status == 'queued').all():
            job.status = 'completed'
        db.session.commit()
        s = uuid.uuid4().hex[:8]
        u = User(username=f"aac_{s}", email=f"aac_{s}@local.test", password="x")
        db.session.add(u)
        db.session.commit()
        uid = u.id
    yield uid
    with app.app_context():
        storage = get_storage_service()
        for rec in Recording.query.filter_by(user_id=uid).all():
            storage.delete(rec.audio_path)
        ProcessingJob.query.filter_by(user_id=uid).delete(synchronize_session=False)
        Recording.query.filter_by(user_id=uid).delete(synchronize_session=False)
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _upload(uid, payload, filename):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    res = client.post("/upload", data={"file": (io.BytesIO(payload), filename)},
                      content_type="multipart/form-data")
    assert res.status_code in (200, 202), res.get_data(as_text=True)
    return res.get_json()["id"]


def _stored_after_convert_job(uid, payload, filename):
    with patch("src.services.recording_ingestion.CONVERT_WORKERS", 1):
        rid = _upload(uid, payload, filename)
    job = job_queue._claim_next_job(CONVERT_JOBS, 'convert')
    assert job is not None and job.recording_id == rid
    job_queue._process_job(job)
    db.session.expire_all()
    return db.session.get(Recording, rid).audio_path


def test_the_convert_job_converts_aac_for_the_asr_endpoint(asr_endpoint, user, tmp_path):
    with app.app_context():
        assert _stored_after_convert_job(user, _aac(tmp_path), "talk.m4a").endswith(".mp3")


def test_the_upload_request_converts_aac_for_the_asr_endpoint(asr_endpoint, user, tmp_path):
    with app.app_context(), patch("src.services.recording_ingestion.CONVERT_WORKERS", 0):
        rid = _upload(user, _aac(tmp_path), "talk.m4a")
        assert db.session.get(Recording, rid).audio_path.endswith(".mp3")


def _stored_bytes(locator):
    storage = get_storage_service()
    with storage.materialize(locator) as materialized:
        with open(materialized.local_path, "rb") as f:
            return f.read()


def test_an_mp3_is_left_alone_for_the_asr_endpoint(asr_endpoint, user, tmp_path):
    with app.app_context(), patch("src.services.recording_ingestion.CONVERT_WORKERS", 1):
        payload = _mp3(tmp_path)
        rid = _upload(user, payload, "talk.mp3")
        rec = db.session.get(Recording, rid)
        assert rec.audio_path.endswith(".mp3")
        assert _jobs(rid) == [("transcribe", "queued")]
        assert ProcessingJob.query.filter_by(recording_id=rid, job_type="convert").count() == 0
        assert _stored_bytes(rec.audio_path) == payload


def test_aac_is_converted_for_the_asr_endpoint_without_the_legacy_flag(tmp_path, monkeypatch):
    monkeypatch.setattr("src.utils.audio_conversion.AUDIO_CODEC", "mp3")
    _aac(tmp_path)
    path = tmp_path / "in.m4a"
    specs = ASREndpointConnector({'base_url': 'http://asr.test:9000'}).SPECIFICATIONS
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=specs,
            delete_original=False,
        )
    assert result.was_converted is True
    assert result.original_codec == 'aac'
    assert result.final_codec == 'mp3'


def test_mp3_upload_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr("src.utils.audio_conversion.AUDIO_CODEC", "mp3")
    _mp3(tmp_path)
    path = tmp_path / "in.mp3"
    specs = ASREndpointConnector({'base_url': 'http://asr.test:9000'}).SPECIFICATIONS
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=specs,
            delete_original=False,
        )
    assert result.was_converted is False


def test_aac_is_declared_unsupported_in_every_asr_endpoint_spec(monkeypatch):
    assert ASREndpointConnector.SPECIFICATIONS.unsupported_codecs == frozenset({'aac'})
    for chunking in (False, True):
        monkeypatch.setattr(asr_endpoint_module, "ASR_ENABLE_CHUNKING", chunking)
        specs = ASREndpointConnector({'base_url': 'http://asr.test:9000'}).SPECIFICATIONS
        assert specs.unsupported_codecs == frozenset({'aac'})


def test_aac_is_converted_by_the_legacy_flag_without_connector_specs(tmp_path, monkeypatch):
    monkeypatch.setattr("src.utils.audio_conversion.AUDIO_CODEC", "mp3")
    _aac(tmp_path)
    path = tmp_path / "in.m4a"
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=None,
            is_asr_endpoint=True,
            delete_original=False,
        )
    assert result.was_converted is True
    assert result.final_codec == 'mp3'


def test_aac_is_kept_for_a_connector_that_accepts_it(openai_whisper, user, tmp_path):
    with app.app_context(), patch("src.services.recording_ingestion.CONVERT_WORKERS", 1):
        payload = _aac(tmp_path)
        rid = _upload(user, payload, "talk.m4a")
        rec = db.session.get(Recording, rid)
        assert rec.audio_path.endswith(".m4a")
        assert _jobs(rid) == [("transcribe", "queued")]
        assert ProcessingJob.query.filter_by(recording_id=rid, job_type="convert").count() == 0
        assert _stored_bytes(rec.audio_path) == payload
