"""Who gets the recording of a bot somebody else sent: only a user with the same
invitation, or one who was accepted. Most tests take the side of a user who should
get nothing: with only the link, only the number, a forged event or an old one."""

import json
import os
import sys
import uuid
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (
    AuditEvent, CalendarConnection, CalendarMeeting, InternalShare, MeetingBot, MeetingBotRequest, Notification,
    Recording, SharedRecordingState, User, Webhook, WebhookDelivery,
)
from src.services import audit
from src.services.meeting_bots import delivery, service
from src.services.meeting_bots.base import BotStatus
from src.services.meeting_calendar import microsoft, service as calendar
from tests.shared_bot_fixtures import fake, meeting_audio, people  # noqa: F401
from tests.shared_bot_support import invite, meet_url, post_bot
from tests.support import login_client

ZOOM = 'https://zoom.us/j/{number}?pwd=S2VjcmV0'


@pytest.fixture(autouse=True)
def no_notices_left():
    yield
    with app.app_context():
        Notification.query.filter(Notification.kind.like('meeting_bot.%')).delete(synchronize_session=False)
        db.session.commit()


def _send(uid, url, **body):
    """Send a bot as uid, whose calendar has nothing."""
    answer = post_bot(app, uid, url, invited=False, **body)
    assert answer.status_code == 201, answer.get_json()
    return answer.get_json()['bot']['id']


def _try(uid, url, **body):
    return post_bot(app, uid, url, invited=False, **body)


def _asks(uid, url, **body):
    """uid asks for the recording; the bot as uid sees it."""
    answer = _try(uid, url, join=True, **body)
    assert answer.status_code == 201, answer.get_json()
    assert answer.get_json()['joined'] is False and answer.get_json()['bot']['state'] == 'asked'
    return answer.get_json()['bot']


def _list(uid):
    return login_client(app, uid).get('/api/meeting-bots').get_json()['bots']


def _person(uid):
    with app.app_context():
        return db.session.get(User, uid).name


def _question(uid, bot_id, asker):
    """The id of the question of asker, as uid finds it."""
    bot = next(b for b in _list(uid) if b['id'] == bot_id)
    return next(p['request_id'] for p in bot['people'] if p['name'] == _person(asker) and p['status'] == 'asked')


def _answer(uid, bot_id, request_id, accept=True):
    return login_client(app, uid).post(f'/api/meeting-bots/{bot_id}/answer',
                                       json={'request_id': request_id, 'accept': accept})


def _report(bot_id, state, **fields):
    with app.app_context():
        bot = db.session.get(MeetingBot, bot_id)
        events = []
        service.apply_status(bot, BotStatus(state=state, **fields), events)
        db.session.commit()
        service._send(bot, events)


def _end(bot_id):
    _report(bot_id, 'recording')
    _report(bot_id, 'processing', recording_ready=True)


def _fetch(bot_id):
    """The audio arrives for every recording that waits for it."""
    with app.app_context():
        for recording_id in {r.recording_id for r in delivery.requests_of(bot_id) if r.recording_id}:
            service.run_fetch(db.session.get(Recording, recording_id), {'meeting_bot_id': bot_id})
        db.session.expire_all()
        service.poll_once()


def _main(bot_id):
    with app.app_context():
        return db.session.get(MeetingBot, bot_id).recording_id


def _gets_nothing(uid, bot_id):
    """uid has no recording, no share and no way to the recording of the bot."""
    with app.app_context():
        assert Recording.query.filter_by(user_id=uid).count() == 0
        assert InternalShare.query.filter_by(shared_with_user_id=uid).count() == 0
        recording_id = db.session.get(MeetingBot, bot_id).recording_id
    if recording_id is not None:
        assert login_client(app, uid).get(f'/api/recordings/{recording_id}').status_code == 404


def _notices(uid):
    return [(n['message_key'], n['params'].get('name')) for n in
            login_client(app, uid).get('/api/notifications').get_json()['notifications']
            if n['message_key'].startswith('notifications.meetingBot')]


def _audited(uid):
    with app.app_context():
        audit.flush()
        return [e.event for e in AuditEvent.query.filter(
            AuditEvent.target_user_id == uid, AuditEvent.event.like('meeting_bot.%')).order_by(AuditEvent.id)]


