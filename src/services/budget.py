"""The monthly token and transcription budgets: one owner for the rules.

A user's budget was checked in five places (the three LLM entry points of
src/services/llm.py, the transcription task, the incognito route and the
incognito transcription service) and the month's usage was summed in nine
(the account page, the header meter, API v1 stats, the admin user list and
edit dialog, the admin token and transcription user tables, the admin
statistics overview and the budget notices). They drifted: the account page
took the transcription percentage from whole minutes, the overview counted
the month up to today while the trackers counted the calendar month, and
the percentage of an unlimited user was 0 in some answers and null in
others. Every entry point now asks this module.

The rules:

- The period is the calendar month of the server's local date: rows with
  first-of-month <= date < first-of-next-month.
- Tokens are every row of token_usage (LLM calls and embeddings alike);
  transcription is the audio seconds of transcription_usage.
- A budget of None or 0 is no limit: no percentage, never blocked.
- The percentage is used / limit * 100 from the raw units (tokens, seconds).
  Enforcement compares the unrounded value; displays round to one decimal.
- Pages colour a meter by its level ('warning', 'exceeded' or null), sent
  with the numbers; no template or script compares a percentage itself.
- At WARNING_PERCENT a request goes ahead with a warning; at 100 it is refused.
- Administrators are held to their budget like any other user.
- A failed check lets the request through (fail open) and logs the error.
"""

import logging
from collections import namedtuple
from datetime import date, timedelta

from sqlalchemy import func

from src.database import db
from src.models.token_usage import TokenUsage
from src.models.transcription_usage import TranscriptionUsage
from src.models.user import User
from src.utils.localization import format_number, format_percent, translate

logger = logging.getLogger(__name__)

TOKENS = 'tokens'
TRANSCRIPTION = 'transcription'
KINDS = (TOKENS, TRANSCRIPTION)

WARNING_PERCENT = 80
EXCEEDED_PERCENT = 100

LEVEL_WARNING = 'warning'
LEVEL_EXCEEDED = 'exceeded'

_LIMIT_FIELD = {TOKENS: 'monthly_token_budget', TRANSCRIPTION: 'monthly_transcription_budget'}


class BudgetExceeded(Exception):
    """A request refused because the user's monthly budget is used up."""
    # The budget is as used up at the second attempt as at the first: the job
    # queue does not retry (src/services/job_queue.py reads this attribute)
    permanent = True
    kind = None

    def __init__(self, message, usage_percentage=100):
        self.message = message
        self.usage_percentage = usage_percentage
        super().__init__(message)


class TokenBudgetExceeded(BudgetExceeded):
    """Raised when user exceeds their token budget."""
    kind = TOKENS


class TranscriptionBudgetExceeded(BudgetExceeded):
    """Raised when user exceeds their transcription budget."""
    kind = TRANSCRIPTION


_EXCEPTIONS = {TOKENS: TokenBudgetExceeded, TRANSCRIPTION: TranscriptionBudgetExceeded}

# (can_proceed, percentage, message): the shape the trackers returned
BudgetCheck = namedtuple('BudgetCheck', 'can_proceed percentage message')


# --- period and sums -------------------------------------------------------

def month_bounds(today=None):
    """(first day of the month, first day of the next month) of today."""
    today = today or date.today()
    first = today.replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return first, nxt


def _in_month(column, today):
    first, nxt = month_bounds(today)
    return (column >= first) & (column < nxt)


def usage_by_user(user_ids=None, today=None):
    """{user_id: {'tokens', 'token_cost', 'seconds', 'transcription_cost'}}
    for the month, for the given users or every user with usage."""
    out = {}

    def row(uid):
        return out.setdefault(uid, {'tokens': 0, 'token_cost': 0.0, 'seconds': 0, 'transcription_cost': 0.0})

    tq = db.session.query(TokenUsage.user_id, func.sum(TokenUsage.total_tokens), func.sum(TokenUsage.cost)) \
        .filter(_in_month(TokenUsage.date, today))
    sq = db.session.query(TranscriptionUsage.user_id, func.sum(TranscriptionUsage.audio_duration_seconds),
                          func.sum(TranscriptionUsage.estimated_cost)) \
        .filter(_in_month(TranscriptionUsage.date, today))
    if user_ids is not None:
        ids = list(user_ids)
        if not ids:
            return out
        tq = tq.filter(TokenUsage.user_id.in_(ids))
        sq = sq.filter(TranscriptionUsage.user_id.in_(ids))
    for uid, tokens, cost in tq.group_by(TokenUsage.user_id):
        r = row(uid)
        r['tokens'], r['token_cost'] = int(tokens or 0), float(cost or 0)
    for uid, seconds, cost in sq.group_by(TranscriptionUsage.user_id):
        r = row(uid)
        r['seconds'], r['transcription_cost'] = int(seconds or 0), float(cost or 0)
    return out


def site_usage(today=None):
    """The month's totals over every user, same keys as usage_by_user."""
    tokens, token_cost = db.session.query(func.sum(TokenUsage.total_tokens), func.sum(TokenUsage.cost)) \
        .filter(_in_month(TokenUsage.date, today)).one()
    seconds, cost = db.session.query(func.sum(TranscriptionUsage.audio_duration_seconds),
                                     func.sum(TranscriptionUsage.estimated_cost)) \
        .filter(_in_month(TranscriptionUsage.date, today)).one()
    return {'tokens': int(tokens or 0), 'token_cost': float(token_cost or 0),
            'seconds': int(seconds or 0), 'transcription_cost': float(cost or 0)}


