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

import pytest


from tests.support import needs_ffmpeg

pytestmark = needs_ffmpeg

from tests.voice_match_support import _voice, ANA, BEA, STRANGER, _heard, _speakers, _samples, _uses, transcribed  # noqa: F401  (fixture)
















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