# --- Rule 1: the same invitation joins, the link does not ------------------------------

def test_the_same_invitation_joins_without_a_question(fake, people):
    url, first, second = meet_url(), people(), people()
    invite(app, url, first, second)
    bot_id = _send(first, url)
    offered = _try(second, url)
    assert offered.status_code == 409 and offered.get_json()['code'] == 'bot_in_meeting'
    joined = _try(second, url, join=True).get_json()
    assert joined['joined'] is True and joined['bot']['state'] == 'joining'
    _end(bot_id)
    assert login_client(app, second).get(f'/api/recordings/{_main(bot_id)}').status_code == 200


@pytest.mark.parametrize('sender_is_invited', [False, True])
@pytest.mark.parametrize('link', ['meet', 'zoom number'])
def test_a_user_with_only_the_link_gets_nothing(fake, people, link, sender_is_invited):
    number = str(uuid.uuid4().int)[:10]
    url = meet_url() if link == 'meet' else ZOOM.format(number=number)
    known = url if link == 'meet' else f'https://zoom.us/j/{number}'
    sender, other = people(), people()
    if sender_is_invited:
        invite(app, url, sender)
    bot_id = _send(sender, url, title='Secret plans')
    first = _try(other, known)
    assert first.status_code == 409 and first.get_json()['code'] == 'bot_ask_first'
    assert set(first.get_json()) == {'code', 'error'}
    asked = _asks(other, known, title='My title')
    assert asked['title'] == 'My title' and asked['bot_name'] is None and asked['people'] == []
    for step in (lambda: None, lambda: _report(bot_id, 'recording'), lambda: _end(bot_id), lambda: _fetch(bot_id)):
        step()
        seen, = _list(other)
        # Nothing changes for the user who asks: not even that the meeting has ended
        assert seen == asked
        assert 'Secret' not in json.dumps(seen) and _person(sender) not in json.dumps(seen)
        _gets_nothing(other, bot_id)


@pytest.mark.parametrize('minutes', [1, 30])
def test_the_link_gives_nothing_after_the_end(fake, people, minutes):
    """The old rule let everybody with the link in for ten minutes."""
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url)
    _end(bot_id)
    _fetch(bot_id)
    with app.app_context():
        db.session.get(MeetingBot, bot_id).ended_at = datetime.utcnow() - timedelta(minutes=minutes)
        db.session.commit()
    next(iter(fake.bots.values()))['state'] = 'done'
    answer = _try(other, url, join=True).get_json()
    if minutes == 1:
        assert answer['bot']['id'] == bot_id and answer['bot']['state'] == 'asked'
    else:
        # A bot of their own, for whoever is in the meeting now
        assert answer['bot']['id'] != bot_id and answer['joined'] is False
    _gets_nothing(other, bot_id)


def test_an_event_a_user_made_with_the_link_proves_nothing(fake, people):
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender)
    invite(app, url, other, organizer=other, invitation='made by the user')
    bot_id = _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'
    _asks(other, url)
    _end(bot_id)
    _gets_nothing(other, bot_id)
    with app.app_context():
        assert db.session.get(Recording, _main(bot_id)).user_id == sender


def test_an_unasked_invitation_does_not_open_the_recording(fake, people):
    """Anyone can send the sender of the bot an invitation with the link of the
    meeting, and has the same event in the own calendar."""
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender, invitation='from the other user', accepted=False)
    invite(app, url, other, organizer=other, invitation='from the other user')
    bot_id = _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'
    # Also not when it was accepted next to the real one: there is no telling which is real
    url = meet_url()
    invite(app, url, sender)
    invite(app, url, sender, other, invitation='from the other user')
    login_client(app, sender).post(f'/api/meeting-bots/{bot_id}/leave')
    _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'


def test_an_old_occurrence_of_a_series_proves_nothing(fake, people):
    """The link of a series stays the same, and a user who was in it last week keeps it."""
    url, sender, other = meet_url(), people(), people()
    last_week = datetime.utcnow() - timedelta(days=6)
    old = {'invitation': 'uid|last week', 'start_at': last_week, 'end_at': last_week + timedelta(hours=1)}
    invite(app, url, sender, **old)
    invite(app, url, other, **old)
    invite(app, url, sender, invitation='uid|today')
    bot_id = _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'
    # Neither does the old event when the sender has no other one
    login_client(app, sender).post(f'/api/meeting-bots/{bot_id}/leave')
    url = meet_url()
    invite(app, url, sender, other, **old)
    _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'


