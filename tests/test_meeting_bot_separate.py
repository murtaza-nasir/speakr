"""Nobody is kept from recording a meeting by a bot somebody else sent to it.

A stranger with the link sends a bot before the organizer. The tests take the
side of the organizer and of the people who were invited."""

import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (
    AuditEvent, CalendarConnection, CalendarMeeting, MeetingBot, MeetingBotRequest, Notification, Recording, User,
)
from src.services import audit
from src.services.meeting_bots import delivery, service
from src.services.meeting_bots.attendee import AttendeeAdapter
from src.services.meeting_bots.base import BotStatus
from src.services.meeting_bots.vexa import VexaAdapter
from src.services.meeting_calendar import service as calendar
from src.services.meeting_calendar.microsoft import CalendarEvent
from tests.shared_bot_fixtures import fake, meeting_audio, people  # noqa: F401
from tests.shared_bot_support import invite, meet_url, post_bot, together
from tests.support import login_client


@pytest.fixture(autouse=True)
def no_notices_left():
    yield
    with app.app_context():
        Notification.query.filter(Notification.kind.like('meeting_bot.%')).delete(synchronize_session=False)
        db.session.commit()


def _post(uid, url, **body):
    answer = post_bot(app, uid, url, invited=False, **body)
    return answer.status_code, answer.get_json()


def _send(uid, url, **body):
    status, answer = _post(uid, url, **body)
    assert status == 201, answer
    return answer['bot']['id']


def _list(uid):
    return login_client(app, uid).get('/api/meeting-bots').get_json()['bots']


def _leave(uid, bot_id):
    return login_client(app, uid).post(f'/api/meeting-bots/{bot_id}/leave')


def _answer(uid, bot_id, accept):
    bot = next(b for b in _list(uid) if b['id'] == bot_id)
    question = next(p['request_id'] for p in bot['people'] if p['status'] == 'asked')
    return login_client(app, uid).post(f'/api/meeting-bots/{bot_id}/answer',
                                       json={'request_id': question, 'accept': accept})


def _report(bot_id, *states, **fields):
    with app.app_context():
        bot = db.session.get(MeetingBot, bot_id)
        events = []
        for state in states:
            service.apply_status(bot, BotStatus(state=state, recording_ready=state == 'processing', **fields), events)
        db.session.commit()


def _owner(bot_id):
    with app.app_context():
        return db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id).user_id


# --- Whose invitation counts ------------------------------------------------------------

def test_an_unasked_invitation_does_not_lead_to_the_bot_of_a_stranger(fake, people):
    url, stranger, victim = meet_url(), people(), people()
    invite(app, url, stranger, invitation='of the stranger')
    invite(app, url, victim, invitation='of the stranger', accepted=False)
    _send(stranger, url)
    assert _post(victim, url)[1]['code'] == 'bot_ask_first'
    # Neither when it was accepted next to the real one
    url = meet_url()
    invite(app, url, stranger, victim, invitation='of the stranger')
    invite(app, url, victim, organizer=victim, invitation='the real one')
    other = people()
    invite(app, url, other, invitation='of the stranger')
    _send(other, url)
    assert _post(victim, url)[1]['code'] == 'bot_ask_first'


# --- The separate bot ----------------------------------------------------------------------

@pytest.mark.parametrize('state', ['waits', 'declined', 'withdrawn'])
def test_a_user_who_is_not_accepted_sends_a_separate_bot(fake, people, state):
    fake.dedup = False
    url, stranger, organizer = meet_url(), people(), people()
    first = _send(stranger, url)
    assert _post(organizer, url, separate=True)[1]['code'] == 'bot_ask_first'
    _send(organizer, url, join=True)
    assert _list(organizer)[0]['can_send_separate'] is True
    if state == 'declined':
        assert _answer(stranger, first, False).status_code == 200
    elif state == 'withdrawn':
        _leave(organizer, first)
    if state != 'withdrawn':
        expected = 'bot_request_waiting' if state == 'waits' else 'bot_request_declined'
        assert _post(organizer, url)[1]['code'] == expected
    second = _send(organizer, url, separate=True, title='Mine')
    assert second != first and len(fake.bots) == 2
    assert not any(b['can_send_separate'] for b in _list(organizer))
    status, again = _post(organizer, url, separate=True)
    assert status == 409 and again['code'] == 'bot_already_sent'
    # The stranger does not see it, and the link leads to the first bot
    assert [b['id'] for b in _list(stranger)] == [first]
    passer_by = people()
    assert _send(passer_by, url, join=True) == first
    _report(second, 'recording', 'processing')
    assert _owner(second) == organizer


