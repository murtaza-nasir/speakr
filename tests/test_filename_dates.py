"""
Tests for filename meeting-date parsing (#342).

Covers the parsing utility (presets, auto mode, custom regex, timezone
conversion, validation) and the account-settings save path.
"""

import sys
import os
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils.filename_dates import (
    parse_filename_date,
    validate_custom_regex,
    VALID_PATTERN_KEYS,
)

from tests.support import login as _login


# ===========================================================================
# Preset patterns
# ===========================================================================

# A match with a time and no time zone is read as UTC; a date alone is noon UTC.
@pytest.mark.parametrize('name, pattern, expected', [
    pytest.param('20260716_meeting.mp3', 'yyyymmdd', datetime(2026, 7, 16, 12, 0), id='yyyymmdd'),
    pytest.param('20260716_1102.mp3', 'yyyymmdd_hhmm', datetime(2026, 7, 16, 11, 2), id='yyyymmdd_hhmm'),
    pytest.param('2026-07-16 team sync.m4a', 'yyyy-mm-dd', datetime(2026, 7, 16, 12, 0), id='yyyy-mm-dd'),
    pytest.param('2026-07-16 11-02 sync.m4a', 'yyyy-mm-dd', datetime(2026, 7, 16, 11, 2), id='yyyy-mm-dd with time'),
    pytest.param('260716_1102.mp3', 'yymmdd_hhmm', datetime(2026, 7, 16, 11, 2), id='yymmdd_hhmm'),
    pytest.param('260716.mp3', 'yymmdd', datetime(2026, 7, 16, 12, 0), id='yymmdd, explicit only'),
])
def test_preset_pattern(name, pattern, expected):
    assert parse_filename_date(name, pattern) == expected


def test_yyyy_mm_dd_underscore_and_dot_separators():
    assert parse_filename_date('2026_07_16.wav', 'yyyy-mm-dd') == datetime(2026, 7, 16, 12, 0)
    assert parse_filename_date('2026.07.16.wav', 'yyyy-mm-dd') == datetime(2026, 7, 16, 12, 0)


# ===========================================================================
# Auto mode
# ===========================================================================

def test_auto_matches_common_formats():
    assert parse_filename_date('20260716_meeting.mp3', 'auto') == datetime(2026, 7, 16, 12, 0)
    assert parse_filename_date('20260716_1102_call.mp3', 'auto') == datetime(2026, 7, 16, 11, 2)
    assert parse_filename_date('rec 2026-07-16.ogg', 'auto') == datetime(2026, 7, 16, 12, 0)
    assert parse_filename_date('260716_1102.mp3', 'auto') == datetime(2026, 7, 16, 11, 2)


@pytest.mark.parametrize('name, pattern', [
    # Any six digits would qualify as yymmdd, so auto must not guess.
    pytest.param('123456.mp3', 'auto', id='auto: bare six digits'),
    # A 10-digit run must not donate an inner "date".
    pytest.param('8005551234.wav', 'auto', id='auto: phone number'),
    pytest.param('team meeting notes.mp3', 'auto', id='auto: no date'),
    pytest.param('20261340_x.mp3', 'yyyymmdd', id='month 13'),
    pytest.param('20260732_x.mp3', 'yyyymmdd', id='day 32'),
    pytest.param('20260716_2560.mp3', 'yyyymmdd_hhmm', id='hour 25'),
    pytest.param('', 'auto', id='empty file name'),
    pytest.param(None, 'auto', id='no file name'),
    pytest.param('20260716.mp3', 'custom', id='custom without a regex'),
    pytest.param('20260716.mp3', 'nonsense', id='unknown pattern key'),
])
def test_no_date_is_read(name, pattern):
    assert parse_filename_date(name, pattern) is None


# ===========================================================================
# Timezone conversion
# ===========================================================================

@pytest.mark.parametrize('name, pattern, offset, expected', [
    # UTC-5 (offset +300): 11:02 local -> 16:02 UTC
    pytest.param('20260716_1102.mp3', 'yyyymmdd_hhmm', 300, datetime(2026, 7, 16, 16, 2), id='offset applied to a time'),
    # With a known offset a date-only match anchors at local midnight.
    pytest.param('20260716.mp3', 'yyyymmdd', 300, datetime(2026, 7, 16, 5, 0), id='offset applied to a date alone'),
    pytest.param('20260716.mp3', 'yyyymmdd', None, datetime(2026, 7, 16, 12, 0), id='date alone without offset is noon UTC'),
    pytest.param('20260716_1102.mp3', 'yyyymmdd_hhmm', 100000, datetime(2026, 7, 16, 11, 2), id='absurd offset ignored'),
])
def test_tz_offset(name, pattern, offset, expected):
    assert parse_filename_date(name, pattern, tz_offset_minutes=offset) == expected


# ===========================================================================
# Custom regex
# ===========================================================================

