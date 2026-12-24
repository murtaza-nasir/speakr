"""The warning that the calendars need more meeting bots at the same time than allowed."""

import os
import sys
import uuid
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import CalendarConnection, CalendarMeeting, User
from src.services.meeting_bots import service
from src.services.meeting_calendar import capacity, service as calendar
from src.utils.dates import utc_iso
from tests.shared_bot_fixtures import fake, meeting_audio, people  # noqa: F401
from tests.shared_bot_support import meet_url
from tests.support import login_client


@pytest.fixture
def planned(people, monkeypatch):
    """Adds meetings to calendars: planned(uid, url, start hour, end hour)."""
    monkeypatch.setattr(calendar, 'is_enabled', lambda: True)
    with app.app_context():
        CalendarMeeting.query.delete()
        CalendarConnection.query.delete()
        db.session.commit()
    base = datetime.utcnow().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    def add(uid, url, start, end, **fields):
        with app.app_context():
            if CalendarConnection.query.filter_by(user_id=uid).first() is None:
                db.session.add(CalendarConnection(user_id=uid, mode='all', status='connected'))
            db.session.add(CalendarMeeting(**{**dict(
                user_id=uid, event_id=uuid.uuid4().hex, series_key=uuid.uuid4().hex, platform='google_meet',
                state='scheduled', start_at=base + timedelta(hours=start),
                end_at=None if end is None else base + timedelta(hours=end), accepted=True,
                meeting_key=service.meeting_key(url)), **fields}))
            db.session.commit()
    add.base = base
    return add


def test_the_forecast_counts_meetings_that_need_a_bot_at_the_same_time(people, planned, monkeypatch):
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '2')
    monkeypatch.setenv('MEETING_BOT_MAX_PER_USER', '1')
    one, two, three = people(), people(), people()
    a, b, c = meet_url(), meet_url(), meet_url()
    for uid in (one, two, three):
        planned(uid, a, 0, 2)          # one meeting of three users: one bot
    planned(two, b, 2, 3)              # starts when the first one ends
    with app.app_context():
        assert capacity.forecast() == {'instance': None, 'user': None}
    planned(one, b, 1, 3)
    planned(three, c, 1.5, None)       # no end: an hour
    planned(three, meet_url(), 1.5, 2, accepted=False)
    planned(three, meet_url(), 1.5, 2, choice='off')
    planned(people(allowed=False), meet_url(), 1.5, 2)
    with app.app_context():
        found = capacity.forecast()
        assert found['instance'] == {'needed': 3, 'allowed': 2, 'at': utc_iso(planned.base + timedelta(hours=1.5))}
        assert found['user'] == {'needed': 2, 'allowed': 1, 'at': utc_iso(planned.base + timedelta(hours=1))}
        monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '3')
        monkeypatch.setenv('MEETING_BOT_MAX_PER_USER', '2')
        assert capacity.forecast() == {'instance': None, 'user': None}


@pytest.mark.parametrize('later_first', [True, False])
def test_of_users_with_the_same_number_the_first_meetings_are_named(people, planned, later_first):
    users = [people(), people()]
    for uid, start in zip(users, (5, 3) if later_first else (3, 5)):
        planned(uid, meet_url(), start, start + 1)
        planned(uid, meet_url(), start, start + 1)
    with app.app_context():
        assert capacity.forecast()['user']['at'] == utc_iso(planned.base + timedelta(hours=3))


def test_only_administrators_get_the_forecast_and_it_names_nobody(fake, people, planned, monkeypatch):
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '1')
    uid = people()
    planned(uid, meet_url(), 0, 1, title='Secret plans')
    planned(uid, meet_url(), 0, 1, title='Secret plans')
    assert 'forecast' not in login_client(app, uid).get('/api/meeting-bots/config').get_json()
    shown = login_client(app, people(is_admin=True, allowed=False)).get('/api/meeting-bots/config').get_json()
    assert set(shown['forecast']) == {'instance', 'user'}
    assert all(set(line) == {'needed', 'allowed', 'at'} for line in shown['forecast'].values())
    with app.app_context():
        meetings = calendar.upcoming_for(db.session.get(User, uid))
        assert [m['may_lack_bot'] for m in meetings] == [False, True]
