"""Filename dates across a daylight-saving change (#412 B9).

The browser sent only its current UTC offset, so a filename dated in summer,
uploaded in winter, was converted with the winter offset: one hour off. The
browser's IANA zone gives the offset that applied on the file's date.
"""

import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.filename_dates import parse_filename_date


# getTimezoneOffset() in January in New York (EST) is 300.
@pytest.mark.parametrize('zone, expected', [
    # 16 Jul 2026 11:02 in New York is EDT (UTC-4) -> 15:02 UTC.
    pytest.param('America/New_York', datetime(2026, 7, 16, 15, 2), id='named zone uses the offset on the date of the file'),
    pytest.param(None, datetime(2026, 7, 16, 16, 2), id='offset only keeps the old behaviour'),
    pytest.param('Not/AZone', datetime(2026, 7, 16, 16, 2), id='invalid zone falls back to the offset'),
])
def test_winter_upload_of_a_summer_file(zone, expected):
    assert parse_filename_date("20260716_1102.m4a", "yyyymmdd_hhmm", tz_offset_minutes=300, tz_name=zone) == expected
