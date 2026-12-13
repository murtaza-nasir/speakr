"""Outcomes of the transcription task that a user sees (src/tasks/processing.py).

Covered here, with the task run on a real audio file and a connector that
answers as told:
the second attempt with an MP3 copy after the service refuses the format of
the file (what the service receives, the stored transcript, no copy left
behind), no second attempt for another error and for a connector that wants
the original audio, the translation job
queued after a transcription when the administrator allows it and the user
asked for it (with the target language), a recording being marked
completed when the steps after a stored transcript fail twice, and the merge
of diarized chunks (new speaker labels for later chunks, times moved by the
chunk offset, chunk order, empty segments, segments given as dictionaries).

The connector, the conversion check, the chunking service and the title step
are replaced, as in tests/video_pipeline_support.py. FFmpeg makes the files
and the MP3 copy.

SHARED-DB: the user, the recording, its jobs, the usage the transcription
recorded and the translation setting are removed or restored afterwards.
"""

import json
import os
import time
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, SystemSetting, User
from src.models.transcription_usage import TranscriptionUsage
from src.services.transcription.base import ConnectorSpecifications, TranscriptionResponse, TranscriptionSegment
from src.utils.ffprobe import get_codec_info

from tests.support import make_user
from tests.video_pipeline_support import make_audio, needs_ffmpeg

pytestmark = needs_ffmpeg

TRANSLATION_SETTING = "disable_auto_translation"


@pytest.fixture
def task(tmp_path):
    """run(path, answers, ...): transcribe the file as a new recording of a new user.

    ``answers`` are the connector's answers in order: a text, or an exception
    to raise. The result holds what the connector received, the stored row,
    the queued jobs, the files left in the directory and the error the task
    raised, if any.
    """
    made = {"users": [], "recordings": []}

    with app.app_context():
        row = SystemSetting.query.filter_by(key=TRANSLATION_SETTING).first()
        saved = (row.value, row.setting_type) if row else None

        def run(path, answers, *, user_fields=None, specs=None):
            answers = list(answers)
            received = []

            def transcribe(request):
                received.append((request.filename, request.mime_type, get_codec_info(request.audio_file.name)["audio_codec"]))
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return TranscriptionResponse(text=answer, provider="test-connector", model="test-model")

            connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                                  supports_diarization=False, default_diarize=False, SUPPORTS_TASK_RESUME=False)
            connector.specifications = specs or ConnectorSpecifications()
            connector.transcribe.side_effect = transcribe
            chunking = MagicMock()
            chunking.needs_chunking.return_value = False
            chunking.get_audio_duration.return_value = 2.0

            user = make_user("ttp", **(user_fields or {}))
            made["users"].append(user.id)
            recording = Recording(user_id=user.id, original_filename=os.path.basename(path),
                                  audio_path="local://recordings/ttp-audio", status="PENDING")
            db.session.add(recording)
            db.session.commit()
            recording_id = recording.id
            made["recordings"].append(recording_id)

            raised = None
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
                ):
                    patches.enter_context(patch(target, **kwargs))
                try:
                    proc.transcribe_with_connector(app.app_context(), recording_id, str(path),
                                                   os.path.basename(path), time.time())
                except Exception as error:  # the job queue receives it
                    raised = error
            db.session.rollback()
            db.session.expire_all()
            row = db.session.get(Recording, recording_id)
            jobs = [(j.job_type, json.loads(j.params) if j.params else None)
                    for j in ProcessingJob.query.filter_by(recording_id=recording_id).order_by(ProcessingJob.id)]
            return dict(received=received, transcription=row.transcription, raised=raised, jobs=jobs,
                        files=sorted(os.listdir(os.path.dirname(str(path)))), recording_id=recording_id)

        yield run

        db.session.rollback()
        if made["recordings"]:
            ProcessingJob.query.filter(ProcessingJob.recording_id.in_(made["recordings"])).delete(
                synchronize_session=False)
            Recording.query.filter(Recording.id.in_(made["recordings"])).delete(synchronize_session=False)
        if made["users"]:
            TranscriptionUsage.query.filter(TranscriptionUsage.user_id.in_(made["users"])).delete(
                synchronize_session=False)
            User.query.filter(User.id.in_(made["users"])).delete(synchronize_session=False)
        db.session.commit()
        if saved is None:
            SystemSetting.query.filter_by(key=TRANSLATION_SETTING).delete()
            db.session.commit()
        else:
            SystemSetting.set_setting(TRANSLATION_SETTING, saved[0], setting_type=saved[1])


