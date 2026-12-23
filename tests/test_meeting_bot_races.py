"""One bot per meeting while users act at the same time.

Each caller is a thread with a session and a database connection of its own,
which is all that the processes of a server have in common too; one test
starts real processes. The suite runs these on SQLite and on PostgreSQL.
Where the order matters, one side is stopped inside its transaction.
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import CalendarMeeting, InternalShare, MeetingBot, MeetingBotRequest, ProcessingJob, Recording, User
from src.services.meeting_bots import delivery, service
from src.services.meeting_bots.base import BotStatus, ProviderError
from src.services.meeting_bots.platforms import meeting_identity
from tests.shared_bot_fixtures import fake, meeting_audio, people  # noqa: F401
from tests.shared_bot_support import Behind, meet_url, post_bot, together

ROUNDS = 6


def _ask(uid, url, **data):
    """ask() as the user, outside a request: (bot id, joined) or the code of the refusal."""
    try:
        bot, joined = service.ask(db.session.get(User, uid), {'url': url, **data})
        return bot.id, joined
    except service.MeetingBotRefused as e:
        return e.code


def _leave(uid, bot_id):
    try:
        return service.leave(db.session.get(User, uid), bot_id).released_at is not None
    except service.MeetingBotRefused as e:
        return e.code


def _bots(url):
    from src.services.meeting_bots.meeting_key import meeting_key
    db.session.expire_all()
    return MeetingBot.query.filter_by(meeting_hash=meeting_key(url)).order_by(MeetingBot.id).all()


def _in_meeting(fake, uid, url):
    """A bot of uid that records; its id."""
    with app.app_context():
        bot_id, joined = _ask(uid, url)
        assert not joined
        bot = db.session.get(MeetingBot, bot_id)
        fake.bots[bot.provider_handle]['state'] = 'recording'
        bot.state, bot.recording_started_at = 'recording', datetime.utcnow()
        db.session.commit()
        return bot_id


# --- Two users ask at the same time ------------------------------------------------

@pytest.fixture(params=['serialized', 'unique key alone'])
def serialized(request, monkeypatch):
    """The second case leaves only the unique meeting_key, as between two
    versions of Speakr during an update."""
    if request.param != 'serialized':
        monkeypatch.setattr(service, '_one_at_a_time', lambda: db.session.expire_all())


def test_of_users_who_ask_at_once_one_sends_the_bot(fake, people, serialized):
    fake.dedup = False
    for _ in range(ROUNDS):
        url, uids = meet_url(), [people() for _ in range(4)]
        before = len(fake.bots)
        results = together(app, *[lambda uid=uid: _ask(uid, url) for uid in uids])
        assert results.count('bot_in_meeting') == 3, results
        assert len(fake.bots) - before == 1
        with app.app_context():
            assert len(_bots(url)) == 1


def test_users_who_ask_at_once_and_join_share_one_bot(fake, people, serialized):
    fake.dedup = False
    for _ in range(ROUNDS):
        url, uids = meet_url(), [people() for _ in range(4)]
        before = len(fake.bots)
        results = together(app, *[lambda uid=uid: _ask(uid, url, join=True) for uid in uids])
        assert len({bot_id for bot_id, _ in results}) == 1, results
        assert sorted(joined for _, joined in results) == [False, True, True, True]
        assert len(fake.bots) - before == 1
        with app.app_context():
            assert {r.user_id for r in delivery.requests_of(results[0][0])} == set(uids)


def test_one_user_who_asks_twice_at_once_has_one_request(fake, people):
    for _ in range(ROUNDS):
        url, uid = meet_url(), people()
        results = together(app, *[lambda: _ask(uid, url, join=True) for _ in range(3)])
        assert results.count('bot_already_sent') == 2, results
        with app.app_context():
            assert MeetingBotRequest.query.filter_by(user_id=uid).count() == 1


def test_the_limits_hold_for_requests_at_the_same_time(fake, people, monkeypatch):
    with app.app_context():
        active = MeetingBot.query.filter(MeetingBot.state.in_(service.ACTIVE_STATES)).count()
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', str(active + 2))
    results = together(app, *[lambda uid=people(), url=meet_url(): _ask(uid, url) for _ in range(5)])
    assert results.count('limit_instance') == 3, results
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '50')
    uid = people()
    results = together(app, *[lambda url=meet_url(): _ask(uid, url) for _ in range(4)])
    assert results.count('limit_user') == 3, results


CHILD = '''
import json, os, sys, time
sys.path.insert(0, {root!r})
from src.app import app, db
from src.models import User
from src.services.meeting_bots import service
from tests.shared_bot_support import FakeService
service.get_adapter = lambda: fake
fake = FakeService()
fake.dedup = False
with app.app_context():
    user = db.session.get(User, {uid})
    print('ready', flush=True)
    sys.stdin.readline()
    try:
        bot, joined = service.ask(user, {{'url': {url!r}, 'join': True}})
        print('RESULT ' + json.dumps([bot.id, joined, len(fake.bots)]), flush=True)
    except service.MeetingBotRefused as e:
        print('RESULT ' + json.dumps([e.code, None, len(fake.bots)]), flush=True)
'''


def test_processes_that_ask_at_once_send_one_bot(fake, people, tmp_path):
    url, uids = meet_url(), [people() for _ in range(3)]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, SQLALCHEMY_DATABASE_URI=app.config['SQLALCHEMY_DATABASE_URI'],
               SECRET_KEY=str(app.config['SECRET_KEY']))
    children = []
    for uid in uids:
        script = tmp_path / f'child{uid}.py'
        script.write_text(CHILD.format(root=root, uid=uid, url=url))
        children.append(subprocess.Popen([sys.executable, str(script)], cwd=root, env=env, text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
    for child in children:
        for line in child.stdout:
            if line.strip() == 'ready':
                break
    for child in children:
        child.stdin.write('\n')
        child.stdin.flush()
    results = []
    for child in children:
        out, _ = child.communicate(timeout=90)
        results.append(json.loads(next(line for line in out.splitlines() if line.startswith('RESULT'))[7:]))
    assert len({bot_id for bot_id, _, _ in results}) == 1, results
    assert sorted(joined for _, joined, _ in results) == [False, True, True]
    assert sum(sent for _, _, sent in results) == 1


# --- While the provider has not answered ----------------------------------------------

def test_a_user_joins_while_the_provider_call_runs(fake, people):
    url, first, second = meet_url(), people(), people()
    fake.hold.clear()
    call = Behind(app, lambda: _ask(first, url))
    assert fake.entered.wait(10)
    with app.app_context():
        assert _ask(second, url) == 'bot_in_meeting'
        bot_id, joined = _ask(second, url, join=True)
        assert joined and db.session.get(MeetingBot, bot_id).provider_handle is None
    fake.hold.set()
    assert call.wait() == (bot_id, False)
    with app.app_context():
        assert len(fake.bots) == 1 and [r.user_id for r in delivery.requests_of(bot_id)] == [first, second]


def test_a_failed_call_leaves_the_meeting_free(fake, people):
    url, first, second = meet_url(), people(), people()
    fake.error = ProviderError('down', status=500)
    with app.app_context():
        assert _ask(first, url) == 'provider_error'
        assert _bots(url) == [] and MeetingBotRequest.query.filter_by(user_id=first).count() == 0
        fake.error = None
        assert _ask(second, url)[1] is False


def test_a_failed_call_fails_the_bot_for_those_who_joined(fake, people):
    url, first, second = meet_url(), people(), people()
    fake.hold.clear()
    call = Behind(app, lambda: _ask(first, url))
    assert fake.entered.wait(10)
    with app.app_context():
        bot_id, _ = _ask(second, url, join=True)
    fake.error = ProviderError('down', status=500)
    fake.hold.set()
    assert call.wait() == 'provider_error'
    fake.error = None
    with app.app_context():
        assert service.bots_for(db.session.get(User, first)) == []
        request, = service.bots_for(db.session.get(User, second))
        assert (request.state, request.failure_reason) == ('failed', 'provider_error')
        assert db.session.get(MeetingBot, bot_id).user_id == second
        # The meeting is free again
        assert _ask(first, url)[1] is False


def test_everybody_leaves_while_the_provider_call_runs(fake, people):
    url, first = meet_url(), people()
    fake.hold.clear()
    call = Behind(app, lambda: _ask(first, url))
    assert fake.entered.wait(10)
    with app.app_context():
        bot, = _bots(url)
        assert _leave(first, bot.id) is True
        assert fake.left == []
        assert _ask(people(), url, join=True) == 'bot_leaving'
    fake.hold.set()
    call.wait()
    # The bot is told to leave as soon as the provider has named it
    assert fake.left == list(fake.bots)


def _abandoned(uid, url, minutes):
    """The row of a process that ended during its call to the provider."""
    from src.services.meeting_bots.meeting_key import meeting_key
    key = meeting_key(url)
    then = datetime.utcnow() - timedelta(minutes=minutes)
    bot = MeetingBot(user_id=uid, provider='attendee', platform='google_meet', meeting_url=url, meeting_key=key,
                     meeting_hash=key, bot_name='Speakr recorder', state='joining', started_at=then, created_at=then)
    bot.requests.append(MeetingBotRequest(user_id=uid, created_at=then))
    db.session.add(bot)
    db.session.commit()
    return bot


def test_a_claim_without_an_answer_ends(fake, people):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        bot_id = _abandoned(first, url, minutes=1).id
        # The answer can still come
        service.settle_claims(fake)
        assert _bots(url)[0].state == 'joining' and _ask(second, url) == 'bot_in_meeting'
        bot = db.session.get(MeetingBot, bot_id)
        bot.created_at = datetime.utcnow() - timedelta(minutes=3)
        db.session.commit()
        new_id, joined = _ask(second, url)
        assert not joined and new_id != bot_id and len(fake.bots) == 1
        ended = db.session.get(MeetingBot, bot_id)
        assert (ended.state, ended.meeting_key, ended.meeting_url) == ('failed', None, None)


def test_the_bot_of_a_lost_answer_is_found_and_no_second_one_is_sent(fake, people):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        bot = _abandoned(first, url, minutes=3)
        bot_id, lost = bot.id, fake.add(meeting_identity(url), service._request_id(bot))
        assert _ask(second, url, join=True) == (bot_id, True)
        assert len(fake.bots) == 1 and db.session.get(MeetingBot, bot_id).provider_handle == lost.handle


def test_a_claim_waits_while_the_provider_cannot_be_asked_but_not_for_ever(fake, people, monkeypatch):
    def down(*args, **kwargs):
        raise ProviderError('down')
    monkeypatch.setattr(fake, 'find_bot', down)
    url = meet_url()
    with app.app_context():
        bot = _abandoned(people(), url, minutes=5)
        service.settle_claims(fake)
        assert _bots(url)[0].state == 'joining'
        bot.created_at = datetime.utcnow() - timedelta(minutes=11)
        db.session.commit()
        service.settle_claims(fake)
        assert _bots(url)[0].state == 'failed'


def test_an_answer_after_the_end_of_the_claim_makes_that_bot_leave(fake, people):
    url, first, second = meet_url(), people(), people()
    fake.dedup = False
    fake.hold.clear()
    call = Behind(app, lambda: _ask(first, url))
    assert fake.entered.wait(10)
    with app.app_context():
        service.settle_claims(fake, now=datetime.utcnow() + timedelta(minutes=3))
        assert _bots(url)[0].state == 'failed'
        fake.hold.set()
        assert call.wait() == 'provider_error'
        late, = fake.bots
        assert fake.left == [late]
        bot_id, _ = _ask(second, url)
        assert db.session.get(MeetingBot, bot_id).provider_handle != late


def test_an_answer_that_was_already_looked_up_is_kept(fake, people, monkeypatch):
    """The poll finds the bot between the provider's answer and its storage."""
    url, uid = meet_url(), people()
    real = service._attach

    def slow(adapter, bot_id, created):
        monkeypatch.setattr(service, '_attach', real)
        service.settle_claims(fake, now=datetime.utcnow() + timedelta(minutes=3))
        return real(adapter, bot_id, created)

    monkeypatch.setattr(service, '_attach', slow)
    with app.app_context():
        _, joined = _ask(uid, url)
        assert not joined and fake.left == [] and _bots(url)[0].state == 'joining'


