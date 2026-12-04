"""
Datetime normalization helpers.

Backend timestamps — including meeting_date — are stored as naive UTC and
converted to the viewer's timezone client-side (parseServerInstant). These
helpers normalize incoming values to that convention.
"""

import re
from datetime import date, datetime, timezone
from typing import Optional

# The days a date sent to Speakr may fall on: a recording list date filter
# (#631) and a client's meeting date. A value outside is refused with 400,
# never dropped: a filter that does nothing returned the whole list. The
# date inputs of the filter panel (static/js/modules/utils/date-filter.js
# and the min and max of the date inputs in templates/) use the same bounds;
# tests/test_date_bounds.py fails when any of them differ.
DATE_MIN = date(1800, 1, 1)
DATE_MAX = date(2100, 12, 31)
FILTER_DATE_MIN = DATE_MIN
FILTER_DATE_MAX = DATE_MAX
_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def filter_day(value) -> Optional[date]:
    """The day of a YYYY-MM-DD filter value, or None when the value is not a
    calendar day from FILTER_DATE_MIN to FILTER_DATE_MAX."""
    if not isinstance(value, str) or not _DAY.match(value):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if FILTER_DATE_MIN <= day <= FILTER_DATE_MAX else None


def filter_year_ok(year: int) -> bool:
    """True for a year inside the filter bounds."""
    return FILTER_DATE_MIN.year <= year <= FILTER_DATE_MAX.year


class MeetingDateError(ValueError):
    """A meeting_date value that is not a date or a datetime Speakr stores."""


# The meeting dates a client may write: the days the date filters can find.
MEETING_DATE_MIN = DATE_MIN
MEETING_DATE_MAX = DATE_MAX


def parse_meeting_date(value) -> Optional[datetime]:
    """The stored form (naive UTC) of a meeting_date a client sent, or None
    for no date.

    Every path that writes Recording.meeting_date from a client's value
    reads it here: the web save, the API v1 PATCH, the web and API v1
    uploads (and the watch folder and ASR Voice Recorder uploads that go
    through them), and the duplicate lookup of an upload.
    tests/test_meeting_date_owner.py fails on a parse of a meeting date
    outside this function.

    - None, an empty string or blanks: None (no date; every edit path
      clears the stored date).
    - A date without a time (2026-03-10): noon UTC of that day, so the
      calendar day reads the same from UTC-11 to UTC+11. Python 3.11 reads
      a bare date as midnight, which showed as the previous day west of UTC
      (#412 B5).
    - A datetime with a zone (Z or an offset): converted to UTC.
    - A datetime without a zone: taken as UTC, the storage convention, as
      the web date picker sends it.

    Anything else, and a day outside MEETING_DATE_MIN to MEETING_DATE_MAX,
    raises MeetingDateError. The API answers it with 400
    invalid_meeting_date; the web save and the web upload log it and keep
    their old behaviour (the date is left as it was, or taken from the file).
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise MeetingDateError(f'meeting_date must be a string, not {type(value).__name__}')
    text = value.strip()
    if not text:
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        day = None
    try:
        if day is not None:
            parsed = datetime(day.year, day.month, day.day, 12, 0)
        else:
            parsed = to_utc_naive(datetime.fromisoformat(text))
    except (ValueError, OverflowError) as e:
        raise MeetingDateError(f'meeting_date is not an ISO 8601 date or datetime: {value!r}') from e
    if not MEETING_DATE_MIN <= parsed.date() <= MEETING_DATE_MAX:
        raise MeetingDateError(f'meeting_date is outside {MEETING_DATE_MIN} to {MEETING_DATE_MAX}: {value!r}')
    return parsed


def to_utc_naive(dt: Optional[datetime]) -> Optional[datetime]:
    """Normalize a datetime to naive UTC.

    Aware datetimes are converted to UTC before the tzinfo is stripped.
    Naive datetimes are returned unchanged (assumed to be UTC already).
    """
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """An ISO 8601 string with an explicit UTC marker, e.g. 2026-11-15T09:30:00Z.

    For answers whose reader computes with the instant (the elapsed time of a
    running job). Stored values are naive UTC; the trailing Z says so, and
    the browser's parseServerInstant reads both forms.
    """
    dt = to_utc_naive(dt)
    if dt is None:
        return None
    return dt.isoformat() + 'Z'