def monthly_used(user_id, kind, today=None):
    """Tokens, or transcribed seconds, of the user this month."""
    usage = usage_by_user([user_id], today).get(user_id) or {}
    return usage.get('tokens' if kind == TOKENS else 'seconds', 0)


# --- the rule --------------------------------------------------------------

def limit_of(user, kind):
    """The user's monthly limit in raw units (tokens, seconds), None when unlimited."""
    value = getattr(user, _LIMIT_FIELD[kind], None) if user is not None else None
    return value or None


def percentage(used, limit):
    """used / limit * 100, unrounded; None without a limit."""
    if not limit:
        return None
    return (used or 0) * 100.0 / limit


def level(pct):
    """'exceeded' at 100%, 'warning' at WARNING_PERCENT, else None."""
    if pct is None:
        return None
    if pct >= EXCEEDED_PERCENT:
        return LEVEL_EXCEEDED
    if pct >= WARNING_PERCENT:
        return LEVEL_WARNING
    return None


def budget_level(user, kind):
    """The level of the user's budget this month: 'exceeded', 'warning' or
    None. No query is made for a user without a budget."""
    limit = limit_of(user, kind)
    if not limit:
        return None
    return level(percentage(monthly_used(user.id, kind), limit))


def meter_level(used, limit):
    """The level of any usage meter (a budget or the storage quota): the
    colour a page gives it. Pages compare no number with 80 or 100."""
    return level(percentage(used, limit))


def _message(user, kind, used, limit, pct):
    """The message of a check, in the user's interface language (it is shown
    to them as the error of the blocked request)."""
    lvl = level(pct)
    if lvl is None:
        return None
    language = user.ui_language
    if lvl == LEVEL_EXCEEDED:
        if kind == TOKENS:
            return translate('server.budget.tokenExceeded', language,
                             percent=format_percent(pct, language))
        return translate('server.budget.transcriptionExceeded', language,
                         used=format_number(used // 60, language),
                         budget=format_number(limit // 60, language))
    if kind == TOKENS:
        return translate('server.budget.tokenWarning', language, percent=format_percent(pct, language))
    return translate('server.budget.transcriptionWarning', language, percent=format_percent(pct, language))


def check_budget(user_id, kind):
    """BudgetCheck(can_proceed, percentage, message) of the user's budget.
    Raises on a database error; enforce_budget fails open on it."""
    user = db.session.get(User, user_id)
    limit = limit_of(user, kind)
    if not limit:
        return BudgetCheck(True, 0, None)
    used = monthly_used(user_id, kind)
    pct = percentage(used, limit)
    return BudgetCheck(level(pct) != LEVEL_EXCEEDED, pct, _message(user, kind, used, limit, pct))


def enforce_budget(user_id, kind):
    """Refuse a model or transcription call when the budget is used up.

    Raises TokenBudgetExceeded or TranscriptionBudgetExceeded with the
    user's message. Returns the BudgetCheck otherwise. A check that fails
    lets the call through (fail open)."""
    if not user_id:
        return BudgetCheck(True, 0, None)
    try:
        result = BudgetCheck(*check_budget(user_id, kind))
    except Exception as e:
        logger.warning(f"Budget check failed for user {user_id}: {e}")
        return BudgetCheck(True, 0, None)
    if not result.can_proceed:
        logger.warning(f"User {user_id} exceeded the {kind} budget")
        raise _EXCEPTIONS[kind](result.message, result.percentage)
    if result.percentage is not None and result.percentage >= WARNING_PERCENT:
        noun = 'token' if kind == TOKENS else 'transcription'
        logger.warning(f"User {user_id} at {result.percentage:.1f}% of {noun} budget")
    return result


# --- what the pages and the API show ----------------------------------------

def _display_pct(used, limit):
    pct = percentage(used, limit)
    return round(pct, 1) if pct is not None else None


def usage_summary(user, usage=None, today=None):
    """The month's usage of a user against each budget.

    usage is the user's row of usage_by_user, for a caller that lists many
    users; it is read here when not given.

    {'tokens': {used, limit, percentage, level, cost},
     'transcription': {used, limit, used_minutes, limit_minutes, percentage, level, cost}}
    used and limit are in tokens and seconds; percentage is rounded to one
    decimal and None without a limit; minutes are whole minutes, rounded down.
    """
    if usage is None:
        usage = usage_by_user([user.id], today).get(user.id) or {}
    tokens = int(usage.get('tokens', 0))
    seconds = int(usage.get('seconds', 0))
    tlimit, slimit = limit_of(user, TOKENS), limit_of(user, TRANSCRIPTION)
    return {
        TOKENS: {
            'used': tokens, 'limit': tlimit,
            'percentage': _display_pct(tokens, tlimit),
            'level': level(percentage(tokens, tlimit)),
            'cost': float(usage.get('token_cost', 0.0)),
        },
        TRANSCRIPTION: {
            'used': seconds, 'limit': slimit,
            'used_minutes': seconds // 60,
            'limit_minutes': (slimit // 60) if slimit else None,
            'percentage': _display_pct(seconds, slimit),
            'level': level(percentage(seconds, slimit)),
            'cost': float(usage.get('transcription_cost', 0.0)),
        },
    }


def usage_summaries(users, today=None):
    """{user_id: usage_summary} for many users, with two queries."""
    users = list(users)
    usage = usage_by_user([u.id for u in users], today)
    return {u.id: usage_summary(u, usage.get(u.id) or {}) for u in users}