@pytest.mark.parametrize('gone', [{'state': 'cancelled'}, {'last_seen_at': datetime.utcnow() - timedelta(hours=3)}])
def test_a_user_who_was_uninvited_asks(fake, people, gone):
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender)
    invite(app, url, other, **gone)
    _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'


def test_the_same_invitation_with_the_link_of_another_meeting_proves_nothing(fake, people):
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender, invitation='shared')
    invite(app, meet_url(), other, invitation='shared')
    _send(sender, url)
    assert _try(other, url).get_json()['code'] == 'bot_ask_first'


def test_a_user_who_waits_opens_the_door_to_nobody(fake, people):
    url, sender, other, friend = meet_url(), people(), people(), people()
    bot_id = _send(sender, url)
    invite(app, url, other, friend, invitation='of the other user')
    _asks(other, url)
    assert _try(friend, url).get_json()['code'] == 'bot_ask_first'
    # Also once accepted: the sender accepted that user, not the user's invitation
    assert _answer(sender, bot_id, _question(sender, bot_id, other)).status_code == 200
    assert _try(friend, url).get_json()['code'] == 'bot_ask_first'
    asked = _try(friend, url, join=True).get_json()
    assert asked['joined'] is False and asked['bot']['state'] == 'asked'


def test_a_question_becomes_a_join_when_the_invitation_arrives(fake, people):
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender)
    bot_id = _send(sender, url)
    _asks(other, url)
    again = _try(other, url, join=True)
    assert again.status_code == 409 and again.get_json()['code'] == 'bot_request_waiting'
    invite(app, url, other)
    assert _try(other, url, join=True).get_json()['joined'] is True
    assert [p['status'] for p in _list(sender)[0]['people']] == ['accepted'] and bot_id


# --- Rule 2: the question and the answer -------------------------------------------------

def test_accept_before_the_end_joins_and_decline_is_final(fake, people):
    url, sender, one, two = meet_url(), people(), people(), people()
    bot_id = _send(sender, url)
    _asks(one, url, title='Title of one')
    _asks(two, url)
    assert sorted(_notices(sender)) == sorted(('notifications.meetingBotAsked', _person(uid)) for uid in (one, two))
    accepted = _answer(sender, bot_id, _question(sender, bot_id, one))
    assert accepted.status_code == 200
    declined = _answer(sender, bot_id, _question(sender, bot_id, two), accept=False)
    assert {p['name']: p['status'] for p in declined.get_json()['bot']['people']} == \
        {_person(one): 'accepted', _person(two): 'declined'}
    assert _notices(sender) == []
    assert _notices(one) == [('notifications.meetingBotAccepted', None)]
    assert _notices(two) == [('notifications.meetingBotDeclined', None)]
    assert _list(one)[0]['state'] == 'joining' and _list(one)[0]['title'] == 'Title of one'
    assert _list(two)[0]['state'] == 'declined'
    again = _try(two, url, join=True)
    assert again.status_code == 409 and again.get_json()['code'] == 'bot_request_declined'
    # A declined user cannot withdraw and ask anew
    assert login_client(app, two).post(f'/api/meeting-bots/{bot_id}/leave').get_json()['bot']['state'] == 'declined'
    _end(bot_id)
    assert login_client(app, one).get(f'/api/recordings/{_main(bot_id)}').status_code == 200
    _gets_nothing(two, bot_id)
    assert _audited(one) == ['meeting_bot.asked', 'meeting_bot.accepted']
    assert _audited(two) == ['meeting_bot.asked', 'meeting_bot.declined']


