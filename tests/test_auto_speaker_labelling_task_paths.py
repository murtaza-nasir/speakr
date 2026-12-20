"""Automatic speaker labelling at the end of a transcription
(src/tasks/processing.py, transcribe_with_connector).

The task runs on a real audio file with a connector that answers with two
diarized speakers, for a user who switched automatic labelling on and has a
saved speaker. Read back from the row: with no voice embeddings in the
answer, the language model is asked and the saved name it returns is written
into the transcript and the participants; with voice embeddings in the
answer, the language model is not asked.

The connector, the conversion check, the chunking service and the title step
are replaced, as in tests/test_transcription_task_paths.py; the language
model is replaced at the completion call.

Other files cover the prompt and the answer rules of the contextual match
(test_contextual_speaker_labelling.py) and the voice match (test_voice_profiles.py).

SHARED-DB: the user, speaker, snippets, recording, jobs and usage are removed afterwards.
"""

import json
import os
import time
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, Speaker, SpeakerSnippet, User
from src.models.transcription_usage import TranscriptionUsage
from src.services.transcription.base import ConnectorSpecifications, TranscriptionResponse, TranscriptionSegment

from tests.support import make_user, needs_ffmpeg
from tests.video_pipeline_support import make_audio

pytestmark = needs_ffmpeg


@pytest.fixture
def transcribed(tmp_path):
    """run(embeddings, model_reply): transcribe a file for a user with automatic
    labelling on and the saved speaker "Maha Raj"; returns the stored row and
    the prompts the language model received."""
    made = {}
    with app.app_context():
        def run(embeddings, model_reply, named=None, chunked=False, auto=True):
            # named: {label: name} for the voices the transcription service
            # named itself. chunked: the result arrives through the chunked call.
            user = make_user("aslp", auto_speaker_labelling=auto)
            made["user"] = user.id
            db.session.add(Speaker(user_id=user.id, name="Maha Raj"))
            recording = Recording(user_id=user.id, original_filename="talk.wav",
                                  audio_path="local://recordings/aslp-audio", status="PENDING")
            db.session.add(recording)
            db.session.commit()
            made["recording"] = recording.id

            response = TranscriptionResponse(
                text="[SPEAKER_00]: This is Maha, shall we begin?\n[SPEAKER_01]: Yes, go ahead.",
                segments=[TranscriptionSegment("This is Maha, shall we begin?", "SPEAKER_00", 0.0, 1.0),
                          TranscriptionSegment("Yes, go ahead.", "SPEAKER_01", 1.0, 2.0)],
                speakers=["SPEAKER_00", "SPEAKER_01"], speaker_embeddings=embeddings,
                provider="test-connector", model="test-model")
            for segment in response.segments:
                segment.identified_speaker = (named or {}).get(segment.speaker)
            connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                                  supports_diarization=True, default_diarize=True, SUPPORTS_TASK_RESUME=False)
            connector.specifications = ConnectorSpecifications()
            connector.transcribe.return_value = response
            chunking = MagicMock()
            chunking.needs_chunking.return_value = chunked
            chunking.get_audio_duration.return_value = 2.0
            asked = []

            def completion(messages, **options):
                asked.append(messages[-1]["content"])
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content=json.dumps(model_reply), reasoning=None))])

            path = make_audio(tmp_path / "talk.wav")
            with ExitStack() as patches:
                for target, kwargs in (
                    ("src.services.transcription.get_connector", dict(return_value=connector)),
                    ("src.services.asr_config.default_profile_id", dict(return_value=None)),
                    ("src.tasks.processing.convert_if_needed", dict(return_value=MagicMock(was_converted=False))),
                    ("src.tasks.processing.chunking_service", dict(new=chunking)),
                    ("src.tasks.processing.llm_config.is_configured", dict(return_value=False)),
                    ("src.tasks.processing.ENABLE_INQUIRE_MODE", dict(new=False)),
                    ("src.tasks.processing.generate_title_task", {}),
                    ("src.tasks.processing.generate_summary_only_task", {}),
                    ("src.services.llm.call_llm_completion", dict(side_effect=completion)),
                    ("src.tasks.processing.transcribe_chunks_with_connector", dict(return_value=response)),
                ):
                    patches.enter_context(patch(target, **kwargs))
                proc.transcribe_with_connector(app.app_context(), recording.id, str(path), "talk.wav", time.time())
            db.session.rollback()
            db.session.expire_all()
            return db.session.get(Recording, made["recording"]), asked

        yield run

        db.session.rollback()
        if made:
            speakers = [s.id for s in Speaker.query.filter_by(user_id=made["user"])]
            SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speakers)).delete(synchronize_session=False)
            Speaker.query.filter_by(user_id=made["user"]).delete()
            ProcessingJob.query.filter_by(recording_id=made["recording"]).delete()
            Recording.query.filter_by(id=made["recording"]).delete()
            TranscriptionUsage.query.filter_by(user_id=made["user"]).delete()
            User.query.filter_by(id=made["user"]).delete()
            db.session.commit()