def _wav(tmp_path):
    return make_audio(tmp_path / "talk.wav")


# --------------------------------------------------------------------------- #
# A second attempt with an MP3 copy
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("refusal", [
    "Unsupported audio format: wav",
    "400 Invalid file format. Supported formats: mp3, m4a",
    "The file could not be read: failed to decode audio",
])
def test_a_file_the_service_refuses_for_its_format_is_sent_again_as_mp3(task, tmp_path, refusal):
    result = task(_wav(tmp_path), [RuntimeError(refusal), "The second attempt was heard."])

    assert result["raised"] is None
    assert result["received"] == [("talk.wav", "audio/x-wav", "pcm_s16le"), ("talk.mp3", "audio/mpeg", "mp3")]
    assert result["transcription"] == "The second attempt was heard."
    assert result["files"] == ["talk.wav"]


def test_an_error_that_is_not_about_the_format_is_not_tried_again_as_mp3(task, tmp_path):
    result = task(_wav(tmp_path), [RuntimeError("429 rate limit exceeded"), "never asked for"])

    assert str(result["raised"]) == "429 rate limit exceeded"
    assert [name for name, _, _ in result["received"]] == ["talk.wav"]
    assert result["transcription"] is None
    assert result["files"] == ["talk.wav"]


def test_a_refused_mp3_copy_ends_the_task_with_the_error_and_leaves_no_copy(task, tmp_path):
    result = task(_wav(tmp_path), [RuntimeError("unsupported audio"), RuntimeError("unsupported audio, again")])

    assert str(result["raised"]) == "unsupported audio, again"
    assert [name for name, _, _ in result["received"]] == ["talk.wav", "talk.mp3"]
    assert result["transcription"] is None
    assert result["files"] == ["talk.wav"]



def test_a_connector_that_wants_the_original_audio_gets_no_mp3_copy(task, tmp_path):
    result = task(_wav(tmp_path), [RuntimeError("unsupported audio format"), "never asked for"],
                  specs=ConnectorSpecifications(preserve_original_audio=True))

    assert str(result["raised"]) == "unsupported audio format"
    assert [name for name, _, _ in result["received"]] == ["talk.wav"]
    assert result["files"] == ["talk.wav"]


# --------------------------------------------------------------------------- #
# Translation after a transcription
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("admin,user_fields,expected", [
    # the administrator allows it and the user asked for it
    ("false", dict(auto_translation=True, output_language="German"), "German"),
    ("false", dict(auto_translation=True, output_language="de"), "German"),
    ("false", dict(auto_translation=True, output_language="Klingon"), "Klingon"),
    ("false", dict(auto_translation=True, output_language=None, ui_language="fr"), "French"),
    ("false", dict(auto_translation=True, output_language=None, ui_language="xx"), None),
])
def test_a_translation_is_queued_after_the_transcription_in_the_users_language(task, tmp_path, admin, user_fields,
                                                                              expected):
    SystemSetting.set_setting(TRANSLATION_SETTING, admin, setting_type="boolean")

    result = task(_wav(tmp_path), ["A transcript."], user_fields=user_fields)

    assert result["raised"] is None and result["transcription"] == "A transcript."
    queued = [params for job_type, params in result["jobs"] if job_type == "translate_transcription"]
    assert len(queued) == 1
    assert queued[0]["target_language"] == expected
    user_id = db.session.get(Recording, result["recording_id"]).user_id
    assert queued[0]["user_id"] == user_id


@pytest.mark.parametrize("admin,user_fields", [
    ("true", dict(auto_translation=True, output_language="German")),   # the administrator's switch prevails
    (None, dict(auto_translation=True, output_language="German")),     # never set: off
    ("false", dict(auto_translation=False, output_language="German")),  # the user did not ask for it
])
def test_no_translation_is_queued_unless_the_administrator_allows_it_and_the_user_asked(task, tmp_path, admin,
                                                                                       user_fields):
    if admin is None:
        SystemSetting.query.filter_by(key=TRANSLATION_SETTING).delete()
        db.session.commit()
    else:
        SystemSetting.set_setting(TRANSLATION_SETTING, admin, setting_type="boolean")

    result = task(_wav(tmp_path), ["A transcript."], user_fields=user_fields)

    assert result["transcription"] == "A transcript."
    assert [job_type for job_type, _ in result["jobs"] if job_type == "translate_transcription"] == []


# --------------------------------------------------------------------------- #
# A failure after the transcript is stored
# --------------------------------------------------------------------------- #

