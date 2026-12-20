"""The statistics overview aggregates in SQL and keeps the row-by-row answers.

Parity against the explicit per-row rules (daily source buckets, failed
count, completed processing-time median, window totals, model and user
rows) and a structural bound on the SQL: no unbounded SELECT of recording
columns, and fewer statements than the old full-row implementation.

SHARED-DB: users, usage rows and recordings are removed afterwards.
"""

import os
import re
import secrets
import sys
from datetime import date, datetime, timedelta
from statistics import median

import pytest
from sqlalchemy import event

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, TokenUsage, TranscriptionUsage, User
from src.services.admin_stats import build_overview

TODAY = date(2026, 5, 20)
RANGE_START = TODAY - timedelta(days=6)          # 2026-05-14
PREV_END = RANGE_START - timedelta(days=1)       # 2026-05-13
PREV_START = PREV_END - timedelta(days=6)        # 2026-05-07


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        u1 = User(username=f"ag_{s}", email=f"ag_{s}@local.test", password="x",
                  storage_quota_mb=1, monthly_token_budget=1000, monthly_transcription_budget=120)
        u2 = User(username=f"agb_{s}", email=f"agb_{s}@local.test", password="x")
        db.session.add_all([u1, u2])
        db.session.commit()
        ids = {"u1": u1.id, "u2": u2.id, "username": u1.username}
    yield ids
    with app.app_context():
        db.session.rollback()
        for uid in (ids["u1"], ids["u2"]):
            TokenUsage.query.filter_by(user_id=uid).delete()
            TranscriptionUsage.query.filter_by(user_id=uid).delete()
            Recording.query.filter_by(user_id=uid).delete()
            User.query.filter_by(id=uid).delete()
        db.session.commit()


def _rec(uid, when, source="upload", status="COMPLETED", seconds=None, size=100, deleted_at=None):
    db.session.add(Recording(
        user_id=uid, title="r", status=status, created_at=when, processing_source=source,
        processing_time_seconds=seconds, file_size=size, audio_deleted_at=deleted_at,
        error_message="boom" if status == "FAILED" else None,
    ))


def _day(body, iso, part="activity"):
    return next(d for d in body[part]["daily"] if d["date"] == iso)


def _model(body, kind, name):
    return next((m for m in body["usage"]["by_model"] if m["kind"] == kind and m["model"] == name),
                {"tokens": 0, "minutes": 0, "requests": 0, "cost": 0.0})


def _month(body):
    return next(m for m in body["usage"]["monthly"] if (m["year"], m["month"]) == (TODAY.year, TODAY.month))


def _expected_median(lo, hi):
    values = [v for v, in db.session.query(Recording.processing_time_seconds)
              .filter(Recording.created_at >= lo, Recording.created_at < hi,
                      Recording.status == "COMPLETED",
                      Recording.processing_time_seconds.isnot(None),
                      Recording.processing_time_seconds != 0)]
    return int(median(values)) if values else None


def _seed_activity_and_usage(ids):
    noon = datetime.combine(TODAY, datetime.min.time()) + timedelta(hours=12)
    # Current range: six recordings from two users, one failed, one with no
    # processing time, one with deleted audio, sources that map to four buckets.
    _rec(ids["u1"], datetime.combine(RANGE_START, datetime.min.time()), "auto_process", seconds=10, size=100)
    _rec(ids["u1"], datetime.combine(TODAY, datetime.max.time().replace(microsecond=0)),
         "recording_session", seconds=30, size=200)
    _rec(ids["u1"], noon, "merge", status="FAILED", seconds=999, size=300, deleted_at=noon)
    _rec(ids["u1"], noon, None, seconds=0, size=400)
    _rec(ids["u1"], noon, "weird_source", seconds=20, size=500)
    _rec(ids["u2"], noon, "upload", seconds=5, size=50)
    # Previous range and outside both ranges.
    _rec(ids["u1"], datetime.combine(PREV_END, datetime.max.time().replace(microsecond=0)),
         "upload", seconds=5, size=600)
    _rec(ids["u1"], datetime.combine(PREV_START - timedelta(days=1), noon.time()),
         "upload", seconds=7, size=700)

    db.session.add_all([
        TokenUsage(user_id=ids["u1"], date=TODAY, operation_type="chat", total_tokens=500, cost=0.5,
                   request_count=2, cached_tokens=100, cache_write_tokens=40, model_name="m-perf8-chat"),
        TokenUsage(user_id=ids["u1"], date=TODAY, operation_type="embedding", total_tokens=9000, cost=0.1,
                   request_count=3, model_name="m-perf8-emb"),
        TokenUsage(user_id=ids["u1"], date=PREV_END, operation_type="summarization", total_tokens=300,
                   cost=0.3, request_count=1, cached_tokens=10, cache_write_tokens=5, model_name="m-perf8-chat"),
        TranscriptionUsage(user_id=ids["u1"], date=TODAY, connector_type="asr_endpoint",
                           audio_duration_seconds=1200, estimated_cost=0.25, request_count=1, model_name="m-perf8-asr"),
        TranscriptionUsage(user_id=ids["u1"], date=PREV_END, connector_type="asr_endpoint",
                           audio_duration_seconds=600, estimated_cost=0.1, request_count=1, model_name="m-perf8-asr"),
    ])
    db.session.commit()