@pytest.mark.parametrize('rx, name, expected', [
    pytest.param(r'rec-(?P<day>\d{2})\.(?P<month>\d{2})\.(?P<year>\d{4})', 'rec-16.07.2026.mp3',
                 datetime(2026, 7, 16, 12, 0), id='date groups'),
    pytest.param(r'(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})T(?P<hour>\d{2})(?P<minute>\d{2})', '20260716T1102.mp3',
                 datetime(2026, 7, 16, 11, 2), id='date and time groups'),
])
def test_custom_regex_named_groups(rx, name, expected):
    assert parse_filename_date(name, 'custom', custom_regex=rx) == expected


def test_custom_regex_invalid_returns_none():
    assert parse_filename_date('x.mp3', 'custom', custom_regex='(unclosed') is None


def test_validate_custom_regex_accepts_good():
    assert validate_custom_regex(r'(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})') is None


def test_validate_custom_regex_missing_groups():
    err = validate_custom_regex(r'(?P<year>\d{4})')
    assert err is not None and 'month' in err and 'day' in err


@pytest.mark.parametrize('rx', ['(unclosed', ''], ids=['broken', 'empty'])
def test_validate_custom_regex_rejects(rx):
    assert validate_custom_regex(rx) is not None


def test_pattern_keys_include_ui_options():
    for key in ('auto', 'yyyymmdd', 'yyyymmdd_hhmm', 'yyyy-mm-dd', 'yymmdd_hhmm', 'yymmdd', 'custom'):
        assert key in VALID_PATTERN_KEYS


# ===========================================================================
# Settings save path (POST /account preferences form)
# ===========================================================================

os.environ.setdefault('WTF_CSRF_ENABLED', 'false')

from src.app import app, db
from src.models import User

app.config['WTF_CSRF_ENABLED'] = False


def _make_settings_user(suffix):
    user = User(
        username=f'fnd_settings_user_{suffix}',
        email=f'fnd_settings_{suffix}@local.test',
    )
    db.session.add(user)
    db.session.commit()
    return user


def test_settings_save_and_validation():
    with app.app_context():
        user = _make_settings_user('a')
        client = app.test_client()
        _login(client, user)
        try:
            # Enable with a preset.
            resp = client.post('/account', data={
                'preferences_form': '1',
                'parse_filename_dates': 'on',
                'filename_date_pattern': 'yyyymmdd',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            assert resp.status_code == 200, resp.data
            db.session.refresh(user)
            assert user.parse_filename_dates is True
            assert user.filename_date_pattern == 'yyyymmdd'

            # Custom with an invalid regex is rejected and does not save.
            resp = client.post('/account', data={
                'preferences_form': '1',
                'parse_filename_dates': 'on',
                'filename_date_pattern': 'custom',
                'filename_date_regex': '(unclosed',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            assert resp.status_code == 400
            db.session.rollback()
            db.session.refresh(user)
            assert user.filename_date_pattern == 'yyyymmdd'

            # Custom with a valid regex saves.
            rx = r'(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})'
            resp = client.post('/account', data={
                'preferences_form': '1',
                'parse_filename_dates': 'on',
                'filename_date_pattern': 'custom',
                'filename_date_regex': rx,
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            assert resp.status_code == 200
            db.session.refresh(user)
            assert user.filename_date_pattern == 'custom'
            assert user.filename_date_regex == rx

            # A preferences POST WITHOUT the section (e.g. the quick
            # ui-language change) must not clobber the settings.
            resp = client.post('/account', data={
                'preferences_form': '1',
                'ui_language': 'en',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            assert resp.status_code == 200
            db.session.refresh(user)
            assert user.parse_filename_dates is True
            assert user.filename_date_pattern == 'custom'

            # Unknown pattern key falls back to auto.
            resp = client.post('/account', data={
                'preferences_form': '1',
                'filename_date_pattern': 'evil-key',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            assert resp.status_code == 200
            db.session.refresh(user)
            assert user.filename_date_pattern == 'auto'
        finally:
            db.session.delete(user)
            db.session.commit()


# ===========================================================================
# UTC-marked times (#486)
# ===========================================================================

@pytest.mark.parametrize('name', [
    'recording-2026-10-25T11-43-00-000Z.webm',
    'recording-2026-10-25T11:43:00.000Z.webm',
    '2026-10-25T11-43Z.mp3',
    '20261025_1143Z.m4a',
])
def test_utc_suffix_is_not_shifted(name):
    expected = datetime(2026, 10, 25, 11, 43)
    assert parse_filename_date(name, 'auto', tz_offset_minutes=-480) == expected
    assert parse_filename_date(name, 'auto', tz_name='Asia/Shanghai') == expected


@pytest.mark.parametrize('name, zone, expected', [
    pytest.param('recording-2026-10-25T19-43-00.webm', {'tz_name': 'Asia/Shanghai'},
                 datetime(2026, 10, 25, 11, 43), id='local time without suffix is still shifted'),
    pytest.param('2026-10-25 1143 Zoom call.mp3', {'tz_offset_minutes': -480},
                 datetime(2026, 10, 25, 3, 43), id='a Z starting a word is not UTC'),
    pytest.param('2026-10-25Z.mp3', {}, datetime(2026, 10, 25, 12, 0), id='date alone with Z keeps the noon anchor'),
])
def test_times_without_a_utc_suffix(name, zone, expected):
    assert parse_filename_date(name, 'auto', **zone) == expected
