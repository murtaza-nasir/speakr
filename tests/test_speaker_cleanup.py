"""Removal of speaker profiles that no recording uses (src/services/speaker_cleanup.py).

The cleanup deletes voice profiles, so every rule is run here on rows: the
switch DELETE_ORPHANED_SPEAKERS (off by default), what counts as an orphan
(no snippet and no embedding entry of a recording that still exists), the
trimming of embedding entries of deleted recordings, the dry run, and the
user filter of get_orphaned_speakers.

SHARED-DB: the cleanup reads every speaker of the database, so the tests
check their own rows by id and count against a baseline taken first. Users,
recordings, speakers and snippets are removed afterwards.
"""

import json
import secrets

import pytest

from src.app import app, db
from src.models import Recording, Speaker, SpeakerSnippet, User
from src.services import speaker_cleanup as sc
from src.services.recording_deletion import cleanup_orphaned_speakers_quietly

GONE = 2_000_000_000  # an id no recording has


@pytest.fixture
def world():
    made = {"users": []}

    def user():
        s = secrets.token_hex(4)
        u = User(username=f"spc_{s}", email=f"spc_{s}@local.test", password="x")
        db.session.add(u)
        db.session.commit()
        made["users"].append(u.id)
        return u

    def recording(u):
        r = Recording(user_id=u.id, title="r", status="COMPLETED", original_filename="r.mp3")
        db.session.add(r)
        db.session.commit()
        return r

    def speaker(u, name, history=None, snippet_of=None, embedding_count=0):
        sp = Speaker(name=name, user_id=u.id, embeddings_history=history, embedding_count=embedding_count)
        db.session.add(sp)
        db.session.commit()
        if snippet_of is not None:
            db.session.add(SpeakerSnippet(speaker_id=sp.id, recording_id=snippet_of.id, segment_index=0,
                                          text_snippet="hello"))
            db.session.commit()
        return sp.id

    with app.app_context():
        made.update(user=user, recording=recording, speaker=speaker)
        yield made
        db.session.rollback()
        for uid in made["users"]:
            ids = [s.id for s in Speaker.query.filter_by(user_id=uid)]
            if ids:
                SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(ids)).delete(synchronize_session=False)
            Speaker.query.filter_by(user_id=uid).delete()
            Recording.query.filter_by(user_id=uid).delete()
            User.query.filter_by(id=uid).delete()
        db.session.commit()


@pytest.fixture
def cast(world):
    """One user with one speaker of every kind; the ids by kind."""
    u = world["user"]()
    rec = world["recording"](u)
    live, dead = {"recording_id": rec.id, "similarity": 0.9}, {"recording_id": GONE, "similarity": 0.8}
    return {
        "user": u, "recording": rec, "live": live,
        "bare": world["speaker"](u, "Bare", embedding_count=3),
        "with_snippet": world["speaker"](u, "Snippet", snippet_of=rec),
        "with_live_history": world["speaker"](u, "Live", history=[live]),
        "with_dead_history": world["speaker"](u, "Dead", history=[dead, dict(dead)]),
        "with_mixed_history": world["speaker"](u, "Mixed", history=[dead, live]),
        "with_text_history": world["speaker"](u, "Text", history=json.dumps([live])),
        "with_unreadable_history": world["speaker"](u, "Unreadable", history="not json"),
    }


ORPHANS = {"bare", "with_dead_history", "with_unreadable_history"}
KEPT = {"with_snippet", "with_live_history", "with_mixed_history", "with_text_history"}


def present(cast):
    db.session.expire_all()
    return {kind for kind in ORPHANS | KEPT if db.session.get(Speaker, cast[kind]) is not None}


def history_of(speaker_id):
    db.session.expire_all()
    return db.session.get(Speaker, speaker_id).embeddings_history


@pytest.mark.parametrize("value", [None, "false", "0", "no", ""])
def test_no_speaker_is_removed_while_the_switch_is_off(cast, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("DELETE_ORPHANED_SPEAKERS", raising=False)
    else:
        monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", value)
    stats = sc.cleanup_orphaned_speakers()
    assert stats == {"speakers_deleted": 0, "embeddings_removed": 0, "speakers_evaluated": 0,
                     "orphaned_speakers": []}
    assert present(cast) == ORPHANS | KEPT
    assert history_of(cast["with_mixed_history"]) == [{"recording_id": GONE, "similarity": 0.8}, cast["live"]]


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "yes"])
def test_the_switch_is_on_for_true_1_and_yes(world, monkeypatch, value):
    orphan = world["speaker"](world["user"](), "Bare")
    monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", value)
    sc.cleanup_orphaned_speakers()
    assert db.session.get(Speaker, orphan) is None