def test_activity_buckets_and_medians_match_the_row_by_row_rules(world):
    lo = datetime.combine(RANGE_START, datetime.min.time())
    hi = datetime.combine(TODAY + timedelta(days=1), datetime.min.time())
    with app.app_context():
        before = build_overview(7, TODAY)
        before_median = _expected_median(lo, hi)
        _seed_activity_and_usage(world)
        after = build_overview(7, TODAY)
        after_median = _expected_median(lo, hi)

    assert before["activity"]["median_processing_seconds"] == before_median
    assert after["activity"]["median_processing_seconds"] == after_median

    assert after["activity"]["created"] - before["activity"]["created"] == 6
    assert after["activity"]["failed"] - before["activity"]["failed"] == 1
    assert after["activity"]["failure_rate"] == round(after["activity"]["failed"] / after["activity"]["created"] * 100, 1)

    first_before, first_after = _day(before, RANGE_START.isoformat()), _day(after, RANGE_START.isoformat())
    assert first_after["upload"] - first_before["upload"] == 1

    today_before, today_after = _day(before, TODAY.isoformat()), _day(after, TODAY.isoformat())
    assert today_after["upload"] - today_before["upload"] == 2     # upload and NULL source
    assert today_after["recording"] - today_before["recording"] == 1
    assert today_after["merge"] - today_before["merge"] == 1
    assert today_after["other"] - today_before["other"] == 1
    assert today_after["failed"] - today_before["failed"] == 1

    cur, prev = after["overview"], before["overview"]
    assert cur["recordings"]["current"] - prev["recordings"]["current"] == 6
    assert cur["recordings"]["previous"] - prev["recordings"]["previous"] == 1
    assert cur["active_users"]["current"] - prev["active_users"]["current"] == 2
    assert cur["active_users"]["previous"] - prev["active_users"]["previous"] == 1
    assert cur["audio_minutes"]["current"] - prev["audio_minutes"]["current"] == 20
    assert cur["audio_minutes"]["previous"] - prev["audio_minutes"]["previous"] == 10
    assert round(cur["ai_cost"]["current"] - prev["ai_cost"]["current"], 6) == 0.85
    assert round(cur["ai_cost"]["previous"] - prev["ai_cost"]["previous"], 6) == 0.4
    assert cur["ai_requests"]["current"] - prev["ai_requests"]["current"] == 2
    assert cur["ai_requests"]["previous"] - prev["ai_requests"]["previous"] == 1