def test_the_same_invitation_joins_the_separate_bot_and_not_the_one_of_the_stranger(fake, people):
    fake.dedup = False
    url, stranger, organizer, colleague = meet_url(), people(), people(), people()
    invite(app, url, organizer, colleague, organizer=organizer)
    first = _send(stranger, url)
    _send(organizer, url, join=True)
    second = _send(organizer, url, separate=True)
    assert _post(colleague, url)[1]['code'] == 'bot_in_meeting'
    assert _send(colleague, url, join=True) == second != first


def test_a_separate_bot_counts_for_both_limits(fake, people, monkeypatch):
    fake.dedup = False
    url, stranger, organizer = meet_url(), people(), people()
    _send(stranger, url)
    _send(organizer, url, join=True)
    with app.app_context():
        active = MeetingBot.query.filter(MeetingBot.state.in_(service.ACTIVE_STATES)).count()
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', str(active))
    assert _post(organizer, url, separate=True)[1]['code'] == 'limit_instance'
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '50')
    _send(organizer, meet_url())
    assert _post(organizer, url, separate=True)[1]['code'] == 'limit_user'


def test_a_provider_with_one_bot_per_meeting_says_so(fake, people):
    url, stranger, organizer = meet_url(), people(), people()
    first = _send(stranger, url)
    _send(organizer, url, join=True)
    status, refused = _post(organizer, url, separate=True)
    assert (status, refused['code']) == (409, 'provider_one_bot')
    assert refused['error'] == 'The meeting-bot service allows one bot in this meeting.'
    # Nothing is left of it, and the question stands
    with app.app_context():
        assert MeetingBot.query.filter_by(user_id=organizer).count() == 0
        audit.flush()
        row = AuditEvent.query.filter_by(event='meeting_bot.refused', target_user_id=organizer).one()
        assert (row.outcome, row.details['reason']) == ('failed', 'provider_one_bot')
    assert [(b['id'], b['state']) for b in _list(organizer)] == [(first, 'asked')]


def test_two_tabs_send_one_separate_bot(fake, people):
    fake.dedup = False
    for _ in range(4):
        url, stranger, organizer = meet_url(), people(), people()
        _send(stranger, url)
        _send(organizer, url, join=True)

        def send():
            try:
                return service.ask(db.session.get(User, organizer), {'url': url, 'separate': True})[0].id
            except service.MeetingBotRefused as e:
                return e.code
        results = together(app, send, send, send)
        assert sum(isinstance(r, int) for r in results) == 1, results
        with app.app_context():
            assert MeetingBot.query.filter_by(user_id=organizer).count() == 1


# --- The calendar of the organizer -------------------------------------------------------------

@pytest.fixture
def passes(monkeypatch):
    """Calendars with one meeting that starts now: passes.add(user, url), passes(minute)."""
    start = datetime.utcnow().replace(microsecond=0)
    wanted = {}
    monkeypatch.setattr(calendar, 'is_enabled', lambda: True)

    def events(connection, client, now, begin, end):
        url = wanted[connection.user_id]
        return [CalendarEvent(event_id=f'e{connection.user_id}', series_key='s', title='Mine', start_at=start,
                              end_at=start + timedelta(hours=1), is_cancelled=False, is_all_day=False,
                              is_organizer=True, organizer_email=f'{connection.user_id}@example.test',
                              response='organizer', link_candidates=[url], text='',
                              invitation=f'uid {connection.user_id}', online_links=[url])], True

    monkeypatch.setattr(calendar, '_events', events)

    def run(minute):
        with app.app_context():
            calendar.sync_once(now=start + timedelta(minutes=minute), client=object())

    def add(uid, url):
        wanted[uid] = url
        with app.app_context():
            db.session.add(CalendarConnection(user_id=uid, mode='all', refresh_token='x', status='connected',
                                              account_email=f'{uid}@example.test'))
            db.session.commit()
    run.add = add
    return run