def _speakers(row):
    return [segment["speaker"] for segment in json.loads(row.transcription)]


def test_without_voice_embeddings_the_saved_name_the_model_returns_is_written_into_the_transcript(transcribed):
    row, asked = transcribed(None, {"SPEAKER_00": "Maha Raj", "SPEAKER_01": "Somebody Else"})

    assert len(asked) == 1 and "Maha Raj" in asked[0] and "This is Maha, shall we begin?" in asked[0]
    assert _speakers(row) == ["Maha Raj", "SPEAKER_01"]
    assert row.participants == "Maha Raj"
    assert row.speaker_embeddings is None


def test_with_voice_embeddings_the_language_model_is_not_asked_for_names(transcribed):
    row, asked = transcribed({"SPEAKER_00": [0.1] * 256, "SPEAKER_01": [0.2] * 256},
                             {"SPEAKER_00": "Maha Raj", "SPEAKER_01": ""})

    assert asked == []
    assert _speakers(row) == ["SPEAKER_00", "SPEAKER_01"]
    assert set(row.speaker_embeddings) == {"SPEAKER_00", "SPEAKER_01"}


# --------------------------------------------------------------------------- #
# Names the transcription service gave (#822)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("chunked", [False, True])
def test_a_voice_the_service_named_keeps_that_name_and_the_model_names_only_the_other_voice(transcribed, chunked):
    """The name of the service reaches the contextual labelling from the single
    call and from the chunked call: an answer of the model for that voice is
    not applied."""
    row, asked = transcribed(None, {"SPEAKER_00": "Maha Raj", "SPEAKER_01": "Maha Raj"},
                             named={"SPEAKER_00": "Dana Lee"}, chunked=chunked)

    assert len(asked) == 1
    assert _speakers(row) == ["Dana Lee", "Maha Raj"]
    assert row.participants == "Dana Lee, Maha Raj"


@pytest.mark.parametrize("chunked", [False, True])
def test_no_model_is_asked_when_the_service_named_every_voice_and_the_names_are_participants(transcribed, chunked):
    row, asked = transcribed(None, {"SPEAKER_00": "Maha Raj", "SPEAKER_01": "Maha Raj"},
                             named={"SPEAKER_00": "Dana Lee", "SPEAKER_01": "Ravi Iyer"}, chunked=chunked)

    assert asked == []
    assert _speakers(row) == ["Dana Lee", "Ravi Iyer"]
    assert row.participants == "Dana Lee, Ravi Iyer"


def test_the_saved_name_of_a_voice_the_service_named_is_not_given_to_the_other_voice(transcribed):
    """The only saved speaker is "Maha Raj" and the service named a voice
    "Maha Raj": no candidate is left, so no model is asked."""
    row, asked = transcribed(None, {"SPEAKER_00": "Maha Raj", "SPEAKER_01": "Maha Raj"},
                             named={"SPEAKER_00": "Maha Raj"})

    assert asked == []
    assert _speakers(row) == ["Maha Raj", "SPEAKER_01"]
    assert row.participants == "Maha Raj"


def test_names_of_the_service_are_participants_without_automatic_labelling(transcribed):
    row, asked = transcribed(None, {}, named={"SPEAKER_01": "Dana Lee"}, auto=False)

    assert asked == []
    assert _speakers(row) == ["SPEAKER_00", "Dana Lee"]
    assert row.participants == "Dana Lee"


def test_a_transcript_without_a_name_of_the_service_has_no_participants(transcribed):
    row, _ = transcribed(None, {"SPEAKER_00": "", "SPEAKER_01": ""})

    assert _speakers(row) == ["SPEAKER_00", "SPEAKER_01"]
    assert not row.participants
