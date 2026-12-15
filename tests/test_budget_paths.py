"""Every entry point gives the same budget answer.

The usage paths: the header meter (GET /api/user/token-budget), the account
page, API v1 stats, the admin user list, the admin user dialog (PUT), the
admin token and transcription user tables, the statistics overview and the
budget notices. Each reads one user's month against src/services/budget.py.
The usage is chosen so that the old copies disagreed: an embedding row
(counted), a row of last month (not counted), and 125 s of a 150 s
transcription budget (83.3% from seconds; the account page said 100% from
whole minutes).

The enforcement paths: the three LLM entry points, the transcription task,
the incognito upload route and the incognito transcription service. A user
at 100% is refused by each with the owner's message; an administrator is
refused the same way.

SHARED-DB: every test uses its own users and removes what it created.
"""

import io
import os
import sys
import time
import uuid
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pytest
from flask import g
from flask.testing import FlaskClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Notification, ProcessingJob, Recording, TokenUsage, TranscriptionUsage, User
from src.services import budget
from src.services import notice_conditions as nc
import src.api.recordings as rec_api
import src.services.llm as llm
import src.tasks.processing as proc

app.config["WTF_CSRF_ENABLED"] = False


class _Client(FlaskClient):
    def open(self, *args, **kwargs):
        g.pop('_login_user', None)
        return super().open(*args, **kwargs)


_users = []


@pytest.fixture
def ctx():
    with app.app_context():
        yield
        db.session.rollback()
        if _users:
            for model in (TokenUsage, TranscriptionUsage, Notification, ProcessingJob, Recording):
                model.query.filter(model.user_id.in_(_users)).delete(synchronize_session=False)
            User.query.filter(User.id.in_(_users)).delete(synchronize_session=False)
            db.session.commit()
            _users.clear()


def _user(is_admin=False, tokens=None, seconds=None):
    s = uuid.uuid4().hex[:8]
    u = User(username=f"bp_{s}", email=f"bp_{s}@local.test", password="x", is_admin=is_admin,
             monthly_token_budget=tokens, monthly_transcription_budget=seconds)
    db.session.add(u)
    db.session.commit()
    _users.append(u.id)
    # SQLite reuses the ids of deleted users: a notice of a deleted user
    # would belong to this one.
    Notification.query.filter_by(user_id=u.id).delete()
    db.session.commit()
    return u


def _tokens(user_id, op, n, day=None, cost=0.0):
    db.session.add(TokenUsage(user_id=user_id, date=day or date.today(), operation_type=op,
                              prompt_tokens=n, completion_tokens=0, total_tokens=n, cost=cost, request_count=1))
    db.session.commit()


def _seconds(user_id, n, day=None, connector="asr_endpoint", cost=0.0):
    db.session.add(TranscriptionUsage(user_id=user_id, date=day or date.today(), connector_type=connector,
                                      audio_duration_seconds=n, estimated_cost=cost, request_count=1))
    db.session.commit()


def _client(user):
    c = _Client(app, app.response_class)
    with c.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    return c


# --- usage ------------------------------------------------------------------

def _last_month():
    return date.today().replace(day=1) - timedelta(days=1)


@pytest.fixture
def world(ctx):
    """A user at 85% of 1000 tokens and 125 of 150 seconds, and an admin."""
    user = _user(tokens=1000, seconds=150)
    _tokens(user.id, "summarization", 600, cost=0.25)
    _tokens(user.id, "embedding", 250, cost=0.01)
    _tokens(user.id, "chat", 5000, day=_last_month())
    _seconds(user.id, 125, connector="openai_whisper", cost=0.0125)
    _seconds(user.id, 9999, day=_last_month())
    admin = _user(is_admin=True)
    return user, admin


TOKENS_USED, TOKENS_PCT = 850, 85.0
SECONDS_USED, SECONDS_PCT = 125, 83.3


# Marks a number that a path does not show, so that a None from a path that
# should show the number fails the comparison.
NOT_SHOWN = "not shown"


