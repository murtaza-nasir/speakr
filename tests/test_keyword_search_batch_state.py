"""Keyword search loads shared recording state for its candidates in one query.

A recipient searching their own notes on shared recordings reads the
personal notes from SharedRecordingState; the search used to issue one
state query per non-owned candidate. The notes still match only the
caller's own notes (owner notes for owned recordings, personal notes for
shared recordings), and the number of SQL statements does not grow with
the number of candidates.

SHARED-DB: users, recordings, shares and states are removed afterwards.
"""

import os
import secrets
import sys
import threading
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy import event

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import InternalShare, Recording, SharedRecordingState, User  # noqa: E402
from src.services import search_v1  # noqa: E402


@contextmanager
def count_statements():
    statements = []
    thread = threading.get_ident()

    def _before(conn, cursor, statement, parameters, context, executemany):
        if threading.get_ident() == thread:
            statements.append(statement)

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _before)


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        word = f"bkeyword{s}"
        owner = User(username=f"ksbo_{s}", email=f"ksbo_{s}@local.test", password="x")
        reader = User(username=f"ksbr_{s}", email=f"ksbr_{s}@local.test", password="x")
        db.session.add_all([owner, reader])
        db.session.commit()
        own = Recording(user_id=reader.id, title="Own sync", status="COMPLETED", original_filename="own.wav",
                        notes=f"own-note {word}")
        db.session.add(own)
        shared = []
        for i in range(9):
            rec = Recording(user_id=owner.id, title=f"Shared {i}", status="COMPLETED",
                            original_filename=f"shared-{i}.wav", notes=f"owner-only {word} {i}")
            db.session.add(rec)
            db.session.flush()
            shared.append(rec)
            db.session.add(SharedRecordingState(recording_id=rec.id, user_id=reader.id,
                                                personal_notes=f"personal {word} {i}"))
        without_state = Recording(user_id=owner.id, title=f"Shared title {word}", status="COMPLETED",
                                  original_filename="no-state.wav", notes=f"owner-only {word} no-state")
        db.session.add(without_state)
        db.session.flush()
        shared.append(without_state)
        db.session.add_all([
            InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=reader.id)
            for rec in shared
        ])
        db.session.commit()
        ids = dict(owner=owner.id, reader=reader.id, word=word, own=own.id,
                   shared=[rec.id for rec in shared], without_state=without_state.id)
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        rec_ids = [ids["own"], *ids["shared"]]
        user_ids = [ids["owner"], ids["reader"]]
        SharedRecordingState.query.filter(SharedRecordingState.recording_id.in_(rec_ids)).delete(
            synchronize_session=False)
        InternalShare.query.filter(InternalShare.recording_id.in_(rec_ids)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(rec_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def test_search_matches_the_callers_notes_on_owned_and_shared_recordings(world):
    with app.app_context():
        reader = db.session.get(User, world["reader"])
        hits, _ = search_v1.keyword_search(reader, world["word"], fields=("title", "notes"),
                                           scope="all", limit=100)
        notes_hits = [h for h in hits if h["field"] == "notes"]
        expected = {f"own-note {world['word']}"}
        expected.update(f"personal {world['word']} {i}" for i in range(9))
        assert {h["text"] for h in notes_hits} == expected
        assert {h["recording_id"] for h in notes_hits} == set(world["shared"][:9]) | {world["own"]}
        assert all("owner-only" not in h["text"] for h in hits)
        assert len([h for h in hits if h["field"] == "title"]) == 1

        owner = db.session.get(User, world["owner"])
        owner_hits, _ = search_v1.keyword_search(owner, world["word"], fields=("notes",),
                                                 scope="own", limit=100)
        assert {h["text"] for h in owner_hits} == {
            f"owner-only {world['word']} {i}" for i in range(9)
        } | {f"owner-only {world['word']} no-state"}


def test_shared_notes_are_loaded_in_one_query_whatever_the_candidate_count(world):
    with app.app_context():
        reader = db.session.get(User, world["reader"])
        with count_statements() as statements:
            hits, _ = search_v1.keyword_search(reader, world["word"], fields=("notes",),
                                               scope="all", limit=100)
        assert {h["recording_id"] for h in hits} == set(world["shared"][:9]) | {world["own"]}
        # The candidate query and one batched SharedRecordingState query,
        # never one query per shared candidate.
        assert len(statements) <= 3, statements
