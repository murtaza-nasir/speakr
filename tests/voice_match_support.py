"""Voice-matching fixtures and helpers for the speaker tests.

Moved verbatim out of tests/test_voice_match_task_paths.py so importing
tests no longer depend on that test module. The module owns the single
seeded RNG: ``_voice()`` draws from it at import time and ``_heard()``
advances it per call, so the origin and importers must share this object.
"""
import json
import time
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, Speaker, SpeakerVoiceSample, SystemSetting, User
from src.models.transcription_usage import TranscriptionUsage
from src.services import voice_profiles as vp
from src.services.transcription.base import ConnectorSpecifications, TranscriptionResponse, TranscriptionSegment

from tests.support import make_user
from tests.video_pipeline_support import make_audio
RNG = np.random.default_rng(11)


def _voice():
    vector = RNG.normal(size=256).astype(np.float32)
    return vector / np.linalg.norm(vector)


ANA = _voice()


BEA = _voice()


STRANGER = _voice()


def _heard(voice):
    """The same voice in another recording: close to it, not equal."""
    vector = voice + 0.01 * RNG.normal(size=256).astype(np.float32)
    return [float(x) for x in vector / np.linalg.norm(vector)]


def _speakers(row):
    return [segment["speaker"] for segment in json.loads(row.transcription)]


def _samples(user_id, recording_id):
    rows = (db.session.query(Speaker.name, SpeakerVoiceSample.label, SpeakerVoiceSample.source)
            .join(SpeakerVoiceSample, SpeakerVoiceSample.speaker_id == Speaker.id)
            .filter(SpeakerVoiceSample.user_id == user_id, SpeakerVoiceSample.recording_id == recording_id))
    return sorted(rows)


def _uses(user_id):
    return {speaker.name: speaker.use_count for speaker in Speaker.query.filter_by(user_id=user_id)}


@pytest.fixture
def transcribed(tmp_path):
    """run(embeddings): transcribe a file whose two speakers have these voice
    embeddings, for a user with automatic labelling on and the voice profiles
    "Ana" and "Bea". Without ``diarized`` the answer has the text and the
    embeddings and no segments. Returns the stored row, the title step and
    the user id."""
    made = {}
    with app.app_context():
        saved = {key: SystemSetting.get_setting(key, None)
                 for key in (vp.SETTING_CURRENT_SPACE, vp.SETTING_LEGACY_SPACE)}
        for key in saved:
            SystemSetting.set_setting(key, '', setting_type='string')
        vp._calibration_cache.clear()

        def run(embeddings, match=None, diarized=True):
            user = make_user("vmtp", auto_speaker_labelling=True)
            made["user"] = user.id
            for name, voice in (("Ana", ANA), ("Bea", BEA)):
                db.session.add(Speaker(user_id=user.id, name=name, use_count=1,
                                       average_embedding=vp.to_bytes(voice), embedding_count=4))
            recording = Recording(user_id=user.id, original_filename="talk.wav",
                                  audio_path="local://recordings/vmtp-audio", status="PENDING")
            db.session.add(recording)
            db.session.commit()
            made["recording"] = recording.id

            response = TranscriptionResponse(
                text="[SPEAKER_00]: Shall we begin?\n[SPEAKER_01]: Yes, go ahead.",
                segments=[TranscriptionSegment("Shall we begin?", "SPEAKER_00", 0.0, 40.0),
                          TranscriptionSegment("Yes, go ahead.", "SPEAKER_01", 40.0, 80.0)],
                speakers=["SPEAKER_00", "SPEAKER_01"], speaker_embeddings=embeddings,
                provider="test-connector", model="test-model")
            if not diarized:
                response.segments = response.speakers = None
            connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                                  supports_diarization=True, default_diarize=True, SUPPORTS_TASK_RESUME=False)
            connector.specifications = ConnectorSpecifications()
            connector.transcribe.return_value = response
            chunking = MagicMock()
            chunking.needs_chunking.return_value = False
            chunking.get_audio_duration.return_value = 80.0

            path = make_audio(tmp_path / "talk.wav")
            with ExitStack() as patches:
                for target, kwargs in (
                    ("src.services.transcription.get_connector", dict(return_value=connector)),
                    ("src.services.asr_config.default_profile_id", dict(return_value=None)),
                    ("src.tasks.processing.convert_if_needed", dict(return_value=MagicMock(was_converted=False))),
                    ("src.tasks.processing.chunking_service", dict(new=chunking)),
                    ("src.tasks.processing.llm_config.is_configured", dict(return_value=False)),
                    ("src.tasks.processing.ENABLE_INQUIRE_MODE", dict(new=False)),
                    ("src.tasks.processing.generate_summary_only_task", {}),
                    ("src.services.llm.call_llm_completion", dict(side_effect=AssertionError("model asked"))),
                ):
                    patches.enter_context(patch(target, **kwargs))
                title = patches.enter_context(patch("src.tasks.processing.generate_title_task"))
                if match is not None:
                    patches.enter_context(patch("src.services.voice_profiles.auto_label_map", side_effect=match))
                proc.transcribe_with_connector(app.app_context(), recording.id, str(path), "talk.wav", time.time())
            db.session.rollback()
            db.session.expire_all()
            return db.session.get(Recording, made["recording"]), title, user.id

        yield run

        db.session.rollback()
        if made:
            SpeakerVoiceSample.query.filter_by(user_id=made["user"]).delete()
            Speaker.query.filter_by(user_id=made["user"]).delete()
            ProcessingJob.query.filter_by(recording_id=made["recording"]).delete()
            Recording.query.filter_by(id=made["recording"]).delete()
            TranscriptionUsage.query.filter_by(user_id=made["user"]).delete()
            User.query.filter_by(id=made["user"]).delete()
            db.session.commit()
        for key, value in saved.items():
            SystemSetting.set_setting(key, value or '', setting_type='string')
        vp._calibration_cache.clear()