@pytest.mark.parametrize('shared', [True, False])
@pytest.mark.parametrize('stored', [True, False])
def test_accept_after_the_end_gives_the_recording(fake, people, monkeypatch, shared, stored):
    monkeypatch.setenv('MEETING_BOT_SHARED_RECORDING', str(shared).lower())
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url)
    asked = _asks(other, url, title='Mine')
    _end(bot_id)
    if stored:
        _fetch(bot_id)
        assert _list(sender)[0]['state'] == 'done'
    assert _list(other) == [asked]
    assert _answer(sender, bot_id, _question(sender, bot_id, other)).status_code == 200
    _fetch(bot_id)
    mine, = _list(other)
    assert mine['state'] == 'done' and mine['shared'] is shared
    assert _list(sender)[0]['state'] == 'done' and _list(sender)[0]['recording_id'] == _main(bot_id)
    assert (mine['recording_id'] == _main(bot_id)) is shared
    assert login_client(app, other).get(f"/api/recordings/{mine['recording_id']}").status_code == 200
    with app.app_context():
        assert db.session.get(MeetingBot, bot_id).state == 'done'
        assert Recording.query.filter_by(user_id=other).count() == (0 if shared else 1)
        assert db.session.get(Recording, mine['recording_id']).audio_path


def test_who_asks_does_not_hold_the_bot_and_can_withdraw(fake, people):
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url)
    with app.app_context():
        db.session.add(Webhook(user_id=other, name='h', url='https://hooks.example.test/in',
                               events=json.dumps(['meeting_bot.started', 'meeting_bot.recording', 'meeting_bot.ended'])))
        db.session.commit()
    _asks(other, url)
    assert _list(sender)[0]['held_by_others'] is False
    assert login_client(app, other).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'x'}).status_code == 404
    _report(bot_id, 'recording')
    with app.app_context():
        assert WebhookDelivery.query.join(Webhook).filter(Webhook.user_id == other).count() == 0
        # The limit per user is not used up by a question
        service._check_user_limit(db.session.get(User, other))
    assert login_client(app, sender).post(f'/api/meeting-bots/{bot_id}/leave').get_json()['bot']['state'] == 'leaving'
    question = _question(sender, bot_id, other)
    assert _notices(sender)
    assert login_client(app, other).post(f'/api/meeting-bots/{bot_id}/leave').get_json() == {'bot': None}
    assert _list(other) == [] and _list(sender)[0]['people'] == [] and _notices(sender) == []
    late = _answer(sender, bot_id, question)
    assert late.status_code == 409 and late.get_json()['code'] == 'bot_request_answered'
    assert _audited(other) == ['meeting_bot.asked', 'meeting_bot.withdrawn']


def test_nobody_but_the_one_who_answers_can_answer(fake, people):
    url, sender, joined, other, stranger = meet_url(), people(), people(), people(), people(is_admin=True)
    invite(app, url, sender, joined)
    bot_id = _send(sender, url)
    assert _try(joined, url, join=True).get_json()['joined'] is True
    _asks(other, url)
    question = _question(sender, bot_id, other)
    # The user who asks, a user without a part in it (an administrator), and one who joined
    assert _answer(other, bot_id, question).status_code == 404
    assert _answer(stranger, bot_id, question).status_code == 404
    assert _answer(joined, bot_id, question).status_code == 409
    assert _list(joined)[0]['people'] == [] and _list(joined)[0]['can_answer'] is False and _notices(joined) == []
    # A question is answered only through its own bot
    elsewhere = _send(other, meet_url())
    assert _answer(other, elsewhere, question).status_code == 409
    for bad in ({'request_id': question}, {'request_id': question, 'accept': 'yes'}):
        refused = login_client(app, sender).post(f'/api/meeting-bots/{bot_id}/answer', json=bad)
        assert refused.status_code == 400
    assert _list(other)[-1]['state'] == 'asked'
    _gets_nothing(other, bot_id)


def test_when_the_sender_has_left_those_who_still_hold_the_bot_answer_too(fake, people):
    url, sender, joined, gone, other = meet_url(), people(), people(), people(), people()
    invite(app, url, sender, joined, gone)
    bot_id = _send(sender, url)
    for uid in (joined, gone):
        assert _try(uid, url, join=True).get_json()['joined'] is True
    _asks(other, url)
    for uid in (sender, gone):
        login_client(app, uid).post(f'/api/meeting-bots/{bot_id}/leave')
    # Only the question is shown, not who else is there
    assert [(p['name'], p['status']) for p in _list(joined)[0]['people']] == [(_person(other), 'asked')]
    assert _notices(joined) == [('notifications.meetingBotAsked', _person(other))]
    assert _list(gone)[0]['people'] == [] and _list(sender)[0]['can_answer'] is True
    assert _answer(joined, bot_id, _question(joined, bot_id, other)).status_code == 200
    assert _notices(joined) == [] and _list(joined)[0]['people'] == []


