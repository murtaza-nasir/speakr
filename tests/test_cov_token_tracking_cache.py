"""
Coverage for prompt-cache token tracking in src/services/token_tracking.py.

record_usage() now accepts cached_tokens / cache_write_tokens (subsets of the
prompt tokens that a prefix-caching backend served from / wrote to cache).
These must accumulate into the daily aggregate row and surface through
get_today_usage().

The test DB is shared across the suite, so every assertion is scoped to a
freshly created unique user — never to global aggregates.
"""

import pytest

from src.app import app, db
from src.models import User
from src.models.token_usage import TokenUsage
from src.models.transcription_usage import TranscriptionUsage
from src.services.token_tracking import token_tracker
from src.services.transcription_tracking import transcription_tracker


@pytest.fixture
def isolated_user():
    with app.app_context():
        user = User(username="cache_track_user", email="cache_track_test@local.test")
        user.password = "unused"
        db.session.add(user)
        db.session.commit()
        uid = user.id
        try:
            yield uid
        finally:
            db.session.rollback()
            TokenUsage.query.filter_by(user_id=uid).delete()
            TranscriptionUsage.query.filter_by(user_id=uid).delete()
            db.session.query(User).filter_by(id=uid).delete()
            db.session.commit()


def test_record_usage_accumulates_cache_tokens(isolated_user):
    with app.app_context():
        token_tracker.record_usage(
            user_id=isolated_user,
            operation_type="summarization",
            prompt_tokens=8000, completion_tokens=20, total_tokens=8020,
            cached_tokens=6000, cache_write_tokens=1500,
        )
        # Second call on the same day/operation must add to the existing row.
        token_tracker.record_usage(
            user_id=isolated_user,
            operation_type="summarization",
            prompt_tokens=8000, completion_tokens=20, total_tokens=8020,
            cached_tokens=7000, cache_write_tokens=0,
        )

        row = TokenUsage.query.filter_by(
            user_id=isolated_user, operation_type="summarization"
        ).first()
        assert row is not None
        assert row.cached_tokens == 13000
        assert row.cache_write_tokens == 1500
        assert row.request_count == 2


def test_get_today_usage_surfaces_cache_tokens(isolated_user):
    with app.app_context():
        token_tracker.record_usage(
            user_id=isolated_user,
            operation_type="chat",
            prompt_tokens=500, completion_tokens=10, total_tokens=510,
            cached_tokens=300, cache_write_tokens=120,
        )
        today = token_tracker.get_today_usage(user_id=isolated_user)
        assert today["cached_tokens"] == 300
        assert today["cache_write_tokens"] == 120


def test_record_usage_defaults_cache_tokens_to_zero(isolated_user):
    """Existing callers that pass no cache args must still work and store 0."""
    with app.app_context():
        token_tracker.record_usage(
            user_id=isolated_user,
            operation_type="title_generation",
            prompt_tokens=100, completion_tokens=5, total_tokens=105,
        )
        row = TokenUsage.query.filter_by(
            user_id=isolated_user, operation_type="title_generation"
        ).first()
        assert row.cached_tokens == 0
        assert row.cache_write_tokens == 0


# --------------------------------------------------------------------------
# Concurrent first writes of a day (#722)
# --------------------------------------------------------------------------

import logging
import threading
from datetime import date
from unittest.mock import patch

from src.services import usage_aggregate


def _overlapping(call):
    """Run call() in two threads that both find no row of the day before either writes."""
    barrier = threading.Barrier(2)
    real_find = usage_aggregate.find_daily_row
    seen = threading.local()

    def find_then_wait(model, key):
        row = real_find(model, key)
        if not getattr(seen, "done", False):
            seen.done = True
            assert row is None, "the row of the day exists already; the test races nothing"
            barrier.wait(timeout=10)
        return row

    results, errors = [], []

    def worker():
        try:
            with app.app_context():
                results.append(call() is not None)
        except Exception as e:  # pragma: no cover - reported by the assertion below
            errors.append(e)

    with patch.object(usage_aggregate, "find_daily_row", find_then_wait):
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    assert not errors, errors
    return results