@pytest.fixture
def stored_transcript():
    with app.app_context():
        user = make_user("ttp")
        recording = Recording(user_id=user.id, original_filename="talk.wav", status="PROCESSING",
                              transcription="A stored transcript.", error_message="an earlier failure")
        db.session.add(recording)
        db.session.commit()
        ids = (recording.id, user.id)
        yield recording.id
        db.session.rollback()
        ProcessingJob.query.filter_by(recording_id=ids[0]).delete()
        Recording.query.filter_by(id=ids[0]).delete()
        User.query.filter_by(id=ids[1]).delete()
        db.session.commit()


def test_a_recording_whose_finishing_steps_fail_is_still_marked_completed_with_its_transcript(stored_transcript):
    with patch.object(proc, "finish_processing", side_effect=RuntimeError("database is locked")):
        outcome = proc._finish_after_post_transcript_failure(stored_transcript, False, None)

    assert outcome is None
    db.session.expire_all()
    row = db.session.get(Recording, stored_transcript)
    assert (row.status, row.transcription, row.error_message) == ("COMPLETED", "A stored transcript.", None)
    assert row.completed_at is not None


def test_a_summary_that_is_queued_already_is_returned_and_the_recording_left_as_it_is(stored_transcript):
    queued = object()
    with patch.object(proc, "finish_processing", side_effect=AssertionError("must not run")):
        assert proc._finish_after_post_transcript_failure(stored_transcript, True, queued) is queued
    db.session.expire_all()
    assert db.session.get(Recording, stored_transcript).status == "PROCESSING"


# --------------------------------------------------------------------------- #
# Merge of diarized chunks
# --------------------------------------------------------------------------- #

def _seg(speaker, text, start, end):
    return TranscriptionSegment(text=text, speaker=speaker, start_time=start, end_time=end)


def _rows(segments):
    return [(s.speaker, s.text, s.start_time, s.end_time) for s in segments]


def test_the_speakers_of_a_later_chunk_get_new_labels_and_its_times_the_chunk_offset():
    later = {"start_time": 600, "transcription": "[SPEAKER_00]: Third.\nSPEAKER_01: Fourth.\n",
             "segments": [_seg("SPEAKER_00", "Third.", 0.0, 2.0), _seg("SPEAKER_01", "Fourth.", 2.0, 5.5),
                          _seg("SPEAKER_01", "   ", 5.5, 6.0), _seg("SPEAKER_00", "", 6.0, 7.0)]}
    first = {"start_time": 0, "transcription": "[SPEAKER_00]: First.\n[SPEAKER_01]: Second.",
             "segments": [_seg("SPEAKER_00", "First.", 0.0, 1.0), _seg("SPEAKER_01", "Second.", 1.0, 3.0)]}

    text, segments, speakers = proc.merge_diarized_chunks([later, first])  # given out of order

    assert text == "[SPEAKER_00]: First.\n[SPEAKER_01]: Second.\n[SPEAKER_02]: Third.\nSPEAKER_03: Fourth."
    assert _rows(segments) == [
        ("SPEAKER_00", "First.", 0.0, 1.0), ("SPEAKER_01", "Second.", 1.0, 3.0),
        ("SPEAKER_02", "Third.", 600.0, 602.0), ("SPEAKER_03", "Fourth.", 602.0, 605.5),
    ]
    assert speakers == ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02", "SPEAKER_03"]


def test_new_labels_start_after_the_highest_label_the_first_chunk_reports():
    """The first chunk names a speaker in its speaker list that no segment has, and its segments are dictionaries."""
    first = {"start_time": 0, "transcription": "[SPEAKER_01]: First.", "speakers": ["SPEAKER_01", "SPEAKER_05"],
             "segments": [{"speaker": "SPEAKER_01", "text": "First.", "start": 1.0, "end": 2.5}]}
    second = {"start_time": 300, "transcription": "[SPEAKER_00]: Second.",
              "segments": [{"speaker": "SPEAKER_00", "text": "Second.", "start_time": 0.5, "end_time": 4.0},
                           {"speaker": "SPEAKER_00", "text": " ", "start_time": 4.0, "end_time": 5.0}]}
    third = {"start_time": 600, "transcription": "[SPEAKER_00]: Third.",
             "segments": [{"speaker": "SPEAKER_00", "text": "Third.", "start_time": 0.0, "end_time": 1.0}]}

    text, segments, speakers = proc.merge_diarized_chunks([first, second, third])

    assert text == "[SPEAKER_01]: First.\n[SPEAKER_06]: Second.\n[SPEAKER_07]: Third."
    assert _rows(segments) == [("SPEAKER_01", "First.", 1.0, 2.5), ("SPEAKER_06", "Second.", 300.5, 304.0),
                               ("SPEAKER_07", "Third.", 600.0, 601.0)]
    assert speakers == ["SPEAKER_01", "SPEAKER_06", "SPEAKER_07"]