def _row(uid):
    with app.app_context():
        row = CalendarMeeting.query.filter_by(user_id=uid).one()
        return row.state, row.reason, row.bot_id


@pytest.mark.parametrize('how', ['leaves', 'declines', 'not_admitted', 'recorded a little'])
def test_the_calendar_sends_its_own_bot_when_the_one_of_the_stranger_is_gone(fake, people, passes, how):
    url, stranger, organizer = meet_url(), people(), people()
    passes.add(organizer, url)
    first = _send(stranger, url)
    passes(0)
    passes(0.5)
    assert _row(organizer) == ('sent', 'request_waiting', first)
    if how == 'declines':
        assert _answer(stranger, first, False).status_code == 200
        passes(1)
        # The bot is still there
        assert _row(organizer) == ('sent', 'request_declined', first)
    if how in ('leaves', 'declines'):
        _leave(stranger, first)
        _report(first, 'processing')
    elif how == 'not_admitted':
        _report(first, 'failed', failure_reason='not_admitted')
    else:
        _report(first, 'recording', 'processing')
    next(iter(fake.bots.values()))['state'] = 'done'
    passes(2)
    state, reason, bot_id = _row(organizer)
    assert (state, reason) == ('sent', None) and bot_id != first
    with app.app_context():
        assert db.session.get(MeetingBot, bot_id).user_id == organizer


def test_the_calendar_gives_up_after_the_join_window(fake, people, passes):
    url, stranger, organizer = meet_url(), people(), people()
    passes.add(organizer, url)
    first = _send(stranger, url)
    passes(0)
    passes(16)
    assert _row(organizer) == ('sent', 'request_waiting', first)
    _answer(stranger, first, False)
    passes(17)
    assert _row(organizer)[:2] == ('missed', 'request_declined')
    with app.app_context():
        assert MeetingBot.query.filter_by(user_id=organizer).count() == 0


def test_the_calendar_follows_a_separate_bot_sent_by_hand(fake, people, passes):
    fake.dedup = False
    url, stranger, organizer = meet_url(), people(), people()
    passes.add(organizer, url)
    _send(stranger, url)
    passes(0)
    second = _send(organizer, url, separate=True)
    passes(20)
    assert _row(organizer) == ('sent', None, second) and len(fake.bots) == 2


# --- After the owner deleted the recording --------------------------------------------------------

def test_nobody_joins_a_recording_its_owner_deleted(fake, people):
    url, owner, invited, stranger = meet_url(), people(), people(), people()
    invite(app, url, owner, invited)
    bot_id = _send(owner, url)
    _report(bot_id, 'recording', 'processing')
    with app.app_context():
        recording_id = db.session.get(MeetingBot, bot_id).recording_id
        service.run_fetch(db.session.get(Recording, recording_id), {'meeting_bot_id': bot_id})
    assert login_client(app, owner).delete(f'/recording/{recording_id}').status_code == 200
    fetched = len(fake.fetches)
    for uid in (invited, stranger):
        status, refused = _post(uid, url, join=True)
        assert (status, refused['code']) == (409, 'bot_recording_gone')
    with app.app_context():
        service.poll_once()
        assert Recording.query.filter(Recording.user_id.in_([invited, stranger])).count() == 0
        assert [r.user_id for r in delivery.requests_of(bot_id)] == [owner]
    assert len(fake.fetches) == fetched


# --- Answers of a provider that nobody expected ------------------------------------------------------

def _claim(uid, minutes):
    url = meet_url()
    key = service.meeting_key(url)
    then = datetime.utcnow() - timedelta(minutes=minutes)
    bot = MeetingBot(user_id=uid, provider='attendee', platform='google_meet', meeting_url=url, meeting_key=key,
                     meeting_hash=key, bot_name='Speakr recorder', state='joining', created_at=then, started_at=then)
    bot.requests.append(MeetingBotRequest(user_id=uid, created_at=then))
    db.session.add(bot)
    db.session.commit()
    return bot.id


