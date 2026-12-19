"""Saved speakers are found by name in any case of the letters, letters
outside ASCII included, on SQLite as on PostgreSQL (#837).

SQLite lower() folds A-Z only, so func.lower(Speaker.name) left "Иван" as it
was while the name it was compared with was lowered in Python: a saved
speaker with a capital outside ASCII was never found, not even by its own
spelling. Each save then created another profile and attached no voice sample.

SHARED-DB: every assertion is scoped to the user and recording the test made,
and the rows of each test are removed after it.
"""

import json
import os
import sys
import uuid
from functools import partial
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import User, Recording, Speaker

from tests.support import login_client

app.config["WTF_CSRF_ENABLED"] = False

EMB = [0.1] * 256

SEGMENTS = [
    {"speaker": "SPEAKER_00", "sentence": "Good morning everyone, let us begin.", "start_time": 0.0, "end_time": 3.0},
    {"speaker": "SPEAKER_01", "sentence": "Thanks, I have the quarterly numbers ready.", "start_time": 3.0, "end_time": 6.0},
]

_client = partial(login_client, app)


_made = []


def _user():
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"uni_{suffix}", email=f"uni_{suffix}@local.test", password="x", name="Owner Person")
    db.session.add(user)
    db.session.commit()
    _made.append(user.id)
    return user


@pytest.fixture(autouse=True)
def _remove_rows():
    """Other modules list every account: no user of this module is left behind."""
    yield
    from src.models import LoginFailure, RecordingTag, SpeakerSnippet, SpeakerVoiceSample, Tag, TranscriptChunk
    users, _made[:] = list(_made), []
    if not users:
        return
    with app.app_context():
        db.session.rollback()
        recordings = [rid for (rid,) in db.session.query(Recording.id).filter(Recording.user_id.in_(users))]
        speakers = [sid for (sid,) in db.session.query(Speaker.id).filter(Speaker.user_id.in_(users))]
        if speakers:
            SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speakers)).delete(synchronize_session=False)
        for model in (SpeakerVoiceSample, TranscriptChunk, LoginFailure):
            model.query.filter(model.user_id.in_(users)).delete(synchronize_session=False)
        if recordings:
            RecordingTag.query.filter(RecordingTag.recording_id.in_(recordings)).delete(synchronize_session=False)
        for model in (Tag, Speaker, Recording):
            model.query.filter(model.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _recording(user, embeddings=None):
    rec = Recording(user_id=user.id, title="r", status="COMPLETED",
                    audio_path="local://recordings/x.mp3", original_filename="x.mp3",
                    transcription=json.dumps(SEGMENTS), speaker_embeddings=embeddings)
    db.session.add(rec)
    db.session.commit()
    return rec


# saved spelling, spellings that must find it
NAMES = [
    ("Иван", ["Иван", "иван", "ИВАН", "  иван "]),
    ("Ωμέγα Δέλτα", ["Ωμέγα Δέλτα", "ωμέγα δέλτα"]),
    ("Östen Åberg", ["Östen Åberg", "östen åberg", "ÖSTEN ÅBERG"]),
    ("Élodie", ["Élodie", "élodie", "ÉLODIE"]),
    ("John Smith", ["John Smith", "john smith", "JOHN SMITH"]),
    ("王伟", ["王伟"]),
]


@pytest.mark.parametrize("saved,typed", NAMES)
def test_a_saved_speaker_is_found_in_any_case_of_its_letters(ctx, saved, typed):
    from src.services.speaker import find_user_speaker
    user = _user()
    speaker = Speaker(name=saved, user_id=user.id, use_count=1)
    db.session.add(speaker)
    db.session.commit()
    for spelling in typed:
        found = find_user_speaker(user.id, spelling)
        assert found is not None and found.id == speaker.id, spelling


def test_a_different_name_and_another_users_speaker_are_not_found(ctx):
    from src.services.speaker import find_user_speaker
    user, other = _user(), _user()
    db.session.add_all([Speaker(name="Иван", user_id=user.id), Speaker(name="Пётр", user_id=other.id)])
    db.session.commit()
    assert find_user_speaker(user.id, "Ивана") is None
    assert find_user_speaker(user.id, "Пётр") is None
    assert find_user_speaker(user.id, "ива%") is None
    assert find_user_speaker(user.id, "и_ан") is None


def test_the_most_used_spelling_wins_outside_ascii_too(ctx):
    from src.services.speaker import find_user_speaker
    user = _user()
    db.session.add_all([Speaker(name="ИВАН", user_id=user.id, use_count=1),
                        Speaker(name="Иван", user_id=user.id, use_count=5)])
    db.session.commit()
    assert find_user_speaker(user.id, "иван").name == "Иван"


@pytest.mark.parametrize("typed", ["Иван", "иван"])
def test_a_save_reuses_the_profile_and_stores_the_voice_sample(ctx, typed):
    """The report: one profile after the save, its use counted, the sample attached."""
    from src.models import SpeakerVoiceSample
    user = _user()
    db.session.add(Speaker(name="Иван", user_id=user.id, use_count=3))
    db.session.commit()
    rec = _recording(user, embeddings={"SPEAKER_00": EMB, "SPEAKER_01": EMB})

    with patch("src.services.voice_profiles.MIN_SPEECH_SECONDS", 0.0), \
         patch("src.services.speaker_snippets.create_speaker_snippets", return_value=0):
        r = _client(user).post(f"/recording/{rec.id}/update_speakers",
                               json={"speaker_map": {"SPEAKER_00": {"name": typed}}})

    assert r.status_code == 200
    rows = Speaker.query.filter_by(user_id=user.id).all()
    assert [(s.name, s.use_count) for s in rows] == [("Иван", 4)]
    samples = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).all()
    assert [(s.speaker_id, s.label) for s in samples] == [(rows[0].id, "SPEAKER_00")]
    assert rows[0].embedding_count == 1
    saved = json.loads(db.session.get(Recording, rec.id).transcription)
    assert saved[0]["speaker"] == "Иван"