def test_concurrent_first_token_write_is_recorded(isolated_user, caplog):
    uid = isolated_user
    with app.app_context():
        TokenUsage.query.filter_by(user_id=uid, date=date.today()).delete()
        db.session.commit()
    caplog.set_level(logging.ERROR)
    results = _overlapping(lambda: token_tracker.record_usage(
        user_id=uid, operation_type="summarization",
        prompt_tokens=10, completion_tokens=1, total_tokens=11, cost=0.25))
    assert results == [True, True]
    with app.app_context():
        rows = TokenUsage.query.filter_by(user_id=uid, date=date.today(), operation_type="summarization").all()
        assert len(rows) == 1
        assert rows[0].request_count == 2
        assert rows[0].total_tokens == 22
        assert rows[0].prompt_tokens == 20
        assert rows[0].cost == pytest.approx(0.5)
    assert "Failed to record token usage" not in caplog.text


def test_concurrent_first_transcription_write_is_recorded(isolated_user, caplog):
    uid = isolated_user
    caplog.set_level(logging.ERROR)
    results = _overlapping(lambda: transcription_tracker.record_usage(
        user_id=uid, connector_type="asr_endpoint", audio_duration_seconds=60, model_name="whisper-1",
        estimated_cost=0.1))
    assert results == [True, True]
    with app.app_context():
        rows = TranscriptionUsage.query.filter_by(user_id=uid, date=date.today(), connector_type="asr_endpoint").all()
        assert len(rows) == 1
        assert rows[0].request_count == 2
        assert rows[0].audio_duration_seconds == 120
        assert rows[0].estimated_cost == pytest.approx(0.2)
        assert rows[0].model_name == "whisper-1"
    assert "Failed to record transcription usage" not in caplog.text


def test_sequential_usage_writes_still_accumulate(isolated_user):
    uid = isolated_user
    with app.app_context():
        first = token_tracker.record_usage(user_id=uid, operation_type="chat", prompt_tokens=10,
                                           completion_tokens=1, total_tokens=11, cost=0.5, model_name="m1")
        second = token_tracker.record_usage(user_id=uid, operation_type="chat", prompt_tokens=10,
                                            completion_tokens=1, total_tokens=11, cost=0.25)
        assert first is not None and second is not None
        row = TokenUsage.query.filter_by(user_id=uid, date=date.today(), operation_type="chat").one()
        assert row.request_count == 2
        assert row.total_tokens == 22
        assert row.cost == pytest.approx(0.75)
        assert row.model_name == "m1"   # a call without a model name keeps the stored one
        t1 = transcription_tracker.record_usage(user_id=uid, connector_type="openai_whisper",
                                                audio_duration_seconds=30, model_name="whisper-1")
        t2 = transcription_tracker.record_usage(user_id=uid, connector_type="openai_whisper",
                                                audio_duration_seconds=90, model_name="whisper-1")
        assert t1 is not None and t2 is not None
        trow = TranscriptionUsage.query.filter_by(user_id=uid, date=date.today(), connector_type="openai_whisper").one()
        assert trow.request_count == 2
        assert trow.audio_duration_seconds == 120
        assert trow.estimated_cost == pytest.approx(0.012)   # whisper-1 at $0.006 a minute


def test_a_lost_insert_race_keeps_the_callers_pending_work(isolated_user, caplog):
    """The winner's row appears between the check and the insert; the caller's change survives."""
    uid = isolated_user
    caplog.set_level(logging.ERROR)
    with app.app_context():
        token_tracker.record_usage(user_id=uid, operation_type="translation", prompt_tokens=5,
                                   completion_tokens=0, total_tokens=5)
        user = db.session.get(User, uid)
        user.name = "Pending change of the caller"
        # The check finds no row, as for the second of two overlapping writers.
        real_find = usage_aggregate.find_daily_row
        calls = []

        def find(model, key):
            calls.append(key)
            return None if len(calls) == 1 else real_find(model, key)

        with patch.object(usage_aggregate, "find_daily_row", find):
            result = token_tracker.record_usage(user_id=uid, operation_type="translation", prompt_tokens=7,
                                                completion_tokens=0, total_tokens=7)
        assert result is not None
        db.session.expire_all()
        row = TokenUsage.query.filter_by(user_id=uid, date=date.today(), operation_type="translation").one()
        assert row.request_count == 2
        assert row.total_tokens == 12
        assert db.session.get(User, uid).name == "Pending change of the caller"
    assert "Failed to record token usage" not in caplog.text