@pytest.mark.parametrize('adapter_class,answers', [
    (VexaAdapter, [{'running_bots': [{'id': 5, 'platform': 'google_meet', 'native_meeting_id': ['x']}]},
                   {'running_bots': 5}, {'running_bots': [5, None]}, [1], 'x']),
    (AttendeeAdapter, [{'results': 5}, {'results': [{'id': ['x']}, 7]}, {'results': [{'id': 'b', 'meeting_url': 4}]},
                       {'results': {'a': 1}}, None]),
])
def test_an_unexpected_answer_is_no_bot(adapter_class, answers, monkeypatch):
    adapter = adapter_class('http://bots.test:8000', 'k')
    with app.app_context():
        for answer in answers:
            monkeypatch.setattr(adapter, '_call', lambda *a, **k: answer)
            assert adapter.find_bot(meet_url(), 'google_meet', request_id='r') is None


def test_unexpected_reasons_of_a_failure(monkeypatch):
    vexa, attendee = VexaAdapter('http://bots.test:8000', 'k'), AttendeeAdapter('http://bots.test:8000', 'k')
    assert vexa._status_of_meeting({'status': 'failed', 'completion_reason': ['x']}).failure_reason == 'provider_error'
    assert attendee._status_of_bot({'state': 'fatal_error', 'events': [{'type': 'x', 'sub_type': ['y']}]}) is not None


def test_one_broken_claim_ends_and_the_other_bots_go_on(fake, people, monkeypatch):
    def broken(url, platform, **kwargs):
        raise TypeError('unhashable')

    monkeypatch.setattr(fake, 'find_bot', broken)
    url, uid = meet_url(), people()
    running = _send(uid, url)
    with app.app_context():
        young, old = _claim(people(), 5), _claim(people(), 11)
        fake.bots[db.session.get(MeetingBot, running).provider_handle]['state'] = 'recording'
        service.poll_once()
        db.session.expire_all()
        states = {bot_id: db.session.get(MeetingBot, bot_id).state for bot_id in (young, old, running)}
        assert states == {young: 'joining', old: 'failed', running: 'recording'}


# --- Asking again and again -----------------------------------------------------------------------------

def test_a_user_asks_at_most_twice(fake, people):
    url, sender, nag = meet_url(), people(), people()
    bot_id = _send(sender, url)
    codes = []
    for _ in range(5):
        status, answer = _post(nag, url, join=True)
        codes.append(answer.get('code', status))
        if status == 201:
            assert len(_list(sender)[0]['people']) == 1
            assert _leave(nag, bot_id).get_json() == {'bot': None}
            assert _leave(nag, bot_id).status_code == 404
        assert _list(nag) == [] and _list(sender)[0]['people'] == []
    assert codes == [201, 201] + ['bot_request_limit'] * 3
    with app.app_context():
        assert Notification.query.filter_by(user_id=sender, resolved_at=None, kind='meeting_bot.question').count() == 0
        audit.flush()
        assert AuditEvent.query.filter_by(event='meeting_bot.asked', target_user_id=nag).count() == 2


def test_two_tabs_do_not_get_past_the_limit(fake, people):
    url, sender, nag = meet_url(), people(), people()
    bot_id = _send(sender, url)
    _send(nag, url, join=True)
    _leave(nag, bot_id)

    def ask_and_take_back():
        user = db.session.get(User, nag)
        try:
            service.ask(user, {'url': url, 'join': True})
            service.leave(user, bot_id)
            return 'asked'
        except service.MeetingBotRefused as e:
            return e.code
    results = together(app, *[ask_and_take_back] * 4)
    assert results.count('asked') == 1 and set(results) <= {'asked', 'bot_request_limit', 'bot_request_waiting'}
    with app.app_context():
        assert MeetingBotRequest.query.filter_by(bot_id=bot_id, user_id=nag).one().questions == 2


def test_the_calendar_does_not_ask_again_for_a_user_who_took_it_back(fake, people, passes):
    url, stranger, organizer = meet_url(), people(), people()
    first = _send(stranger, url)
    _send(organizer, url, join=True)
    _leave(organizer, first)
    passes.add(organizer, url)
    passes(0)
    passes(1)
    assert _row(organizer) == ('sent', 'request_withdrawn', first)
    assert _list(stranger)[0]['people'] == []