def test_a_question_survives_the_account_of_the_sender(fake, people):
    url, sender, joined, other = meet_url(), people(), people(), people()
    invite(app, url, sender, joined)
    bot_id = _send(sender, url)
    _try(joined, url, join=True)
    _asks(other, url)
    admin = people(is_admin=True)
    assert login_client(app, admin).delete(f'/admin/users/{sender}').status_code == 200
    assert _notices(joined) == [('notifications.meetingBotAsked', _person(other))]
    assert _answer(joined, bot_id, _question(joined, bot_id, other)).status_code == 200


def test_after_the_end_the_owner_of_the_recording_answers(fake, people):
    url, sender, organizer, other = meet_url(), people(), people(), people()
    invite(app, url, sender, organizer, organizer=organizer)
    bot_id = _send(sender, url)
    assert _try(organizer, url, join=True).get_json()['joined'] is True
    _asks(other, url)
    question = _question(sender, bot_id, other)
    _end(bot_id)
    assert _answer(sender, bot_id, question).status_code == 409
    # Both see who is there; the owner answers
    assert _list(sender)[0]['can_answer'] is False and len(_list(sender)[0]['people']) == 2
    assert _list(organizer)[0]['can_answer'] is True and len(_list(organizer)[0]['people']) == 2
    assert _notices(sender) == [] and len(_notices(organizer)) == 1
    assert _answer(organizer, bot_id, question).status_code == 200


@pytest.mark.parametrize('ending', ['failed', 'deleted'])
def test_a_question_without_a_recording_ends(fake, people, ending):
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url)
    _asks(other, url)
    question = _question(sender, bot_id, other)
    assert _notices(sender)
    if ending == 'failed':
        _report(bot_id, 'failed', failure_reason='not_admitted')
    else:
        _end(bot_id)
        assert login_client(app, sender).delete(f'/recording/{_main(bot_id)}').status_code == 200
    assert _list(other)[0]['state'] == 'unanswered' and _list(other)[0]['failure_reason'] is None
    assert _notices(sender) == [] and _list(sender)[0]['can_answer'] is False
    assert _answer(sender, bot_id, question).status_code == 409
    _gets_nothing(other, bot_id)


def test_a_question_ends_with_the_row_of_the_bot(fake, people):
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url)
    _asks(other, url)
    _end(bot_id)
    _fetch(bot_id)
    assert _notices(sender)
    with app.app_context():
        db.session.get(MeetingBot, bot_id).ended_at = datetime.utcnow() - timedelta(days=8)
        db.session.commit()
        service.purge()
        assert MeetingBotRequest.query.filter_by(bot_id=bot_id).count() == 0
    assert _list(other) == [] and _notices(sender) == []


def test_the_answer_moves_neither_the_recording_nor_the_notes_of_others(fake, people):
    """A user who calls the own event the meeting does not get to own the recording."""
    url, sender, other = meet_url(), people(), people()
    bot_id = _send(sender, url, title='Board')
    invite(app, url, other, organizer=other, invitation='made by the user')
    _asks(other, url, title='Mine now')
    assert _answer(sender, bot_id, _question(sender, bot_id, other)).status_code == 200
    assert login_client(app, other).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'own'}).status_code == 200
    _end(bot_id)
    _fetch(bot_id)
    with app.app_context():
        recording = db.session.get(Recording, _main(bot_id))
        assert (recording.user_id, recording.title, recording.notes) == (sender, 'Board', None) or not recording.notes
        assert recording.user_id == sender
        share = InternalShare.query.filter_by(recording_id=recording.id).one()
        assert (share.shared_with_user_id, share.can_reshare) == (other, False)
        assert SharedRecordingState.query.filter_by(user_id=other).one().personal_notes == 'own'


# --- Rule 3: the organizer ------------------------------------------------------------------