def _paths(user, admin):
    """{path: (tokens used, tokens %, seconds used, seconds %)}; NOT_SHOWN where
    a path does not show the number."""
    out = {}
    uc, ac = _client(user), _client(admin)

    r = uc.get("/api/user/token-budget").get_json()
    out["header meter"] = (r["usage"], r["percentage"], NOT_SHOWN, NOT_SHOWN)

    from src.api.auth import _usage_limits
    with app.test_request_context():
        rows = {row["key"]: row for row in _usage_limits(user)}
    out["account page"] = (NOT_SHOWN, rows["tokens"]["percentage"], NOT_SHOWN, rows["transcription"]["percentage"])

    r = uc.get("/api/v1/stats").get_json()
    out["api v1 stats"] = (r["tokens"]["used_this_month"], r["tokens"]["percentage"],
                           r["transcription"]["used_this_month_seconds"], r["transcription"]["percentage"])

    r = ac.get(f"/admin/users?search={user.username}").get_json()
    [row] = [u for u in r["users"] if u["id"] == user.id]
    out["admin user list"] = (row["current_token_usage"], row["token_usage_percentage"],
                              row["current_transcription_usage"], row["transcription_usage_percentage"])

    r = ac.put(f"/admin/users/{user.id}", json={"can_share_publicly": True}).get_json()
    out["admin user dialog"] = (r["current_token_usage"], r["token_usage_percentage"],
                                r["current_transcription_usage"], r["transcription_usage_percentage"])

    [t] = [u for u in ac.get("/admin/token-stats/users").get_json()["users"] if u["user_id"] == user.id]
    [s] = [u for u in ac.get("/admin/transcription-stats/users").get_json()["users"] if u["user_id"] == user.id]
    out["admin usage tables"] = (t["current_usage"], t["percentage"], s["current_usage_seconds"], s["percentage"])

    [o] = [u for u in ac.get("/admin/stats/overview").get_json()["users"] if u["id"] == user.id]
    out["statistics overview"] = (o["tokens_month"], o["token_pct"], NOT_SHOWN, o["minutes_pct"])

    summary = budget.usage_summary(db.session.get(User, user.id))
    out["owner"] = (summary["tokens"]["used"], summary["tokens"]["percentage"],
                    summary["transcription"]["used"], summary["transcription"]["percentage"])
    return out


def test_every_usage_path_reports_the_same_month(world):
    user, admin = world
    expected = (TOKENS_USED, TOKENS_PCT, SECONDS_USED, SECONDS_PCT)
    for path, got in _paths(user, admin).items():
        for want, have in zip(expected, got):
            if have is not NOT_SHOWN:
                assert have == want, (path, got)


def test_the_minutes_are_whole_minutes_of_the_same_seconds(world):
    user, admin = world
    r = _client(user).get("/api/v1/stats").get_json()["transcription"]
    assert (r["used_this_month_minutes"], r["budget_minutes"]) == (2, 2)
    [o] = [u for u in _client(admin).get("/admin/stats/overview").get_json()["users"] if u["id"] == user.id]
    assert (o["minutes_month"], o["minutes_budget"]) == (2, 2)


def _levels(user, admin):
    """{path: (token level, transcription level, storage level)}; NOT_SHOWN
    where a path does not colour that meter."""
    uc, ac = _client(user), _client(admin)
    out = {}
    r = uc.get("/api/user/token-budget").get_json()
    out["header meter"] = (r["level"], NOT_SHOWN, r["storage"].get("level"))
    from src.api.auth import _usage_limits
    with app.test_request_context():
        rows = {row["key"]: row["level"] for row in _usage_limits(user)}
    out["account page"] = (rows["tokens"], rows["transcription"], rows.get("storage"))
    [row] = [u for u in ac.get(f"/admin/users?search={user.username}").get_json()["users"] if u["id"] == user.id]
    out["admin user list"] = (row["token_level"], row["transcription_level"], row["storage_level"])
    r = ac.put(f"/admin/users/{user.id}", json={"can_share_publicly": True}).get_json()
    out["admin user dialog"] = (r["token_level"], r["transcription_level"], r["storage_level"])
    [o] = [u for u in ac.get("/admin/stats/overview").get_json()["users"] if u["id"] == user.id]
    out["statistics overview"] = (o["token_level"], o["minutes_level"], o["storage_level"])
    return out