# --- the same comparison in other lookups ----------------------------------

def test_text_equals_matches_whole_values_only(ctx):
    from src.utils.search import text_equals
    user = _user()
    db.session.add_all([Speaker(name="Ärzte", user_id=user.id), Speaker(name="Ärzte 100%", user_id=user.id)])
    db.session.commit()

    def found(value):
        rows = Speaker.query.filter(Speaker.user_id == user.id, text_equals(Speaker.name, value)).all()
        return sorted(s.name for s in rows)

    assert found("ärzte") == ["Ärzte"] and found("ÄRZTE") == ["Ärzte"]
    assert found("ärzte 100%") == ["Ärzte 100%"]
    # '%' and '_' are text, not wildcards.
    assert found("ärzte%") == [] and found("_rzte") == [] and found("ärzt") == []


def test_speaker_suggestions_fold_letters_outside_ascii(ctx):
    user = _user()
    db.session.add_all([Speaker(name="Иван Петров", user_id=user.id), Speaker(name="Ana", user_id=user.id)])
    db.session.commit()
    c = _client(user)
    for typed in ("ив", "ИВАН", "петров"):
        assert [s["name"] for s in c.get("/speakers/search", query_string={"q": typed}).get_json()] == ["Иван Петров"], typed
    assert c.get("/speakers/search", query_string={"q": "олег"}).get_json() == []


def test_a_rename_reaches_the_inquire_chunks_of_a_name_outside_ascii(ctx):
    from src.models import TranscriptChunk
    from src.services.speaker_merge import rename_speaker_in_recordings
    user = _user()
    rec = _recording(user)
    db.session.add_all([
        TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=0, content="a", speaker_name="Иван"),
        TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=1, content="b", speaker_name=" иван "),
        TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=2, content="c", speaker_name="Пётр"),
    ])
    db.session.commit()
    updated, _ = rename_speaker_in_recordings(user.id, "Иван", "Иван Петров")
    db.session.commit()
    assert updated == 2
    names = [c.speaker_name for c in TranscriptChunk.query.filter_by(recording_id=rec.id).order_by(TranscriptChunk.chunk_index)]
    assert names == ["Иван Петров", "Иван Петров", "Пётр"]


def test_the_recording_list_filters_by_tag_and_speaker_outside_ascii(ctx):
    from src.models import RecordingTag, Tag
    user = _user()
    tag_name = f"Встречи{uuid.uuid4().hex[:6]}"
    tag = Tag(name=tag_name, user_id=user.id)
    db.session.add(tag)
    tagged, plain = _recording(user), _recording(user)
    tagged.participants = "Иван Петров, Ana"
    db.session.add(RecordingTag(recording_id=tagged.id, tag_id=tag.id, order=1))
    db.session.commit()
    c = _client(user)

    def ids(q):
        return {r["id"] for r in c.get("/api/recordings", query_string={"q": q, "per_page": 100}).get_json()["recordings"]}

    assert ids(f"tag:{tag_name}") == {tagged.id}
    assert ids(f"tag:{tag_name.lower()}") == {tagged.id}
    assert ids("speaker:иван") == {tagged.id}
    assert ids("speaker:Иван_Петров") == {tagged.id}
    assert plain.id not in ids("speaker:ИВАН")


def test_a_group_name_is_taken_in_any_case_outside_ascii(ctx):
    from src.api.groups import _group_name_taken
    from src.models import Group
    name = f"Отдел Продаж {uuid.uuid4().hex[:6]}"
    group = Group(name=name)
    db.session.add(group)
    db.session.commit()
    try:
        assert _group_name_taken(name) and _group_name_taken(name.lower()) and _group_name_taken(name.upper())
        assert not _group_name_taken(name.lower(), exclude_id=group.id)
        assert not _group_name_taken(name + " 2")
    finally:
        db.session.delete(group)
        db.session.commit()


def test_an_export_name_held_by_another_recording_gets_the_id_outside_ascii(ctx):
    from src.file_exporter import render_export_filename
    user = _user()
    user.export_filename_template = "{{title}}"
    first, second = _recording(user), _recording(user)
    first.title = second.title = "Встреча"
    first.export_filename = "Встреча"
    db.session.commit()
    # Before the fix the same name came back, and the second export file replaced the first.
    assert render_export_filename(second, user) == f"Встреча_{second.id}"
    second.title = "ВСТРЕЧА"
    assert render_export_filename(second, user) == f"ВСТРЕЧА_{second.id}"
    assert render_export_filename(first, user) == "Встреча"


def test_a_username_outside_ascii_signs_in_through_the_api(ctx):
    from src.api.auth import authenticate_password_credentials
    from src.app import bcrypt
    suffix = uuid.uuid4().hex[:6]
    user = User(username=f"Иван{suffix}", email=f"iv_{suffix}@local.test",
                password=bcrypt.generate_password_hash("SecretPass123!").decode("utf-8"))
    db.session.add(user)
    db.session.commit()
    _made.append(user.id)
    with app.test_request_context():
        for typed in (f"Иван{suffix}", f"иван{suffix}"):
            found, refusal = authenticate_password_credentials(typed, "SecretPass123!", allow_username=True)
            assert refusal is None and found is not None and found.id == user.id, typed
        found, refusal = authenticate_password_credentials(f"Иван{suffix}", "wrong", allow_username=True)
        assert refusal == "bad_password"
