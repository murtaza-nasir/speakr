"""scripts/merge_duplicate_speakers.py merges the saved speakers of one user
that have the same name (#837).

Before the fix of #837 a saved speaker with a capital outside ASCII was not
found on SQLite, so each save made another speaker with that name. The
command merges such speakers with merge_speakers(), the function of
**Merge speakers** in Speaker Management. It groups them as the speaker
lookup (find_user_speaker) compares names, so it merges exactly what the
lookup treats as one speaker: ASCII names that differ only in case too.

SHARED-DB: every assertion is scoped to the users the test made (--user, or
the rows of those users), and their rows are removed afterwards.
"""

import importlib.util
import json
import os
import sys
import uuid
from contextlib import ExitStack
from unittest.mock import patch

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from src.app import app, db
from src.models import (Recording, Speaker, SpeakerSnippet, SpeakerVoiceSample, TranscriptChunk, User)
from src.services import voice_profiles as vp

SCRIPT = os.path.join(ROOT_DIR, "scripts", "merge_duplicate_speakers.py")
_spec = importlib.util.spec_from_file_location("merge_duplicate_speakers", SCRIPT)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

_made = []


def _user(tag="mds"):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=f"{tag}_{suffix}", email=f"{tag}_{suffix}@local.test", password="x")
    db.session.add(user)
    db.session.commit()
    _made.append(user.id)
    return user