def test_every_meter_gets_the_same_level_from_the_server(world):
    """The pages colour a meter by this level and compare no percentage."""
    user, admin = world
    u = db.session.get(User, user.id)
    u.storage_quota_mb = 1
    u.monthly_transcription_budget = 125  # used up
    db.session.add(Recording(user_id=user.id, original_filename="s.mp3", audio_path="local://s.mp3",
                             status="COMPLETED", title="storage", file_size=900 * 1024))
    db.session.commit()
    expected = (budget.LEVEL_WARNING, budget.LEVEL_EXCEEDED, budget.LEVEL_WARNING)
    for path, got in _levels(u, admin).items():
        for want, have in zip(expected, got):
            if have is not NOT_SHOWN:
                assert have == want, (path, got)


def test_an_unlimited_user_has_no_level(ctx):
    user, admin = _user(), _user(is_admin=True)
    _tokens(user.id, "chat", 10)
    for path, got in _levels(user, admin).items():
        assert tuple(None if have is NOT_SHOWN else have for have in got) == (None, None, None), path


def test_the_cost_of_the_month_is_the_same_everywhere(world):
    user, admin = world
    r = _client(user).get("/api/v1/stats").get_json()
    assert r["transcription"]["estimated_cost"] == 0.0125
    [o] = [u for u in _client(admin).get("/admin/stats/overview").get_json()["users"] if u["id"] == user.id]
    assert o["cost_month"] == round(0.25 + 0.01 + 0.0125, 6)


def test_the_notices_and_the_check_agree_with_the_displays(world):
    user, _admin = world
    user = db.session.get(User, user.id)
    nc.refresh_for(user)
    levels = {n.kind: n.level for n in Notification.query.filter_by(user_id=user.id)}
    assert levels == {nc.KIND_TOKEN_BUDGET: "warning", nc.KIND_TRANSCRIPTION_BUDGET: "warning"}
    tok = budget.check_budget(user.id, budget.TOKENS)
    tra = budget.check_budget(user.id, budget.TRANSCRIPTION)
    assert tok.can_proceed and round(tok.percentage, 1) == TOKENS_PCT and tok.message
    assert tra.can_proceed and round(tra.percentage, 1) == SECONDS_PCT and tra.message


def test_an_unlimited_user_has_no_percentage_on_any_path(ctx):
    user, admin = _user(), _user(is_admin=True)
    _tokens(user.id, "chat", 10)
    _seconds(user.id, 61)
    for path, (_t, tpct, _s, spct) in _paths(user, admin).items():
        if path == "header meter":
            # Documented as 0 with has_budget false; the meter is hidden.
            assert tpct == 0
            continue
        assert tpct is None and spct is None, path
    assert budget.check_budget(user.id, budget.TOKENS) == (True, 0, None)


def test_the_site_total_counts_this_month_only(world):
    user, admin = world
    before = budget.site_usage()
    _tokens(user.id, "title_generation", 7, day=_last_month())
    r = _client(admin).get("/api/v1/stats?scope=all").get_json()
    assert r["tokens"]["used_this_month"] == before["tokens"]
    assert r["transcription"]["used_this_month_seconds"] == before["seconds"]


def test_the_month_is_the_calendar_month_end_exclusive():
    assert budget.month_bounds(date(2026, 12, 31)) == (date(2026, 12, 1), date(2027, 1, 1))
    assert budget.month_bounds(date(2027, 2, 1)) == (date(2027, 2, 1), date(2027, 3, 1))


# --- enforcement --------------------------------------------------------------

@pytest.fixture
def spent(ctx):
    """A user and an administrator, each with both budgets used up."""
    out = []
    for is_admin in (False, True):
        u = _user(is_admin=is_admin, tokens=1000, seconds=150)
        _tokens(u.id, "chat", 1000)
        _seconds(u.id, 150)
        out.append(u)
    return out


def _llm_client():
    client = MagicMock()
    client.chat.completions.create.side_effect = AssertionError("the model was called over the budget")
    return client


LLM_PATHS = {
    "call_llm_completion": llm.call_llm_completion,
    "call_chat_completion": llm.call_chat_completion,
    "call_translation_completion": llm.call_translation_completion,
}