def test_a_timeout_looks_for_the_bot_before_it_is_given_up(fake, people, monkeypatch):
    real = fake.create_bot

    def answer_lost(*args, **kwargs):
        real(*args, **kwargs)
        raise ProviderError('could not be reached (ReadTimeout)')

    monkeypatch.setattr(fake, 'create_bot', answer_lost)
    url = meet_url()
    with app.app_context():
        _, joined = _ask(people(), url)
        assert not joined and _bots(url)[0].provider_handle in fake.bots


# --- Join against release ----------------------------------------------------------------

def test_join_against_the_release_of_the_last_user(fake, people):
    seen = set()
    for _ in range(ROUNDS * 2):
        url, first, second = meet_url(), people(), people()
        bot_id = _in_meeting(fake, first, url)
        fake.left.clear()
        released, joined = together(app, lambda: _leave(first, bot_id), lambda: _ask(second, url, join=True))
        assert released is True
        with app.app_context():
            state = db.session.get(MeetingBot, bot_id).state
            if joined == 'bot_leaving':
                assert state == 'leaving' and len(fake.left) == 1
            else:
                assert joined == (bot_id, True) and state == 'recording' and fake.left == []
            seen.add(joined == 'bot_leaving')
    assert seen


def test_a_release_waits_for_a_join_and_the_bot_stays(fake, people, monkeypatch):
    url, first, second = meet_url(), people(), people()
    bot_id = _in_meeting(fake, first, url)
    started = []
    real = service._check_user_limit

    def check(user, but=None):
        # The join holds the row of the bot here; the release starts now.
        real(user, but)
        started.append(Behind(app, lambda: _leave(first, bot_id)))
        assert started[0].running()

    monkeypatch.setattr(service, '_check_user_limit', check)
    with app.app_context():
        assert _ask(second, url, join=True) == (bot_id, True)
        assert started[0].wait() is True
        db.session.expire_all()
        assert db.session.get(MeetingBot, bot_id).state == 'recording' and fake.left == []


