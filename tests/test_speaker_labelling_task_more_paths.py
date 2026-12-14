"""Two more ends of the automatic speaker labelling of a transcription
(src/tasks/processing.py, transcribe_with_connector).

A voice match whose name cannot be written into the transcript trains no
profile: the service answered with voice embeddings and a text without
speaker lines, so no line can get the matched name, no voice sample is
stored and the use of the speaker is not counted. And a contextual labelling
(a recording without voice embeddings) that raises does not end the task:
the transcript stays as the service returned it and the title step runs.

The fixture ``transcribed`` is the one of tests/test_voice_match_task_paths.py.
tests/test_auto_speaker_labelling_task_paths.py covers a contextual labelling
that returns a saved name.
"""

import json
from unittest.mock import patch

from tests.test_voice_match_task_paths import (  # noqa: F401  (fixture)
    ANA, STRANGER, _heard, _samples, _speakers, _uses, transcribed)
from tests.video_pipeline_support import needs_ffmpeg

pytestmark = needs_ffmpeg


def test_a_matched_voice_in_a_transcript_without_speaker_lines_trains_no_profile(transcribed):
    row, title, user_id = transcribed({"SPEAKER_00": _heard(ANA), "SPEAKER_01": _heard(STRANGER)}, diarized=False)

    assert row.transcription == "[SPEAKER_00]: Shall we begin?\n[SPEAKER_01]: Yes, go ahead."
    assert set(row.speaker_embeddings) == {"SPEAKER_00", "SPEAKER_01"}
    assert not row.participants
    assert _samples(user_id, row.id) == []
    assert _uses(user_id) == {"Ana": 1, "Bea": 1}
    assert title.call_count == 1


def test_a_contextual_labelling_that_raises_leaves_the_transcript_and_the_task_goes_on(transcribed):
    with patch("src.services.speaker_identification.apply_contextual_auto_labels",
               side_effect=RuntimeError("database is locked")) as labelling:
        row, title, user_id = transcribed(None)

    assert labelling.call_count == 1
    assert _speakers(row) == ["SPEAKER_00", "SPEAKER_01"]
    assert [segment["sentence"] for segment in json.loads(row.transcription)] == ["Shall we begin?", "Yes, go ahead."]
    assert not row.participants
    assert row.status != "FAILED" and row.error_message is None
    assert title.call_count == 1