def _graph(uid='UID-1', join=None, url_field=None, location='', body='', **fields):
    return {'id': uuid.uuid4().hex, 'iCalUId': uid, 'subject': 's', 'isOrganizer': True,
            'start': {'dateTime': '2026-12-24T10:00:00', 'timeZone': 'UTC'},
            'end': {'dateTime': '2026-12-24T11:00:00', 'timeZone': 'UTC'},
            'organizer': {'emailAddress': {'address': 'Me@Example.test'}},
            'onlineMeeting': {'joinUrl': join} if join else None, 'onlineMeetingUrl': url_field,
            'location': {'displayName': location}, 'body': {'content': body}, **fields}


def _identified(event):
    row = CalendarMeeting()
    parsed = microsoft.parse_event(event)
    with app.app_context():
        calendar._identify(row, parsed, calendar._meeting_link(parsed)[0])
    return row


def test_only_the_own_online_meeting_makes_a_host(fake):
    url, other = meet_url(), meet_url()
    assert _identified(_graph(join=url)).hosts_meeting is True
    assert _identified(_graph(url_field=url)).hosts_meeting is True
    assert _identified(_graph(location=url)).hosts_meeting is False
    assert _identified(_graph(body=f'Join: {url}')).hosts_meeting is False
    # The online meeting is not one Speakr can join, and the text names one it can
    assert _identified(_graph(join='https://calls.example.test/1', body=url)).hosts_meeting is False
    assert _identified(_graph(join=url, isOrganizer=False)).hosts_meeting is False
    assert _identified(_graph(join=other)).meeting_key != _identified(_graph(join=url)).meeting_key


def test_the_invitation_is_a_keyed_hash_and_differs_per_occurrence(fake):
    url = meet_url()
    single = _identified(_graph(join=url))
    assert len(single.invitation_hash) == 64 and 'UID-1' not in single.invitation_hash
    assert single.invitation_hash == _identified(_graph(join=url)).invitation_hash
    days = {_identified(_graph(join=url, originalStart=f'2026-12-{day}T10:00:00Z')).invitation_hash for day in (24, 25)}
    assert len(days | {single.invitation_hash}) == 3
    assert _identified(_graph(uid=None, join=url)).invitation_hash is None
    assert single.organizer_hash == _identified(_graph(
        join=url, organizer={'emailAddress': {'address': 'me@example.test'}})).organizer_hash


def test_a_copied_invitation_does_not_make_its_user_the_owner(fake, people):
    """Whoever knows the id of the invitation can import an event with it, and
    call the own mailbox the organizer. The calendar of the sender does not."""
    url, sender, other = meet_url(), people(), people()
    invite(app, url, sender, invitation='known')
    invite(app, url, other, organizer=other, invitation='known')
    bot_id = _send(sender, url)
    assert _try(other, url, join=True).get_json()['joined'] is True
    _end(bot_id)
    with app.app_context():
        assert db.session.get(Recording, _main(bot_id)).user_id == sender


# --- Rule 4: who sees whom --------------------------------------------------------------------

def test_only_the_sender_and_the_owner_see_the_others(fake, people):
    url, sender, joined, asked = meet_url(), people(), people(), people()
    invite(app, url, sender, joined)
    bot_id = _send(sender, url)
    _try(joined, url, join=True)
    _asks(asked, url)
    people_seen = _list(sender)[0]['people']
    assert [(p['name'], p['status']) for p in people_seen] == \
        [(_person(joined), 'accepted'), (_person(asked), 'asked')]
    assert all(set(p) == {'request_id', 'name', 'status'} for p in people_seen)
    for uid in (joined, asked):
        text = json.dumps(_list(uid))
        assert not [name for name in map(_person, {sender, joined, asked} - {uid}) if name in text]
    assert '@' not in json.dumps(_list(sender)) and bot_id


# --- The calendar ---------------------------------------------------------------------------------

def _calendar_asks(uid, url):
    """A calendar pass for uid, whose own event has the link."""
    with app.app_context():
        now = datetime.utcnow()
        db.session.add(CalendarConnection(user_id=uid, mode='all', status='connected'))
        row = CalendarMeeting(user_id=uid, event_id=uuid.uuid4().hex, series_key='s', platform='google_meet',
                              start_at=now, end_at=now + timedelta(hours=1), accepted=True, state='scheduled',
                              last_seen_at=now, invitation_hash=f'of user {uid}',
                              meeting_key=service.meeting_key(url))
        db.session.add(row)
        db.session.commit()
        calendar._send_due(CalendarConnection.query.filter_by(user_id=uid).one(), db.session.get(User, uid),
                           {row.event_id: url}, now)