def test_nobody_joins_a_bot_that_is_being_told_to_leave(fake, people, monkeypatch):
    url, first, second = meet_url(), people(), people()
    bot_id = _in_meeting(fake, first, url)
    asked = []

    def leave(handle):
        with app.app_context():
            asked.append(_ask(second, url, join=True))

    monkeypatch.setattr(fake, 'leave', leave)
    with app.app_context():
        assert _leave(first, bot_id) is True
        assert asked == ['bot_leaving']
        assert MeetingBotRequest.query.filter_by(user_id=second).count() == 0


def test_when_the_last_two_leave_at_once_the_bot_is_told_once(fake, people):
    for _ in range(ROUNDS):
        url, first, second = meet_url(), people(), people()
        bot_id = _in_meeting(fake, first, url)
        with app.app_context():
            assert _ask(second, url, join=True) == (bot_id, True)
        fake.left.clear()
        assert together(app, lambda: _leave(first, bot_id), lambda: _leave(second, bot_id)) == [True, True]
        with app.app_context():
            assert db.session.get(MeetingBot, bot_id).state == 'leaving' and len(fake.left) == 1


def test_a_provider_that_refuses_the_leave_changes_nothing(fake, people):
    url, first = meet_url(), people()
    bot_id = _in_meeting(fake, first, url)
    with app.app_context():
        fake.error = ProviderError('down', status=500)
        assert _leave(first, bot_id) == 'provider_error'
        db.session.expire_all()
        bot = db.session.get(MeetingBot, bot_id)
        assert bot.state == 'recording' and bot.requests.one().released_at is None