def test_a_later_chunk_with_more_speakers_than_the_chunks_before_keeps_them_apart_in_the_segments():
    first = {"start_time": 0, "transcription": "x",
             "segments": [_seg("SPEAKER_00", "a", 0, 1), _seg("SPEAKER_01", "b", 1, 2)]}
    second = {"start_time": 100, "transcription": "y",
              "segments": [_seg("SPEAKER_00", "c", 0, 1), _seg("SPEAKER_01", "d", 1, 2), _seg("SPEAKER_02", "e", 2, 3)]}

    _, segments, speakers = proc.merge_diarized_chunks([first, second])

    assert [(s.speaker, s.text) for s in segments] == [
        ("SPEAKER_00", "a"), ("SPEAKER_01", "b"), ("SPEAKER_02", "c"), ("SPEAKER_03", "d"), ("SPEAKER_04", "e")]
    assert speakers == ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02", "SPEAKER_03", "SPEAKER_04"]


def test_a_chunk_without_text_or_segments_adds_nothing_and_no_chunks_merge_to_nothing():
    assert proc.merge_diarized_chunks([]) == ("", [], [])
    first = {"start_time": 0, "transcription": "[SPEAKER_00]: Only.", "segments": [_seg("SPEAKER_00", "Only.", 0, 1)]}
    silent = {"start_time": 300, "transcription": "  ", "segments": None}

    text, segments, speakers = proc.merge_diarized_chunks([first, silent])

    assert text == "[SPEAKER_00]: Only."
    assert _rows(segments) == [("SPEAKER_00", "Only.", 0, 1)]
    assert speakers == ["SPEAKER_00"]


def test_the_text_of_a_later_chunk_with_more_speakers_has_the_labels_of_its_segments():
    first = {"start_time": 0, "transcription": "[SPEAKER_00]: a\n[SPEAKER_01]: b",
             "segments": [_seg("SPEAKER_00", "a", 0, 1), _seg("SPEAKER_01", "b", 1, 2)]}
    second = {"start_time": 100, "transcription": "[SPEAKER_00]: c\n[SPEAKER_01]: d\n[SPEAKER_02]: e\n(SPEAKER_00) f",
              "segments": [_seg("SPEAKER_00", "c", 0, 1), _seg("SPEAKER_01", "d", 1, 2), _seg("SPEAKER_02", "e", 2, 3)]}

    text, segments, _ = proc.merge_diarized_chunks([first, second])

    assert text == ("[SPEAKER_00]: a\n[SPEAKER_01]: b\n"
                    "[SPEAKER_02]: c\n[SPEAKER_03]: d\n[SPEAKER_04]: e\n(SPEAKER_02) f")
    assert [s.speaker for s in segments[2:]] == ["SPEAKER_02", "SPEAKER_03", "SPEAKER_04"]


def test_a_letter_label_is_replaced_as_a_label_and_left_alone_in_the_spoken_text():
    first = {"start_time": 0, "transcription": "[A]: Hello.", "segments": [_seg("A", "Hello.", 0, 1)]}
    second = {"start_time": 100, "transcription": "[A]: A good day, Anna.\nB: Bye, A.",
              "segments": [_seg("A", "A good day, Anna.", 0, 1), _seg("B", "Bye, A.", 1, 2)]}

    text, segments, speakers = proc.merge_diarized_chunks([first, second])

    assert text == "[A]: Hello.\n[SPEAKER_00]: A good day, Anna.\nSPEAKER_01: Bye, A."
    assert [(s.speaker, s.text) for s in segments] == [
        ("A", "Hello."), ("SPEAKER_00", "A good day, Anna."), ("SPEAKER_01", "Bye, A.")]
    assert speakers == ["A", "SPEAKER_00", "SPEAKER_01"]


def test_a_segment_without_a_speaker_is_merged_beside_labelled_ones():
    first = {"start_time": 0, "transcription": "x", "speakers": ["SPEAKER_00", None],
             "segments": [_seg(None, "Noise.", 0, 1), _seg("SPEAKER_00", "Hello.", 1, 2)]}

    _, segments, speakers = proc.merge_diarized_chunks([first])

    assert [(s.speaker, s.text) for s in segments] == [(None, "Noise."), ("SPEAKER_00", "Hello.")]
    assert speakers == ["SPEAKER_00"]
