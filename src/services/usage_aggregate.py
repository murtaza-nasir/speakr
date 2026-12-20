"""Race-safe writes of the daily usage aggregates (#722).

token_usage and transcription_usage hold one row per user, day and
operation (or connector), under a unique key. Two first writes of a day that
overlap both find no row; the second insert then violates the key. That
insert is made in a savepoint: on the violation only the savepoint is rolled
back, and the amounts are added to the row the other writer stored, in one
UPDATE statement. A row that exists already is updated the same way, so two
concurrent updates cannot overwrite each other's increments either.

The caller's other pending work stays in the session: every statement here
runs in a savepoint, and a failure rolls back that savepoint only. The
session is committed at the end, as the tracking services always did.
"""

import logging
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from src.database import db

logger = logging.getLogger(__name__)


def daily_stats_window(days, today=None):
    """(start date, ascending ISO dates) for the last ``days`` days."""
    today = today or date.today()
    start_date = today - timedelta(days=days - 1)
    dates = []
    current = start_date
    while current <= today:
        dates.append(current.isoformat())
        current += timedelta(days=1)
    return start_date, dates


def recent_month_keys(months, today=None):
    """(year, month) pairs for the last ``months`` calendar months, oldest first."""
    today = today or date.today()
    out = []
    y, m = today.year, today.month
    for _ in range(max(months, 1)):
        out.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return list(reversed(out))


def find_daily_row(model, key):
    """The aggregate row of key, or None. A function of its own so tests can stop a writer here."""
    return model.query.filter_by(**key).first()


def _add_to_row(model, key, amounts, latest):
    """Add amounts to the stored row of key in one UPDATE; returns the number of rows updated."""
    values = {getattr(model, column): func.coalesce(getattr(model, column), 0) + amount
              for column, amount in amounts.items()}
    for column, value in latest.items():
        values[getattr(model, column)] = value
    if hasattr(model, 'updated_at'):
        values[model.updated_at] = datetime.utcnow()
    return db.session.query(model).filter_by(**key).update(values, synchronize_session=False)


def _store(model, key, amounts, latest, found):
    if found and _add_to_row(model, key, amounts, latest):
        return
    try:
        with db.session.begin_nested():
            db.session.add(model(**key, **amounts, **latest))
    except IntegrityError:
        # Another writer stored the row first: add to it. An IntegrityError
        # of another cause leaves no row to update and is raised.
        if not _add_to_row(model, key, amounts, latest):
            raise


def add_daily_usage(model, key, amounts, latest=None, label='usage'):
    """Add amounts to the daily aggregate row of key, creating the row when it is missing.

    model: TokenUsage or TranscriptionUsage. key: the columns of the unique
    key and their values. amounts: column -> amount to add (request_count
    among them). latest: column -> value that replaces the stored one (the
    model name), for values that are not None.

    Returns the stored row after the commit, or None when the write failed;
    a failure is logged and rolls back only this write.
    """
    latest = {column: value for column, value in (latest or {}).items() if value is not None}
    try:
        # Read before the savepoint: on SQLite a read inside the write
        # transaction would hold a lock that a concurrent writer waits on.
        found = find_daily_row(model, key) is not None
        with db.session.begin_nested():
            _store(model, key, amounts, latest, found)
    except Exception as e:
        logger.error(f"Failed to record {label}: {e}")
        if not db.session.is_active:
            db.session.rollback()
        return None
    try:
        db.session.commit()
    except Exception as e:
        logger.error(f"Failed to record {label}: {e}")
        db.session.rollback()
        return None
    return find_daily_row(model, key)