@pytest.fixture(autouse=True)
def _remove_rows():
    yield
    users, _made[:] = list(_made), []
    if not users:
        return
    with app.app_context():
        db.session.rollback()
        speakers = [sid for (sid,) in db.session.query(Speaker.id).filter(Speaker.user_id.in_(users))]
        if speakers:
            SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speakers)).delete(synchronize_session=False)
        for model in (SpeakerVoiceSample, TranscriptChunk, Speaker, Recording):
            model.query.filter(model.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _speaker(user, name, use_count=1, samples=0, recording=None):
    speaker = Speaker(name=name, user_id=user.id, use_count=use_count)
    db.session.add(speaker)
    db.session.commit()
    for n in range(samples):
        vector = [0.0] * 256
        vector[(speaker.id + n) % 256] = 1.0
        db.session.add(SpeakerVoiceSample(
            user_id=user.id, speaker_id=speaker.id, recording_id=recording.id if recording else None,
            embedding=vp.to_bytes(vp.normalize(vector)), dimension=256, label=f"SPEAKER_{n:02d}"))
    db.session.commit()
    return speaker


def _recording(user, *names, participants=None, links=None):
    segments = [{"speaker": name, "sentence": f"{name} spoke.", "start_time": float(i), "end_time": i + 1.0}
                for i, name in enumerate(names)]
    for index, speaker_id in (links or {}).items():
        segments[index]["speaker_id"] = speaker_id
    rec = Recording(user_id=user.id, title="r", status="COMPLETED", original_filename="x.mp3",
                    audio_path="local://recordings/x.mp3", transcription=json.dumps(segments, ensure_ascii=False),
                    participants=participants if participants is not None else ", ".join(names))
    db.session.add(rec)
    db.session.commit()
    return rec


def _run(*argv):
    """Run the command; the lines it printed and its exit code."""
    lines = []
    with ExitStack() as stack:
        reindex = stack.enter_context(patch("src.api.recordings.reindex_recording_chunks_async"))
        stack.enter_context(patch("src.file_exporter.ENABLE_AUTO_EXPORT", False))
        code = cli.run(cli.parse_args(list(argv)), out=lines.append)
    return lines, code, reindex


def _state(*users):
    """Everything the command may change for these users."""
    ids = [u.id for u in users]
    db.session.expire_all()
    return {
        "speakers": [(s.id, s.name, s.use_count, s.embedding_count, s.average_embedding, s.user_id)
                     for s in Speaker.query.filter(Speaker.user_id.in_(ids)).order_by(Speaker.id)],
        "samples": [(v.id, v.speaker_id, v.recording_id)
                    for v in SpeakerVoiceSample.query.filter(SpeakerVoiceSample.user_id.in_(ids))
                    .order_by(SpeakerVoiceSample.id)],
        "snippets": [(n.id, n.speaker_id) for n in SpeakerSnippet.query.join(Speaker)
                     .filter(Speaker.user_id.in_(ids)).order_by(SpeakerSnippet.id)],
        "recordings": [(r.id, r.participants, r.transcription)
                       for r in Recording.query.filter(Recording.user_id.in_(ids)).order_by(Recording.id)],
        "chunks": [(c.id, c.speaker_name) for c in TranscriptChunk.query.filter(TranscriptChunk.user_id.in_(ids))
                   .order_by(TranscriptChunk.id)],
    }


@pytest.fixture
def world(ctx):
    """One user with the speakers the bug left behind, and a second user."""
    user, other = _user(), _user("mdo")
    rec = _recording(user, "Иван", "иван", "Ana")
    first = _speaker(user, "Иван", use_count=3, samples=2, recording=rec)      # kept: most samples
    second = _speaker(user, "иван", use_count=9)
    third = _speaker(user, "ИВАН", use_count=1, samples=1)
    ana = _speaker(user, "Ana", use_count=2, samples=1)
    theirs = _speaker(other, "Иван", use_count=4)
    theirs_too = _speaker(other, "Пётр", use_count=1)
    linked = _recording(user, "иван", "ИВАН", "Ana", links={0: second.id, 1: third.id},
                        participants="иван, ИВАН, Ana")
    other_rec = _recording(other, "иван")
    db.session.add_all([
        SpeakerSnippet(speaker_id=second.id, recording_id=linked.id, segment_index=0, text_snippet="иван spoke."),
        SpeakerSnippet(speaker_id=third.id, recording_id=linked.id, segment_index=1, text_snippet="ИВАН spoke."),
        TranscriptChunk(recording_id=linked.id, user_id=user.id, chunk_index=0, content="иван: x", speaker_name="иван"),
    ])
    db.session.commit()
    return {"user": user, "other": other, "first": first.id, "second": second.id, "third": third.id,
            "ana": ana.id, "theirs": theirs.id, "theirs_too": theirs_too.id,
            "rec": rec.id, "linked": linked.id, "other_rec": other_rec.id}


def test_the_dry_run_prints_the_plan_and_changes_nothing(world):
    user, other = world["user"], world["other"]
    before = _state(user, other)
    lines, code, reindex = _run("--user", str(user.id))
    assert code == 0
    assert _state(user, other) == before
    reindex.assert_not_called()
    text = "\n".join(lines)
    assert lines[0] == "Saved speakers that have the same name, dry run. Nothing is changed."
    assert f"User {user.id} ({user.username}):" in lines
    assert f'  Keep speaker {world["first"]} "Иван" (2 voice samples, used 3 times)' in lines
    # The other two, most voice samples first.
    assert lines.index(f'    would merge speaker {world["third"]} "ИВАН" (1 voice sample, used 1 time)') < \
        lines.index(f'    would merge speaker {world["second"]} "иван" (0 voice samples, used 9 times)')
    assert "2 speakers in 1 group would be merged." in lines
    assert "Back up the database, then run the command again with --apply. A merge cannot be undone." in lines
    assert "Ana" not in text
    for untouched in ("ana", "theirs", "theirs_too"):
        assert f'speaker {world[untouched]} ' not in text


def test_apply_merges_and_keeps_samples_counts_and_recording_links(world):
    user, other = world["user"], world["other"]
    others_before = _state(other)
    samples_before = {v[0] for v in _state(user)["samples"]}
    lines, code, reindex = _run("--apply", "--user", user.username)
    assert code == 0, lines
    assert lines[0] == "Merging saved speakers that have the same name."
    assert "Merged 2 speakers in 1 group." in lines

    db.session.expire_all()
    rows = {s.id: s for s in Speaker.query.filter_by(user_id=user.id)}
    assert set(rows) == {world["first"], world["ana"]}
    kept = rows[world["first"]]
    assert kept.name == "Иван"
    assert kept.use_count == 3 + 9 + 1
    # Every voice sample is still there, on the kept speaker or on Ana.
    samples = SpeakerVoiceSample.query.filter_by(user_id=user.id).all()
    assert {v.id for v in samples} == samples_before
    assert sorted(v.speaker_id for v in samples) == sorted([kept.id] * 3 + [world["ana"]])
    assert kept.embedding_count == 3 and kept.average_embedding is not None
    assert rows[world["ana"]].use_count == 2
    # Snippets follow.
    assert {n.speaker_id for n in SpeakerSnippet.query.filter_by(recording_id=world["linked"])} == {kept.id}
    # The recordings show the kept name, and linked segments point at the kept speaker.
    linked = db.session.get(Recording, world["linked"])
    segments = json.loads(linked.transcription)
    assert [s["speaker"] for s in segments] == ["Иван", "Иван", "Ana"]
    assert [s.get("speaker_id") for s in segments] == [kept.id, kept.id, None]
    assert linked.participants == "Иван, Ana"
    unlinked = json.loads(db.session.get(Recording, world["rec"]).transcription)
    assert [s["speaker"] for s in unlinked] == ["Иван", "Иван", "Ana"]
    assert [c.speaker_name for c in TranscriptChunk.query.filter_by(recording_id=world["linked"])] == ["Иван"]
    assert reindex.call_count >= 1
    # The lookup finds the kept speaker by every spelling.
    from src.services.speaker import find_user_speaker
    for spelling in ("Иван", "иван", "ИВАН"):
        assert find_user_speaker(user.id, spelling).id == kept.id
    # The other user has a speaker of the same name: untouched.
    assert _state(other) == others_before


def test_a_second_run_finds_nothing(world):
    user = world["user"]
    assert _run("--apply", "--user", str(user.id))[1] == 0
    after_first = _state(user)
    for argv in (("--user", str(user.id)), ("--apply", "--user", str(user.id))):
        lines, code, reindex = _run(*argv)
        assert code == 0
        assert lines[-1] == "No user has two saved speakers with the same name."
        assert _state(user) == after_first
        reindex.assert_not_called()


def test_without_user_every_user_is_covered_and_users_are_never_mixed(world):
    user, other = world["user"], world["other"]
    dup = _speaker(other, "ИВАН", use_count=1)
    lines, code, _ = _run("--apply")
    assert code == 0, lines
    db.session.expire_all()
    assert {s.id for s in Speaker.query.filter_by(user_id=user.id)} == {world["first"], world["ana"]}
    # The other user's two speakers were merged with each other only.
    theirs = {s.id: s for s in Speaker.query.filter_by(user_id=other.id)}
    assert set(theirs) == {world["theirs"], world["theirs_too"]} and dup.id not in theirs
    assert theirs[world["theirs"]].use_count == 4 + 1
    assert theirs[world["theirs"]].user_id == other.id


def test_the_kept_speaker_has_the_most_samples_then_uses_then_the_lowest_id(ctx):
    user = _user()
    a1 = _speaker(user, "Élodie", use_count=9, samples=1)
    a2 = _speaker(user, "élodie", use_count=1, samples=2)       # most samples
    b1 = _speaker(user, "Östen", use_count=2)
    b2 = _speaker(user, "ÖSTEN", use_count=5)                   # no samples: most uses
    c1 = _speaker(user, "Ωμέγα", use_count=2)                   # equal: lowest id
    c2 = _speaker(user, "ωμέγα", use_count=2)
    groups = cli.plan_user(user)
    assert [[s["id"] for s in members] for members in groups] == [[a2.id, a1.id], [b2.id, b1.id], [c1.id, c2.id]]
    assert _run("--apply", "--user", str(user.id))[1] == 0
    db.session.expire_all()
    assert sorted(s.id for s in Speaker.query.filter_by(user_id=user.id)) == sorted([a2.id, b2.id, c1.id])


def test_a_voice_profile_from_before_samples_counts_as_samples(ctx):
    user = _user()
    plain = _speaker(user, "Иван", use_count=50)
    legacy = _speaker(user, "иван", use_count=1)
    legacy.average_embedding = vp.to_bytes(vp.normalize([1.0] + [0.0] * 255))
    legacy.embedding_count = 4
    db.session.commit()
    (members,) = cli.plan_user(user)
    assert [(s["id"], s["samples"]) for s in members] == [(legacy.id, 4), (plain.id, 0)]


def test_ascii_names_that_differ_in_case_are_merged_as_the_lookup_treats_them(ctx):
    """The lookup finds "John Smith" for "john smith", so the two are one
    speaker for Speakr and the command merges them. Names the lookup keeps
    apart stay apart."""
    from src.services.speaker import find_user_speaker
    user = _user()
    names = ["John Smith", "john smith", " John Smith ", "John Smyth", "John", "Иван", "Ивана", "Ana", "ANA"]
    speakers = [_speaker(user, name, use_count=10 - i) for i, name in enumerate(names)]
    by_id = {s.id: s.name for s in speakers}
    groups = cli.plan_user(user)
    planned = sorted(sorted(by_id[s["id"]] for s in members) for members in groups)
    assert planned == [[" John Smith ", "John Smith", "john smith"], ["ANA", "Ana"]]
    # The same grouping from the lookup: two speakers are in one group when
    # the lookup finds one of them by the name of the other.
    for members in groups:
        ids = {s["id"] for s in members}
        for s in members:
            assert find_user_speaker(user.id, s["name"]).id in ids
    grouped = {s["id"] for members in groups for s in members}
    for s in speakers:
        if s.id not in grouped:
            assert find_user_speaker(user.id, s.name).id == s.id, s.name
    assert _run("--apply", "--user", str(user.id))[1] == 0
    db.session.expire_all()
    left = sorted(s.name for s in Speaker.query.filter_by(user_id=user.id))
    assert left == sorted(["John Smith", "John Smyth", "John", "Иван", "Ивана", "Ana"])
    kept = Speaker.query.filter_by(user_id=user.id, name="John Smith").one()
    assert kept.use_count == 10 + 9 + 8


def test_the_groups_agree_with_text_equals_on_this_database(ctx):
    """Names whose fold differs between the databases ("Straße" and
    "STRASSE" are equal for the Python case fold of SQLite, not for lower()
    of PostgreSQL): the command groups them exactly when the lookup of this
    database treats them as one."""
    from src.services.speaker import find_user_speaker
    user = _user()
    first = _speaker(user, "Straße", use_count=5)
    second = _speaker(user, "STRASSE", use_count=1)
    one_for_the_lookup = find_user_speaker(user.id, "STRASSE").id == first.id
    groups = cli.plan_user(user)
    assert bool(groups) is one_for_the_lookup
    if one_for_the_lookup:
        assert [s["id"] for s in groups[0]] == [first.id, second.id]


def test_diarization_labels_are_never_merged(ctx):
    user = _user()
    labels = [_speaker(user, name, use_count=1, samples=1)
              for name in ("SPEAKER_00", "speaker_00", "Speaker 1", "speaker 1", "Unknown Speaker", "UNKNOWN SPEAKER")]
    real = [_speaker(user, "Dana"), _speaker(user, "dana")]
    before = _state(user)
    lines, code, _ = _run("--user", str(user.id))
    assert "1 speaker in 1 group would be merged." in lines
    text = "\n".join(lines)
    for label in labels:
        assert f"speaker {label.id} " not in text
    assert _state(user) == before
    assert _run("--apply", "--user", str(user.id))[1] == 0
    db.session.expire_all()
    left = {s.id for s in Speaker.query.filter_by(user_id=user.id)}
    assert left == {s.id for s in labels} | {real[0].id}


def test_user_is_an_id_or_a_username_and_an_unknown_one_stops(ctx):
    user = _user()
    assert [u.id for u in cli.find_users(str(user.id))] == [user.id]
    assert [u.id for u in cli.find_users(user.username)] == [user.id]
    assert [u.id for u in cli.find_users(user.username.upper())] == [user.id]
    with pytest.raises(SystemExit) as stopped:
        cli.find_users(f"nobody_{uuid.uuid4().hex}")
    assert "No such user" in str(stopped.value)
    assert user.id in [u.id for u in cli.find_users(None)]


def test_a_failed_group_is_left_as_it_was_and_the_others_are_merged(ctx):
    user = _user()
    a1, a2 = _speaker(user, "Иван", use_count=2), _speaker(user, "иван")
    b1, b2 = _speaker(user, "Élodie", use_count=2), _speaker(user, "élodie")
    from src.services import speaker_merge

    def failing(target_id, source_ids, user_id):
        if target_id == a1.id:
            raise ValueError("boom")
        return speaker_merge_real(target_id, source_ids, user_id)

    speaker_merge_real = speaker_merge.merge_speakers
    lines = []
    with patch("src.services.speaker_merge.merge_speakers", side_effect=failing), \
            patch("src.api.recordings.reindex_recording_chunks_async"):
        code = cli.run(cli.parse_args(["--apply", "--user", str(user.id)]), out=lines.append)
    assert code == 1
    assert any(line.startswith("    FAILED, nothing of this group was changed: ValueError: boom") for line in lines)
    assert "Merged 1 speaker in 1 group." in lines
    assert "1 group failed and was left as it was." in lines
    db.session.expire_all()
    assert {s.id for s in Speaker.query.filter_by(user_id=user.id)} == {a1.id, a2.id, b1.id}


def test_the_command_line_default_is_the_dry_run():
    assert cli.parse_args([]).apply is False and cli.parse_args([]).user is None
    assert cli.parse_args(["--apply", "--user", "7"]).apply is True
    assert "Back up the database before --apply" in cli.__doc__