def _settled(uid, now=None):
    with app.app_context():
        calendar.settle_sent(uid, now)
        db.session.commit()
        row = CalendarMeeting.query.filter_by(user_id=uid).one()
        return row.state, row.reason


def test_a_calendar_with_only_the_link_asks(fake, people):
    url, sender = meet_url(), people()
    bot_id = _send(sender, url)
    for accept, expected in ((True, ('sent', None)), (False, ('sent', 'request_declined'))):
        other = people()
        _calendar_asks(other, url)
        assert _settled(other) == ('sent', 'request_waiting')
        _gets_nothing(other, bot_id)
        assert _answer(sender, bot_id, _question(sender, bot_id, other), accept).status_code == 200
        assert _settled(other) == expected
    other = people()
    _calendar_asks(other, url)
    _report(bot_id, 'failed')
    # Tried again while there is time, and given up afterwards
    late = datetime.utcnow() + timedelta(minutes=16)
    assert _settled(other, late) == ('missed', 'request_unanswered')


# --- Refused bots in the audit log ------------------------------------------------------------------

def _refused(uid):
    audit.flush()
    return [(e.outcome, e.details, e.actor_kind) for e in AuditEvent.query.filter_by(
        event='meeting_bot.refused', target_user_id=uid).order_by(AuditEvent.id)]


def test_a_refused_bot_is_one_row_for_each_meeting_and_reason(fake, people, monkeypatch):
    uid, url, other = people(), ZOOM.format(number=str(uuid.uuid4().int)[:10]), meet_url()
    _send(uid, meet_url())
    for _ in range(3):
        assert _try(uid, url, title='Secret plans').status_code == 429
    start = datetime.utcnow().replace(microsecond=0)
    with app.app_context():
        user = db.session.get(User, uid)
        for minute in range(4):
            monkeypatch.setattr(audit, '_seen', {})  # another process each time
            for data in ({'url': url, 'title': 'Secret plans'}, {'url': other}):
                with pytest.raises(service.MeetingBotRefused):
                    service.create(user, data, origin='calendar', occurrence=start)
        with pytest.raises(service.MeetingBotRefused):
            service.create(user, {'url': url}, origin='calendar', occurrence=start + timedelta(days=1))
        rows = _refused(uid)
        assert [r[1]['origin'] for r in rows] == ['web', 'calendar', 'calendar', 'calendar']
        assert {r[0] for r in rows} == {'denied'} and rows[0][2] == 'session' and rows[1][2] == 'system'
        assert rows[0][1] == {'reason': 'limit_user', 'origin': 'web', 'platform': 'zoom'}
        audit_rows = AuditEvent.query.filter_by(event='meeting_bot.refused', target_user_id=uid).all()
        text = ' '.join(str(getattr(e, c.name)) for e in audit_rows for c in AuditEvent.__table__.columns)
        assert 'Secret' not in text and 'zoom.us' not in text and 'S2VjcmV0' not in text


def test_every_reason_is_recorded_and_others_are_not(fake, people, monkeypatch):
    from src.services import budget
    from src.services.meeting_bots.base import ProviderError
    uid = people()
    with app.app_context():
        active = MeetingBot.query.filter(MeetingBot.state.in_(service.ACTIVE_STATES)).count()
    _send(people(), meet_url())
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', str(active + 1))
    assert _try(uid, meet_url()).get_json()['code'] == 'limit_instance'
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '50')
    fake.error = ProviderError('down', status=500)
    assert _try(uid, meet_url()).get_json()['code'] == 'provider_error'
    fake.error = None
    monkeypatch.setattr(budget, 'budget_level', lambda user, kind: budget.LEVEL_EXCEEDED)
    assert _try(uid, meet_url()).get_json()['code'] == 'budget'
    assert _try(uid, 'https://example.test/x').status_code == 400
    with app.app_context():
        assert [(outcome, details['reason']) for outcome, details, _ in _refused(uid)] == \
            [('denied', 'limit_instance'), ('failed', 'provider_error'), ('denied', 'budget')]
