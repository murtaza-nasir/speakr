"""Environment fixtures for the ASR runtime tests.

Moved verbatim out of tests/test_asr_runtime.py so importing tests no longer
depend on that test module. The app.config lines mirror the source module:
tests that imported the helpers from there got them set at import time.
"""
import os
import time
import uuid
from unittest.mock import MagicMock, patch

import pytest

import src.services.asr_config as ac
from src.app import app, db
from src.models import Recording, SystemSetting, User

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True
ENV_NAMES = (
    "TRANSCRIPTION_CONNECTOR", "TRANSCRIPTION_BASE_URL", "TRANSCRIPTION_API_KEY",
    "TRANSCRIPTION_MODEL", "ASR_BASE_URL", "ASR_API_KEY", "ASR_DIARIZE",
    "USE_ASR_ENDPOINT", "WHISPER_MODEL",
)


LEGACY_KEYS = ("transcription_models_visible_json", "transcription_default_model")


def _clear_settings():
    SystemSetting.query.filter(
        SystemSetting.key.in_((ac.SETTING_KEY,) + LEGACY_KEYS)).delete(
            synchronize_session=False)
    db.session.commit()


@pytest.fixture
def ctx():
    with app.app_context(), \
         patch("src.services.voice_embedding_check.check_voice_embeddings"):
        _clear_settings()
        yield
        _clear_settings()


@pytest.fixture
def clean_env(ctx, monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TRANSCRIPTION_CONNECTOR", "openai_whisper")
    monkeypatch.setenv("TRANSCRIPTION_API_KEY", "env-key")
    monkeypatch.setenv("TRANSCRIPTION_BASE_URL", "http://env.lan/v1")
    monkeypatch.setenv("TRANSCRIPTION_MODEL", "whisper-1")
    from src.services.transcription.registry import get_registry
    registry = get_registry()
    registry._active_connector = None
    registry._connector_name = ""
    yield monkeypatch
    # The connector of this environment does not stay for the next test file
    registry._active_connector = None
    registry._connector_name = ""


def _user():
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"rt_{suffix}", email=f"rt_{suffix}@local.test",
                password="x")
    db.session.add(user)
    db.session.commit()
    return user


def _recording(user):
    recording = Recording(user_id=user.id, original_filename="rt.mp3",
                          audio_path="local://rt.mp3", status="PENDING",
                          title="runtime")
    db.session.add(recording)
    db.session.commit()
    return recording


def _audio(recording):
    path = os.path.join(app.config["UPLOAD_FOLDER"], f"rt_{recording.id}.mp3")
    with open(path, "wb") as handle:
        handle.write(b"\x00" * 1024)
    return path


def _connector(text="A transcript body."):
    connector = MagicMock()
    connector.PROVIDER_NAME = "test-connector"
    connector.supports_diarization = False
    connector.default_diarize = False
    specs = MagicMock()
    specs.max_duration_seconds = 1800
    specs.handles_chunking_internally = False
    specs.recommended_chunk_seconds = 600
    specs.unsupported_codecs = []
    connector.specifications = specs
    response = MagicMock()
    response.text = text
    response.segments = None
    response.speakers = None
    response.speaker_embeddings = None
    response.has_diarization.return_value = False
    connector.transcribe.return_value = response
    return connector


def _profile(label="Runtime profile", **overrides):
    values = {
        "label": label,
        "connector": "openai_whisper",
        "config": {"api_key": "profile-key", "base_url": "http://profile.lan/v1",
                   "model": "small"},
        "visible": True,
    }
    values.update(overrides)
    return values


def _run_transcription(recording, path, **kwargs):
    from src.tasks import processing as proc

    # The admin route commits right after saving the configuration; the task
    # runs in its own app context, on its own connection.
    db.session.commit()
    conv = MagicMock()
    conv.was_converted = False
    chunker = MagicMock()
    chunker.needs_chunking.return_value = False
    chunker.get_audio_duration.return_value = 60.0
    with patch.object(proc, "is_video_file", return_value=False), \
         patch.object(proc, "convert_if_needed", return_value=conv), \
         patch.object(proc, "ENABLE_INQUIRE_MODE", False), \
         patch.object(proc, "generate_title_task"), \
         patch.object(proc, "generate_summary_only_task"), \
         patch.object(proc, "chunking_service", chunker):
        return proc.transcribe_with_connector(
            app.app_context(), recording.id, path, "rt.mp3", time.time(),
            mime_type="audio/mpeg", **kwargs)


def _broken_profile(label="Broken profile"):
    # OpenAI Whisper refuses to build without a key.
    return ac.create_profile(_profile(label=label, config={
        "api_key": "", "base_url": "http://profile.lan/v1", "model": "small"})).model