@pytest.mark.parametrize("name", sorted(LLM_PATHS))
def test_every_llm_entry_point_refuses_a_spent_budget_with_the_owners_message(spent, monkeypatch, name):
    client = _llm_client()
    for attr in ("client", "chat_client", "translation_client"):
        monkeypatch.setattr(llm, attr, client, raising=False)
    for user in spent:
        expected = budget.check_budget(user.id, budget.TOKENS)
        assert not expected.can_proceed
        with pytest.raises(budget.TokenBudgetExceeded) as raised:
            LLM_PATHS[name]([{"role": "user", "content": "q"}], user_id=user.id, operation_type="chat")
        assert raised.value.message == expected.message
        assert raised.value.usage_percentage == expected.percentage
    client.chat.completions.create.assert_not_called()


def _connector():
    connector = MagicMock()
    connector.transcribe.side_effect = AssertionError("transcribed over the budget")
    return connector


def test_the_transcription_task_fails_the_recording_with_the_owners_message(spent):
    for user in spent:
        expected = budget.check_budget(user.id, budget.TRANSCRIPTION)
        rec = Recording(user_id=user.id, original_filename="b.mp3", audio_path="local://b.mp3",
                        status="PENDING", title="budget")
        db.session.add(rec)
        db.session.commit()
        connector = _connector()
        with patch("src.services.transcription.get_connector", return_value=connector):
            proc.transcribe_with_connector(app.app_context(), rec.id, "/nonexistent.mp3", "b.mp3",
                                           time.time(), mime_type="audio/mpeg")
        db.session.expire_all()
        rec = db.session.get(Recording, rec.id)
        assert rec.status == "FAILED"
        assert rec.error_message == expected.message
        connector.transcribe.assert_not_called()


def test_the_incognito_service_refuses_with_the_owners_message(spent):
    connector = _connector()
    registry = MagicMock()
    registry.get_active_connector.return_value = connector
    for user in spent:
        expected = budget.check_budget(user.id, budget.TRANSCRIPTION)
        with patch("src.services.transcription.registry.get_registry", return_value=registry):
            result = proc.transcribe_incognito("/nonexistent.wav", "b.wav", user=user)
        assert result["error"] == expected.message
        assert result["error_code"] == "transcription_budget_exceeded"
    connector.transcribe.assert_not_called()


def test_the_incognito_route_refuses_with_the_owners_message(spent, monkeypatch):
    monkeypatch.setattr(rec_api, "ENABLE_INCOGNITO_MODE", True)
    for user in spent:
        expected = budget.check_budget(user.id, budget.TRANSCRIPTION)
        with patch("src.tasks.processing.transcribe_incognito",
                   side_effect=AssertionError("transcribed over the budget")):
            r = _client(user).post("/api/recordings/incognito",
                                   data={"file": (io.BytesIO(b"\0" * 64), "b.wav")},
                                   content_type="multipart/form-data")
        assert r.status_code == 403
        body = r.get_json()
        assert body["budget_exceeded"] is True and body["error"] == expected.message


def test_a_spent_budget_is_refused_at_exactly_100_percent(ctx):
    user = _user(tokens=1000, seconds=120)
    _tokens(user.id, "chat", 999)
    _seconds(user.id, 119)
    assert budget.enforce_budget(user.id, budget.TOKENS).can_proceed
    assert budget.enforce_budget(user.id, budget.TRANSCRIPTION).can_proceed
    _tokens(user.id, "title_generation", 1)
    _seconds(user.id, 1, connector="openai_whisper")
    with pytest.raises(budget.TokenBudgetExceeded):
        budget.enforce_budget(user.id, budget.TOKENS)
    with pytest.raises(budget.TranscriptionBudgetExceeded):
        budget.enforce_budget(user.id, budget.TRANSCRIPTION)


def test_a_failed_check_lets_the_request_through(ctx):
    user = _user(tokens=1, seconds=1)
    _tokens(user.id, "chat", 10)
    with patch.object(budget, "monthly_used", side_effect=RuntimeError("db down")):
        assert budget.enforce_budget(user.id, budget.TOKENS).can_proceed
