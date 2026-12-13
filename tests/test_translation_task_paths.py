"""The user and the target language the translation job uses
(src/tasks/processing.py, translate_transcription_task).

The job is run on a recording whose transcript was requested in the expected
target language, so the text is copied and no language model is asked. Read
back from the row: the language the translation was stored under, taken from
the argument, the job parameters in their three spellings, the user's output
language, the user's interface language, and English when nothing names one.

Other files cover the translation itself (test_translation_service.py) and a
recording deleted meanwhile (test_transcription_deleted_recording.py).

SHARED-DB: users and recordings made here are removed afterwards.
"""

from unittest.mock import patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import Recording, User

from tests.support import make_user

GONE = 2_000_000_000
TEXT = "Guten Morgen zusammen."


@pytest.fixture
def made():
    users, recordings = [], []
    with app.app_context():
        def user(**fields):
            u = make_user("trp", **fields)
            users.append(u.id)
            return u

        def recording(owner, requested_language):
            rec = Recording(user_id=owner.id, title="Sync", status="COMPLETED", original_filename="s.wav",
                            transcription=TEXT, transcription_requested_language=requested_language)
            db.session.add(rec)
            db.session.commit()
            recordings.append(rec.id)
            return rec.id

        yield user, recording

        db.session.rollback()
        Recording.query.filter(Recording.id.in_(recordings)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def run(recording_id, **arguments):
    """Run the job; a call to the language model fails the test."""
    with patch("src.services.transcription_translation._call_llm",
               side_effect=AssertionError("the text went to the language model")):
        returned = proc.translate_transcription_task(app.app_context(), recording_id, **arguments)
    db.session.rollback()
    db.session.expire_all()
    row = db.session.get(Recording, recording_id)
    assert returned == recording_id
    return row.transcription_translation_language, row.transcription_translation, row.translation_duration_seconds


@pytest.mark.parametrize("arguments,requested,stored", [
    (dict(target_language="French", params={"target_language": "German"}), "fr", "French"),
    (dict(params={"target_language": "German"}), "de", "German"),
    (dict(params={"targetLanguage": "Spanish"}), "es", "Spanish"),
    (dict(params={"language": "Italian"}), "it", "Italian"),
    (dict(params={"target_language": "German", "targetLanguage": "Spanish", "language": "Italian"}), "de", "German"),
])
def test_the_target_language_is_the_argument_then_the_job_parameter(made, arguments, requested, stored):
    user, recording = made
    rec_id = recording(user(output_language="Portuguese"), requested)
    assert run(rec_id, **arguments) == (stored, TEXT, None)


@pytest.mark.parametrize("user_fields,requested,stored", [
    (dict(output_language="Portuguese", ui_language="de"), "pt", "Portuguese"),
    (dict(output_language=None, ui_language="de"), "de", "German"),
])
def test_without_a_language_in_the_job_the_owners_language_is_used(made, user_fields, requested, stored):
    user, recording = made
    rec_id = recording(user(**user_fields), requested)
    assert run(rec_id) == (stored, TEXT, None)


@pytest.mark.parametrize("spelling", ["user_id", "userId"])
def test_the_user_named_in_the_job_parameters_decides_the_language(made, spelling):
    user, recording = made
    owner, requester = user(output_language="Portuguese"), user(output_language="Dutch")
    rec_id = recording(owner, "nl")
    assert run(rec_id, params={spelling: requester.id}) == ("Dutch", TEXT, None)
    rec_id = recording(owner, "pt")
    assert run(rec_id, user_id=owner.id, params={spelling: requester.id}) == ("Portuguese", TEXT, None)


def test_english_is_the_language_when_nothing_names_one(made):
    user, recording = made
    rec_id = recording(user(), "en")
    assert run(rec_id, user_id=GONE) == ("English", TEXT, None)


def test_a_recording_that_is_gone_fails_the_job_with_its_id(made):
    with pytest.raises(ValueError, match=f"Recording {GONE} not found"):
        proc.translate_transcription_task(app.app_context(), GONE, target_language="German")
