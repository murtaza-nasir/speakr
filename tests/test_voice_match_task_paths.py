"""The voice match at the end of a transcription
(src/tasks/processing.py, transcribe_with_connector).

The task runs on a real audio file with a connector that answers with two
diarized speakers and their voice embeddings, for a user who switched
automatic labelling on and has saved voice profiles. Read back from the rows:
the label whose voice matches a profile gets that person's name in the
transcript and the participants and trains the profile; a voice that matches
nobody keeps its label; a failure of the match leaves the transcription as it
is and the task goes on.

The connector, the conversion check, the chunking service and the title step
are replaced, as in tests/test_auto_speaker_labelling_task_paths.py, which
covers the choice between the voice match and the language model.
tests/test_voice_profiles.py covers the rules of the match itself.

SHARED-DB: the user, speakers, samples, recording, jobs and usage are removed
afterwards; the settings of the embedding space are put back.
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

from tests.support import make_user, needs_ffmpeg
from tests.video_pipeline_support import make_audio

pytestmark = needs_ffmpeg

RNG = np.random.default_rng(11)


def _voice():
    vector = RNG.normal(size=256).astype(np.float32)
    return vector / np.linalg.norm(vector)


ANA, BEA, STRANGER = _voice(), _voice(), _voice()


def _heard(voice):
    """The same voice in another recording: close to it, not equal."""
    vector = voice + 0.01 * RNG.normal(size=256).astype(np.float32)
    return [float(x) for x in vector / np.linalg.norm(vector)]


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


def _speakers(row):
    return [segment["speaker"] for segment in json.loads(row.transcription)]


def _samples(user_id, recording_id):
    rows = (db.session.query(Speaker.name, SpeakerVoiceSample.label, SpeakerVoiceSample.source)
            .join(SpeakerVoiceSample, SpeakerVoiceSample.speaker_id == Speaker.id)
            .filter(SpeakerVoiceSample.user_id == user_id, SpeakerVoiceSample.recording_id == recording_id))
    return sorted(rows)


def _uses(user_id):
    return {speaker.name: speaker.use_count for speaker in Speaker.query.filter_by(user_id=user_id)}


@pytest.mark.parametrize("embeddings,speakers,participants", [
    ({"SPEAKER_00": ANA, "SPEAKER_01": STRANGER}, ["Ana", "SPEAKER_01"], "Ana"),
    ({"SPEAKER_00": STRANGER, "SPEAKER_01": BEA}, ["SPEAKER_00", "Bea"], "Bea"),
    ({"SPEAKER_00": BEA, "SPEAKER_01": ANA}, ["Bea", "Ana"], "Ana, Bea"),   # the participants are sorted
])
def test_a_voice_that_matches_a_saved_profile_gets_that_name_and_no_other_voice_does(
        transcribed, embeddings, speakers, participants):
    row, title, user_id = transcribed({label: _heard(voice) for label, voice in embeddings.items()})

    assert _speakers(row) == speakers
    assert row.participants == participants
    named = [(name, label, "auto") for label, name in zip(("SPEAKER_00", "SPEAKER_01"), speakers) if name != label]
    assert _samples(user_id, row.id) == sorted(named)
    assert _uses(user_id) == {name: 2 if name in speakers else 1 for name in ("Ana", "Bea")}
    assert title.call_count == 1


def test_a_voice_match_that_fails_leaves_the_transcript_and_the_task_goes_on(transcribed):
    row, title, user_id = transcribed({"SPEAKER_00": _heard(ANA), "SPEAKER_01": _heard(BEA)},
                                      match=RuntimeError("no such table: speaker_voice_sample"))

    assert _speakers(row) == ["SPEAKER_00", "SPEAKER_01"]
    assert [segment["sentence"] for segment in json.loads(row.transcription)] == ["Shall we begin?", "Yes, go ahead."]
    assert set(row.speaker_embeddings) == {"SPEAKER_00", "SPEAKER_01"}
    assert _samples(user_id, row.id) == []
    assert title.call_count == 1