def test_a_leave_that_the_provider_never_heard_of_is_repeated(fake, people):
    url, first = meet_url(), people()
    bot_id = _in_meeting(fake, first, url)
    with app.app_context():
        bot = db.session.get(MeetingBot, bot_id)
        bot.state = 'leaving'
        bot.requests.one().released_at = datetime.utcnow()
        db.session.commit()
        handle = bot.provider_handle
        service.poll_once()
        assert handle in fake.left


# --- Join against the end ----------------------------------------------------------------

def _end(fake, bot_id):
    bot = db.session.get(MeetingBot, bot_id)
    events = []
    service.apply_status(bot, BotStatus(state='processing', recording_ready=True), events)
    db.session.commit()
    service._send(bot, events)


def test_join_against_the_end_of_the_meeting(fake, people):
    for _ in range(ROUNDS * 2):
        url, first, second = meet_url(), people(), people()
        bot_id = _in_meeting(fake, first, url)
        _, joined = together(app, lambda: _end(fake, bot_id), lambda: _ask(second, url, join=True))
        assert joined == (bot_id, True)
        with app.app_context():
            bot = db.session.get(MeetingBot, bot_id)
            main = db.session.get(Recording, bot.recording_id)
            assert main.user_id == first
            assert Recording.query.filter(Recording.user_id.in_([first, second])).count() == 1
            assert InternalShare.query.filter_by(recording_id=main.id, shared_with_user_id=second).count() == 1
            assert {r.recording_id for r in delivery.requests_of(bot_id)} == {main.id}


