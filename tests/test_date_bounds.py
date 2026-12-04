"""The date filters and the meeting date accept the same days, 1800 to 2100.

The bounds are DATE_MIN and DATE_MAX in src/utils/dates.py. The recording
list date filters (FILTER_DATE_MIN/MAX, filter_day, filter_year_ok), a
client's meeting date (MEETING_DATE_MIN/MAX, parse_meeting_date), the filter
panel's check (static/js/modules/utils/date-filter.js) and the min and max of
every date input of the recording list filter in templates/ must agree: a date the filter refuses could
not find a recording the meeting date accepts, and the reverse. This test
fails when any of them differ.
"""
import glob
import os
import re

import pytest

from src.utils import dates
from src.utils.dates import MeetingDateError, filter_day, filter_year_ok, parse_meeting_date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_bounds_are_1800_to_2100():
    assert dates.DATE_MIN.isoformat() == "1800-01-01"
    assert dates.DATE_MAX.isoformat() == "2100-12-31"


def test_the_filters_and_the_meeting_date_share_the_bounds():
    assert (dates.FILTER_DATE_MIN, dates.FILTER_DATE_MAX) == (dates.DATE_MIN, dates.DATE_MAX)
    assert (dates.MEETING_DATE_MIN, dates.MEETING_DATE_MAX) == (dates.DATE_MIN, dates.DATE_MAX)


@pytest.mark.parametrize("day,inside", [("1799-12-31", False), ("1800-01-01", True),
                                        ("2100-12-31", True), ("2101-01-01", False)])
def test_both_readers_answer_alike_at_the_ends(day, inside):
    assert (filter_day(day) is not None) is inside
    assert filter_year_ok(int(day[:4])) is inside
    if inside:
        assert parse_meeting_date(day) is not None
    else:
        with pytest.raises(MeetingDateError):
            parse_meeting_date(day)


def test_the_filter_panel_script_has_the_same_bounds():
    with open(os.path.join(ROOT, "static", "js", "modules", "utils", "date-filter.js"), encoding="utf-8") as fh:
        source = fh.read()
    found = dict(re.findall(r"export const (DATE_FILTER_MIN|DATE_FILTER_MAX) = '([^']+)'", source))
    assert found == {"DATE_FILTER_MIN": dates.DATE_MIN.isoformat(),
                     "DATE_FILTER_MAX": dates.DATE_MAX.isoformat()}


def test_every_date_filter_input_has_the_same_bounds():
    """The inputs bound to filterDateRange, in every theme and the phone sheet."""
    inputs = 0
    for path in glob.glob(os.path.join(ROOT, "templates", "**", "*.html"), recursive=True):
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        for tag in re.findall(r"<input\b[^>]*\btype=\"date\"[^>]*>", source, flags=re.S):
            if "filterDateRange" not in tag:
                continue
            inputs += 1
            rel = os.path.relpath(path, ROOT)
            assert f'min="{dates.DATE_MIN.isoformat()}"' in tag, f"{rel}: {tag}"
            assert f'max="{dates.DATE_MAX.isoformat()}"' in tag, f"{rel}: {tag}"
    assert inputs >= 14