def test_usage_series_models_and_user_rows_match(world):
    with app.app_context():
        before = build_overview(7, TODAY)
        _seed_activity_and_usage(world)
        after = build_overview(7, TODAY)

        u_before = next(r for r in before["users"] if r["id"] == world["u1"])
        u_after = next(r for r in after["users"] if r["id"] == world["u1"])
        today_before, today_after = _day(before, TODAY.isoformat(), "usage"), _day(after, TODAY.isoformat(), "usage")

    assert today_after["operations"].get("chat", 0) - today_before["operations"].get("chat", 0) == 500
    assert "embedding" not in today_after["operations"]
    assert today_after["embedding_tokens"] - today_before["embedding_tokens"] == 9000
    assert today_after["minutes"] - today_before["minutes"] == 20
    assert after["usage"]["cache_reads"] - before["usage"]["cache_reads"] == 100
    assert after["usage"]["cache_writes"] - before["usage"]["cache_writes"] == 40

    chat_before, chat_after = _model(before, "llm", "m-perf8-chat"), _model(after, "llm", "m-perf8-chat")
    assert chat_after["tokens"] - chat_before["tokens"] == 500    # previous range row is outside by_model
    assert chat_after["requests"] - chat_before["requests"] == 2
    assert round(chat_after["cost"] - chat_before["cost"], 6) == 0.5
    emb = _model(after, "embedding", "m-perf8-emb")
    assert emb["tokens"] == 9000 and emb["requests"] == 3
    asr_before, asr_after = _model(before, "transcription", "m-perf8-asr"), _model(after, "transcription", "m-perf8-asr")
    assert asr_after["minutes"] - asr_before["minutes"] == 20
    assert asr_after["requests"] - asr_before["requests"] == 1
    assert round(asr_after["cost"] - asr_before["cost"], 6) == 0.25

    month_before, month_after = _month(before), _month(after)
    assert month_after["llm_cost"] - month_before["llm_cost"] == pytest.approx(0.8)
    assert month_after["embedding_cost"] - month_before["embedding_cost"] == pytest.approx(0.1)
    assert month_after["transcription_cost"] - month_before["transcription_cost"] == pytest.approx(0.35)
    assert month_after["llm_tokens"] - month_before["llm_tokens"] == 800
    assert month_after["embedding_tokens"] - month_before["embedding_tokens"] == 9000
    assert month_after["minutes"] - month_before["minutes"] == 30

    # The user row counts every recording of the account, storage leaves out
    # deleted audio, and the monthly budget fields come from budget.py.
    assert {k: u_after[k] for k in ("id", "username")} == {"id": world["u1"], "username": world["username"]}
    assert u_before["recordings"] == 0 and u_after["recordings"] == 7
    assert u_before["storage"] == 0 and u_after["storage"] == 2500
    assert u_after["storage_quota"] == 1024 * 1024 and u_after["storage_pct"] == pytest.approx(0.2)
    assert u_after["last_recording_at"] == datetime.combine(TODAY, datetime.max.time().replace(microsecond=0)).isoformat() + "Z"
    assert (u_after["tokens_month"], u_after["token_budget"], u_after["token_pct"]) == (9800, 1000, 980.0)
    assert (u_after["minutes_month"], u_after["minutes_budget"], u_after["minutes_pct"]) == (30, 2, 1500.0)
    assert (u_after["token_level"], u_after["minutes_level"]) == ("exceeded", "exceeded")
    assert u_after["cost_month"] == pytest.approx(1.25)


def test_overview_aggregates_in_sql_without_unbounded_recording_load(world):
    with app.app_context():
        noon = datetime.combine(TODAY, datetime.min.time()) + timedelta(hours=12)
        for i in range(40):
            _rec(world["u1"], noon - timedelta(days=i % 7), "upload", seconds=10 + i, size=100 + i)
        db.session.commit()

        selects = []

        def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                selects.append(statement)

        engine = db.engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            body = build_overview(7, TODAY)
        finally:
            event.remove(engine, "before_cursor_execute", capture)

    assert body["activity"]["created"] >= 40
    assert selects
    # The old implementation ran 18 statements, one of them selecting every
    # recording row in the range. The bound leaves room for a new aggregate
    # while still catching that full-row scan coming back.
    assert len(selects) <= 17
    recording_selects = [s for s in selects if re.search(r"\bFROM\s+recording\b", s, re.IGNORECASE)]
    assert recording_selects
    for sql in recording_selects:
        upper = sql.upper()
        bounded = ("GROUP BY" in upper or "LIMIT" in upper
                   or re.search(r"\b(COUNT|SUM|MAX|MIN|AVG)\s*\(", upper))
        assert bounded, f"unbounded recording SELECT:\n{sql}"