def test_the_cleanup_removes_orphans_only_and_trims_the_entries_of_deleted_recordings(world, monkeypatch):
    monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", "true")
    sc.cleanup_orphaned_speakers()  # other rows of the shared database are settled first
    u = world["user"]()
    rec = world["recording"](u)
    live, dead = {"recording_id": rec.id, "similarity": 0.9}, {"recording_id": GONE, "similarity": 0.8}
    cast = {
        "bare": world["speaker"](u, "Bare"),
        "with_snippet": world["speaker"](u, "Snippet", snippet_of=rec),
        "with_live_history": world["speaker"](u, "Live", history=[live]),
        "with_dead_history": world["speaker"](u, "Dead", history=[dead, dict(dead)]),
        "with_mixed_history": world["speaker"](u, "Mixed", history=[dead, live]),
        "with_text_history": world["speaker"](u, "Text", history=json.dumps([live])),
        "with_unreadable_history": world["speaker"](u, "Unreadable", history="not json"),
    }
    before = Speaker.query.count()

    stats = sc.cleanup_orphaned_speakers()

    assert present(cast) == KEPT
    assert stats == {"speakers_deleted": 3, "embeddings_removed": 3, "speakers_evaluated": before,
                     "orphaned_speakers": []}
    assert history_of(cast["with_mixed_history"]) == [live]
    assert history_of(cast["with_live_history"]) == [live]
    assert SpeakerSnippet.query.filter_by(speaker_id=cast["with_snippet"]).count() == 1


def test_a_dry_run_lists_the_orphans_and_changes_nothing(cast, monkeypatch):
    monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", "true")
    stats = sc.cleanup_orphaned_speakers(dry_run=True)

    assert present(cast) == ORPHANS | KEPT
    assert history_of(cast["with_mixed_history"]) == [{"recording_id": GONE, "similarity": 0.8}, cast["live"]]
    assert stats["speakers_deleted"] == 0
    assert stats["embeddings_removed"] >= 3
    mine = {row["id"]: row for row in stats["orphaned_speakers"] if row["user_id"] == cast["user"].id}
    assert set(mine) == {cast[kind] for kind in ORPHANS}
    assert mine[cast["bare"]] == {"id": cast["bare"], "name": "Bare", "user_id": cast["user"].id,
                                  "embedding_count": 3}


def test_a_speaker_becomes_an_orphan_when_its_last_recording_is_deleted(world, monkeypatch):
    monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", "true")
    u = world["user"]()
    rec = world["recording"](u)
    by_snippet = world["speaker"](u, "Snippet", snippet_of=rec)
    by_history = world["speaker"](u, "History", history=[{"recording_id": rec.id}])
    assert not {by_snippet, by_history} & set(sc.get_orphaned_speakers(user_id=u.id))

    SpeakerSnippet.query.filter_by(recording_id=rec.id).delete()
    db.session.delete(rec)
    db.session.commit()
    stats = cleanup_orphaned_speakers_quietly()

    assert stats["speakers_deleted"] >= 2
    db.session.expire_all()
    assert db.session.get(Speaker, by_snippet) is None and db.session.get(Speaker, by_history) is None


def test_orphans_are_listed_for_one_user_when_a_user_is_given(world):
    first, second = world["user"](), world["user"]()
    mine, theirs = world["speaker"](first, "Mine"), world["speaker"](second, "Theirs")
    assert sc.get_orphaned_speakers(user_id=first.id) == [mine]
    assert {mine, theirs} <= set(sc.get_orphaned_speakers())


def test_a_failed_cleanup_after_a_deletion_is_swallowed(world, monkeypatch):
    monkeypatch.setenv("DELETE_ORPHANED_SPEAKERS", "true")
    orphan = world["speaker"](world["user"](), "Bare")

    def broken():
        raise RuntimeError("database gone")
    monkeypatch.setattr(sc, "get_orphaned_speakers", broken)

    with pytest.raises(RuntimeError):
        sc.cleanup_orphaned_speakers()
    assert cleanup_orphaned_speakers_quietly() == {}
    assert db.session.get(Speaker, orphan) is not None
