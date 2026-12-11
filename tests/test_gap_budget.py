"""Budget sums and messages that no test read (src/services/budget.py).

A mutation run found them: the first and the last day of the month, the
site totals of the transcription usage, the zeros of a user with one kind of
usage only, the levels in the usage summary, a check without a user, and the
messages in an interface language other than English.

The sums are read for March 2041, a month in which no other test writes
usage, so the site totals are exact.

SHARED-DB: every test removes its users and their usage rows.
"""

import uuid
from datetime import date

import pytest

from src.app import app, db
from src.models import TokenUsage, TranscriptionUsage, User
from src.services import budget

MONTH = date(2041, 3, 15)
BEFORE, FIRST, LAST, AFTER = date(2041, 2, 28), date(2041, 3, 1), date(2041, 3, 31), date(2041, 4, 1)
NOTHING = {"tokens": 0, "token_cost": 0.0, "seconds": 0, "transcription_cost": 0.0}


@pytest.fixture
def users():
    made = []

    def user(**fields):
        s = uuid.uuid4().hex[:8]
        u = User(username=f"gb_{s}", email=f"gb_{s}@local.test", password="x", **fields)
        db.session.add(u)
        db.session.commit()
        made.append(u.id)
        return u

    with app.app_context():
        yield user
        db.session.rollback()
        for model in (TokenUsage, TranscriptionUsage):
            model.query.filter(model.user_id.in_(made)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(made)).delete(synchronize_session=False)
        db.session.commit()


def _tokens(user, n, day=None, cost=0.0):
    db.session.add(TokenUsage(user_id=user.id, date=day or date.today(), operation_type="chat",
                              prompt_tokens=n, completion_tokens=0, total_tokens=n, cost=cost, request_count=1))
    db.session.commit()


def _seconds(user, n, day=None, cost=0.0):
    db.session.add(TranscriptionUsage(user_id=user.id, date=day or date.today(), connector_type="asr_endpoint",
                                      audio_duration_seconds=n, estimated_cost=cost, request_count=1))
    db.session.commit()


# --- the month ------------------------------------------------------------------

def test_the_first_and_the_last_day_count_and_the_days_around_the_month_do_not(users):
    u = users()
    for day, tokens, seconds in ((BEFORE, 1000, 6000), (FIRST, 10, 60), (LAST, 20, 120), (AFTER, 5000, 30000)):
        _tokens(u, tokens, day)
        _seconds(u, seconds, day)
    assert budget.usage_by_user([u.id], MONTH) == {
        u.id: {"tokens": 30, "token_cost": 0.0, "seconds": 180, "transcription_cost": 0.0}}
    assert budget.monthly_used(u.id, budget.TOKENS, MONTH) == 30
    assert budget.monthly_used(u.id, budget.TRANSCRIPTION, MONTH) == 180


# --- one user, several users, the site -------------------------------------------

def test_a_user_with_one_kind_of_usage_has_zeros_for_the_other(users):
    writer, speaker, both, idle, not_asked = users(), users(), users(), users(), users()
    _tokens(writer, 30, FIRST, cost=0.25)
    _tokens(not_asked, 99, FIRST)
    _seconds(speaker, 60, FIRST)
    _tokens(both, 7, LAST, cost=0.5)
    _seconds(both, 90, LAST, cost=0.125)
    _seconds(both, 30, FIRST, cost=0.125)
    assert budget.usage_by_user([writer.id, speaker.id, both.id, idle.id], MONTH) == {
        writer.id: {"tokens": 30, "token_cost": 0.25, "seconds": 0, "transcription_cost": 0.0},
        speaker.id: {"tokens": 0, "token_cost": 0.0, "seconds": 60, "transcription_cost": 0.0},
        both.id: {"tokens": 7, "token_cost": 0.5, "seconds": 120, "transcription_cost": 0.25},
    }
    assert not_asked.id in budget.usage_by_user(None, MONTH)
    # A user without a row this month has used nothing
    assert budget.monthly_used(idle.id, budget.TOKENS, MONTH) == 0
    assert budget.monthly_used(idle.id, budget.TRANSCRIPTION, MONTH) == 0


def test_the_site_totals_are_those_of_the_month(users):
    assert budget.site_usage(MONTH) == NOTHING
    first, second = users(), users()
    _tokens(first, 30, FIRST, cost=0.25)
    _tokens(second, 12, LAST, cost=0.5)
    _tokens(second, 5000, AFTER, cost=8.0)
    _seconds(first, 60, FIRST, cost=0.125)
    _seconds(second, 90, LAST, cost=0.25)
    _seconds(second, 30000, BEFORE, cost=16.0)
    assert budget.site_usage(MONTH) == {"tokens": 42, "token_cost": 0.75, "seconds": 150,
                                        "transcription_cost": 0.375}


# --- the summary of the pages -----------------------------------------------------

def test_the_usage_summary_has_the_level_of_each_meter(users):
    u = users(monthly_token_budget=1000, monthly_transcription_budget=600)
    _tokens(u, 850, FIRST, cost=0.25)
    _seconds(u, 600, LAST, cost=0.5)
    assert budget.usage_summary(u, today=MONTH) == {
        "tokens": {"used": 850, "limit": 1000, "percentage": 85.0, "level": "warning", "cost": 0.25},
        "transcription": {"used": 600, "limit": 600, "used_minutes": 10, "limit_minutes": 10,
                          "percentage": 100.0, "level": "exceeded", "cost": 0.5},
    }
    idle = users(monthly_token_budget=1000, monthly_transcription_budget=600)
    summary = budget.usage_summary(idle, today=MONTH)
    assert (summary["tokens"]["level"], summary["transcription"]["level"]) == (None, None)


# --- the check ----------------------------------------------------------------------

@pytest.mark.parametrize("kind", budget.KINDS)
@pytest.mark.parametrize("user_id", [None, 0])
def test_a_call_without_a_user_is_not_limited(kind, user_id):
    with app.app_context():
        assert budget.enforce_budget(user_id, kind) == (True, 0, None)


@pytest.mark.parametrize("kind,limit,used,message", [
    (budget.TOKENS, 1000, 855, "85,5\xa0% Ihres monatlichen Token-Budgets verbraucht."),
    (budget.TRANSCRIPTION, 600, 500, "83,3\xa0% Ihres monatlichen Transkriptionsbudgets verbraucht."),
    (budget.TOKENS, 1000, 1234,
     "Monatliches Token-Budget aufgebraucht (123,4\xa0%). Bitten Sie Ihren Administrator um mehr."),
    (budget.TRANSCRIPTION, 120000, 123456,
     "Monatliches Transkriptionsbudget aufgebraucht (2.057/2.000 Minuten). "
     "Bitten Sie Ihren Administrator um mehr."),
])
def test_the_message_is_in_the_language_and_notation_of_the_user(users, kind, limit, used, message):
    field = "monthly_token_budget" if kind == budget.TOKENS else "monthly_transcription_budget"
    u = users(ui_language="de", **{field: limit})
    (_tokens if kind == budget.TOKENS else _seconds)(u, used)
    assert budget.check_budget(u.id, kind).message == message