def test_the_owner_is_not_changed_by_an_organizer_who_joins_later(fake, people):
    from src.services.meeting_bots.meeting_key import meeting_key
    url, first, second = meet_url(), people(), people()
    bot_id = _in_meeting(fake, first, url)
    with app.app_context():
        db.session.add(CalendarMeeting(user_id=second, event_id='e', series_key='s', start_at=datetime.utcnow(),
                                       is_organizer=True, meeting_key=meeting_key(url)))
        db.session.commit()
        _end(fake, bot_id)
        assert _ask(second, url, join=True) == (bot_id, True)
        main = db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id)
        assert main.user_id == first


def test_a_join_that_waits_for_the_decision_gets_a_share(fake, people, monkeypatch):
    """The join starts while the recordings are being created."""
    url, first, second = meet_url(), people(), people()
    bot_id = _in_meeting(fake, first, url)
    started = []
    real = delivery.decide

    def decide(bot):
        recordings = real(bot)
        db.session.flush()
        started.append(Behind(app, lambda: _ask(second, url, join=True)))
        assert started[0].running()
        return recordings

    monkeypatch.setattr(delivery, 'decide', decide)
    with app.app_context():
        _end(fake, bot_id)
        assert started[0].wait() == (bot_id, True)
        assert {r.delivery for r in delivery.requests_of(bot_id)} == {'owner', 'share'}


def test_the_end_reported_twice_at_once_creates_one_recording(fake, people):
    for _ in range(ROUNDS):
        url, first = meet_url(), people()
        bot_id = _in_meeting(fake, first, url)
        together(app, *[lambda: _end(fake, bot_id)] * 3)
        with app.app_context():
            assert Recording.query.filter_by(user_id=first).count() == 1
            recording_id = db.session.get(MeetingBot, bot_id).recording_id
            assert ProcessingJob.query.filter_by(recording_id=recording_id).count() == 1


def test_a_bot_that_everybody_left_is_not_joined_after_its_end(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _in_meeting(fake, first, url)
    with app.app_context():
        assert _leave(first, bot_id) is True
        fake.bots[db.session.get(MeetingBot, bot_id).provider_handle]['state'] = 'processing'
        _end(fake, bot_id)
        new_id, joined = _ask(second, url, join=True)
        assert not joined and new_id != bot_id
