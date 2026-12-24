"""One bot per meeting: who may join, who owns the recording, what each user gets, and what stays private."""

import json
import os
import sys
import uuid
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (
    AuditEvent, CalendarConnection, CalendarMeeting, CalendarSeries, Group, GroupMembership, InternalShare,
    MeetingBot, MeetingBotRequest, ProcessingJob, Recording, RecordingTag, SharedRecordingState, Tag, User, Webhook,
    WebhookDelivery,
)
from src.services import audit
from src.services.meeting_bots import delivery, service
from src.services.meeting_bots.base import BotStatus
from src.services.meeting_bots.meeting_key import meeting_key
from src.services.meeting_calendar import service as calendar
from tests.shared_bot_fixtures import fake, meeting_audio, people  # noqa: F401
from tests.shared_bot_support import TEAMS_THREAD, invite, meet_url, post_bot
from tests.support import login_client

EVENTS = ['meeting_bot.started', 'meeting_bot.recording', 'meeting_bot.ended', 'meeting_bot.failed']


@pytest.fixture
def separate(monkeypatch):
    monkeypatch.setenv('MEETING_BOT_SHARED_RECORDING', 'false')


def _send(uid, url, **body):
    answer = post_bot(app, uid, url, **body)
    assert answer.status_code == 201, answer.get_json()
    return answer.get_json()['bot']['id']


def _meeting(url, *uids, **bodies):
    """The bot that uids asked for, in this order."""
    bot_id = _send(uids[0], url)
    for uid in uids[1:]:
        assert _send(uid, url, join=True) == bot_id
    return bot_id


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
    """Run the fetch jobs of the bot."""
    from src.services.job_queue import job_queue
    with app.app_context():
        for recording_id in {r.recording_id for r in delivery.requests_of(bot_id)}:
            job = ProcessingJob.query.filter_by(recording_id=recording_id, job_type='meeting_bot_fetch').one()
            job.status = 'processing'
            db.session.commit()
            job_queue._process_job(job)
            db.session.expire_all()
            assert db.session.get(ProcessingJob, job.id).status == 'completed'


def _list(uid):
    return login_client(app, uid).get('/api/meeting-bots').get_json()['bots']


def _hook(uid):
    db.session.add(Webhook(user_id=uid, name='hook', url='https://hooks.example.test/in', events=json.dumps(EVENTS)))
    db.session.commit()


def _hooked(uid):
    return [json.loads(d.payload) for d in WebhookDelivery.query.join(Webhook).filter(Webhook.user_id == uid)
            .order_by(WebhookDelivery.id)]


def _audited(uid):
    audit.flush()
    return [e.event for e in AuditEvent.query.filter(AuditEvent.target_user_id == uid,
                                                     AuditEvent.event.like('meeting_bot.%')).order_by(AuditEvent.id)]


# --- Asking and joining ---------------------------------------------------------------

def test_the_second_user_learns_only_that_a_bot_is_there(fake, people):
    url, first, second = meet_url(), people(), people()
    invite(app, url, first, second)
    _send(first, url, title='Secret plans')
    answer = post_bot(app, second, url + '?authuser=2')
    assert answer.status_code == 409 and answer.get_json()['code'] == 'bot_in_meeting'
    with app.app_context():
        name = db.session.get(User, first).username
    assert set(answer.get_json()) == {'code', 'error'}
    text = answer.get_data(as_text=True)
    joined = post_bot(app, second, url, join=True, title='My sync')
    assert joined.status_code == 201 and joined.get_json()['joined'] is True
    text += joined.get_data(as_text=True)
    assert 'Secret plans' not in text and name not in text
    assert joined.get_json()['bot']['title'] == 'My sync' and joined.get_json()['bot']['held_by_others'] is True
    assert len(fake.bots) == 1
    assert [b['title'] for b in _list(first)] == ['Secret plans'] and [b['title'] for b in _list(second)] == ['My sync']


def test_a_join_without_a_bot_in_the_meeting_sends_one(fake, people):
    answer = post_bot(app, people(), meet_url(), join=True)
    assert answer.status_code == 201 and answer.get_json()['joined'] is False and len(fake.bots) == 1


def test_a_user_who_asks_twice_is_told_so(fake, people):
    url, uid = meet_url(), people()
    _send(uid, url)
    for body in ({}, {'join': True}):
        again = post_bot(app, uid, url, **body)
        assert again.status_code == 409 and again.get_json()['code'] == 'bot_already_sent'


def test_a_user_who_may_not_use_bots_cannot_join(fake, people):
    url = meet_url()
    _send(people(), url)
    for body in ({}, {'join': True}):
        refused = post_bot(app, people(allowed=False), url, **body)
        assert refused.status_code == 403 and refused.get_json()['code'] == 'not_allowed'


def test_a_user_without_room_cannot_join(fake, people, monkeypatch):
    from src.services import budget
    url = meet_url()
    _send(people(), url)
    monkeypatch.setattr(budget, 'budget_level', lambda user, kind: budget.LEVEL_EXCEEDED)
    refused = post_bot(app, people(), url, join=True)
    assert refused.status_code == 403 and refused.get_json()['code'] == 'budget'


def test_a_joined_request_counts_for_the_user_but_not_for_the_instance(fake, people, monkeypatch):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        active = MeetingBot.query.filter(MeetingBot.state.in_(service.ACTIVE_STATES)).count()
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', str(active + 1))
    bot_id = _meeting(url, first, second)
    third = post_bot(app, people(), meet_url())
    assert third.status_code == 429 and third.get_json()['code'] == 'limit_instance'
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '50')
    other = post_bot(app, second, meet_url())
    assert other.status_code == 429 and other.get_json()['code'] == 'limit_user'
    # A user in another meeting cannot join either; one who left can ask again
    busy = people()
    _send(busy, meet_url())
    refused = post_bot(app, busy, url, join=True)
    assert refused.status_code == 429 and refused.get_json()['code'] == 'limit_user'
    assert login_client(app, second).post(f'/api/meeting-bots/{bot_id}/leave').status_code == 200
    _send(second, meet_url())


def test_two_links_that_do_not_show_it_can_lead_to_one_meeting(fake, people, monkeypatch):
    """A Teams meeting has a link with a thread and one with a number. Speakr
    takes them for two meetings; the provider refuses the second bot."""
    first, second = people(), people()
    long_link, short_link = TEAMS_THREAD.format(id=uuid.uuid4().hex), 'https://teams.microsoft.com/meet/2123456789012'
    same = {long_link: 'm', short_link: 'm'}
    monkeypatch.setattr('tests.shared_bot_support.meeting_identity', lambda link: same.get(link, link))
    invite(app, long_link, first, second)
    bot_id = _send(first, long_link)
    answer = post_bot(app, second, short_link, invited=False)
    assert answer.status_code == 409 and answer.get_json()['code'] == 'bot_in_meeting'
    assert _send(second, short_link, join=True, invited=False) == bot_id
    assert len(fake.bots) == 1
    with app.app_context():
        assert MeetingBot.query.filter_by(user_id=second).count() == 0


# --- Leaving --------------------------------------------------------------------------

def test_the_bot_leaves_when_everybody_has_left(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _report(bot_id, 'recording')
    left = login_client(app, first).post(f'/api/meeting-bots/{bot_id}/leave').get_json()['bot']
    assert (left['state'], left['released'], left['held_by_others']) == ('recording', True, True)
    assert fake.left == []
    other, = _list(second)
    assert (other['released'], other['held_by_others']) == (False, False)
    # A user who left can come back
    assert post_bot(app, first, url, join=True).get_json()['bot']['released'] is False
    for uid in (first, second):
        login_client(app, uid).post(f'/api/meeting-bots/{bot_id}/leave')
    assert len(fake.left) == 1 and _list(second)[0]['state'] == 'leaving'
    late = post_bot(app, people(), url, join=True)
    assert late.status_code == 409 and late.get_json()['code'] == 'bot_leaving'
    with app.app_context():
        assert _audited(first) == ['meeting_bot.created', 'meeting_bot.released', 'meeting_bot.joined',
                                   'meeting_bot.released']
        assert _audited(second) == ['meeting_bot.joined', 'meeting_bot.left']


def test_a_user_who_left_gets_the_recording(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    login_client(app, first).post(f'/api/meeting-bots/{bot_id}/leave')
    _end(bot_id)
    with app.app_context():
        assert db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id).user_id == first


def test_a_bot_whose_last_user_was_deleted_leaves(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    login_client(app, second).post(f'/api/meeting-bots/{bot_id}/leave')
    admin = people(is_admin=True)
    assert login_client(app, admin).delete(f'/admin/users/{first}').status_code == 200
    with app.app_context():
        bot = db.session.get(MeetingBot, bot_id)
        assert bot.user_id == second and [r.user_id for r in delivery.requests_of(bot_id)] == [second]
        service.poll_once()
        db.session.expire_all()
        assert db.session.get(MeetingBot, bot_id).state == 'leaving' and len(fake.left) == 1


# --- Who gets which recording ---------------------------------------------------------

def test_everybody_who_asked_gets_the_one_recording(fake, people):
    url, first, second, third = meet_url(), people(), people(), people()
    bot_id = _meeting(url, first, second, third)
    _end(bot_id)
    _fetch(bot_id)
    assert len(fake.fetches) == 1
    with app.app_context():
        rec = db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id)
        assert rec.user_id == first and rec.audio_path
        assert Recording.query.filter(Recording.user_id.in_([second, third])).count() == 0
        shares = InternalShare.query.filter_by(recording_id=rec.id).all()
        assert {(s.shared_with_user_id, s.owner_id, s.can_edit, s.can_reshare, s.source_type) for s in shares} == \
            {(uid, first, True, False, 'manual') for uid in (second, third)}
        audit.flush()
        made = AuditEvent.query.filter_by(event='share.internal.created', recording_id=rec.id).all()
        assert {(e.actor_kind, e.target_user_id) for e in made} == {('system', second), ('system', third)}
        rec_id, share_id = rec.id, next(s.id for s in shares if s.shared_with_user_id == second)
    for uid in (first, second, third):
        bot, = _list(uid)
        assert (bot['state'], bot['recording_id'], bot['shared']) == ('done', rec_id, uid != first)
        assert login_client(app, uid).get(f'/api/recordings/{rec_id}').status_code == 200
    # The owner ends a share as any other; the bot of that user then names no recording
    assert login_client(app, first).delete(f'/api/internal-shares/{share_id}').status_code == 200
    assert _list(second)[0]['recording_id'] is None and _list(third)[0]['recording_id'] == rec_id


@pytest.mark.parametrize('by_calendar', [False, True])
def test_the_organizer_owns_the_recording(fake, people, by_calendar):
    url, first, second, third = meet_url(), people(), people(), people()
    invite(app, url, first, second, third, organizer=third)
    bot_id = _meeting(url, first, second)
    if by_calendar:
        with app.app_context():
            assert service.create(db.session.get(User, third), {'url': url}, origin='calendar').id == bot_id
    else:
        assert _send(third, url, join=True) == bot_id
    _end(bot_id)
    with app.app_context():
        rec = db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id)
        assert rec.user_id == third
        assert {s.shared_with_user_id for s in InternalShare.query.filter_by(recording_id=rec.id)} == {first, second}


def _own_recordings(bot_id, uids):
    with app.app_context():
        requests = {r.user_id: r for r in delivery.requests_of(bot_id)}
        recordings = {uid: db.session.get(Recording, requests[uid].recording_id) for uid in uids}
        assert all(recordings[uid].user_id == uid for uid in uids)
        assert InternalShare.query.filter(InternalShare.recording_id.in_([r.id for r in recordings.values()])).count() == 0
        return {uid: (r.id, r.status, bool(r.audio_path), r.title) for uid, r in recordings.items()}


def test_separate_recordings_from_one_bot(fake, people, separate):
    url, first, second = meet_url(), people(), people()
    bot_id = _send(first, url, title='Mine')
    _send(second, url, join=True, title='Yours')
    _end(bot_id)
    assert all(status == 'STITCHING' for _, status, _, _ in _own_recordings(bot_id, [first, second]).values())
    _fetch(bot_id)
    assert len(fake.bots) == 1 and len(fake.fetches) == 2
    got = _own_recordings(bot_id, [first, second])
    assert got[first][3] == 'Mine' and got[second][3] == 'Yours' and got[first][2] and got[second][2]
    assert got[first][0] != got[second][0]
    assert [_list(uid)[0]['recording_id'] for uid in (first, second)] == [got[first][0], got[second][0]]
    with app.app_context():
        # Both are transcribed, each for its owner
        jobs = ProcessingJob.query.filter(ProcessingJob.recording_id.in_([got[first][0], got[second][0]]),
                                          ProcessingJob.job_type == 'transcribe').all()
        assert {j.user_id for j in jobs} == {first, second}


def test_without_internal_sharing_everybody_gets_an_own_recording(fake, people, monkeypatch):
    monkeypatch.setattr('src.app.ENABLE_INTERNAL_SHARING', False, raising=False)
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _end(bot_id)
    _own_recordings(bot_id, [first, second])


def test_a_share_that_cannot_be_made_becomes_an_own_recording(fake, people, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    def refuse(*args, **kwargs):
        raise IntegrityError('INSERT', {}, Exception('refused'))

    monkeypatch.setattr('src.api.shares.share_as_owner', refuse)
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _end(bot_id)
    _own_recordings(bot_id, [first, second])


def test_an_owner_who_deletes_the_recording_early_does_not_take_it_from_the_others(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _end(bot_id)
    with app.app_context():
        from src.services.recording_deletion import delete_recording_completely
        delete_recording_completely(db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id))
        service.poll_once()
        assert Recording.query.filter_by(user_id=first).count() == 0
        db.session.expire_all()
        requests = {r.user_id: r for r in delivery.requests_of(bot_id)}
        assert requests[first].outcome == 'done' and requests[second].delivery == 'separate'
        assert db.session.get(Recording, requests[second].recording_id).user_id == second


def test_one_failed_recording_fails_for_its_user_only(fake, people, separate):
    from src.services.recording_outcome import mark_failed
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    with app.app_context():
        _hook(first)
        _hook(second)
    _end(bot_id)
    with app.app_context():
        requests = {r.user_id: r.recording_id for r in delivery.requests_of(bot_id)}
        mark_failed(db.session.get(Recording, requests[second]), 'x')
        db.session.commit()
        service.poll_once()
        assert db.session.get(MeetingBot, bot_id).state == 'processing'
        ProcessingJob.query.filter_by(recording_id=requests[second]).delete()
        service.run_fetch(db.session.get(Recording, requests[first]), {'meeting_bot_id': bot_id})
        service.poll_once()
        assert [e['type'] for e in _hooked(second)][-1] == 'meeting_bot.failed'
        assert 'meeting_bot.failed' not in [e['type'] for e in _hooked(first)]
        assert _audited(second).count('meeting_bot.failed') == 1
    assert (_list(first)[0]['state'], _list(second)[0]['state']) == ('done', 'failed')
    assert _list(second)[0]['failure_reason'] == 'provider_error'


def test_a_job_for_the_recording_of_another_user_touches_nothing(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _end(bot_id)
    with app.app_context():
        other = Recording(user_id=second, title='x', original_filename='x', status='STITCHING')
        db.session.add(other)
        db.session.commit()
        with pytest.raises(service.MeetingBotTargetMismatch):
            service.run_fetch(other, {'meeting_bot_id': bot_id})


# --- What is one's own ------------------------------------------------------------------

def test_notes_and_personal_tags_stay_with_their_user(fake, people):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        personal = Tag(name=f'mine-{second}', user_id=second)
        group = Group(name=f'g-{uuid.uuid4().hex}')
        db.session.add_all([personal, group])
        db.session.flush()
        db.session.add(GroupMembership(group_id=group.id, user_id=second, role='admin'))
        team = Tag(name=f'team-{second}', user_id=second, group_id=group.id, auto_share_on_apply=True)
        db.session.add(team)
        db.session.commit()
        personal_id, team_id, group_id = personal.id, team.id, group.id
    bot_id = _send(first, url, title='Board')
    assert _send(second, url, join=True, title='Other', tag_ids=[personal_id, team_id]) == bot_id
    for uid, notes in ((first, 'notes of the owner'), (second, 'my own notes')):
        assert login_client(app, uid).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': notes}).status_code == 200
    assert _list(first)[0]['notes'] == 'notes of the owner' and _list(second)[0]['notes'] == 'my own notes'
    _end(bot_id)
    _fetch(bot_id)
    closed = login_client(app, second).put(f'/api/meeting-bots/{bot_id}/notes', json={'notes': 'late'})
    assert closed.status_code == 409 and closed.get_json()['code'] == 'meeting_notes_closed'
    with app.app_context():
        rec = db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id)
        assert (rec.title, rec.notes, rec.folder_id) == ('Board', 'notes of the owner', None)
        state = SharedRecordingState.query.filter_by(recording_id=rec.id, user_id=second).one()
        assert state.personal_notes == 'my own notes' and state.is_inbox
        assert [(t.tag_id, t.applied_by_owner) for t in RecordingTag.query.filter_by(recording_id=rec.id)] == \
            [(personal_id, False)]
        # A replay of the end gives nothing twice
        service.poll_once()
        db.session.expire_all()
        assert SharedRecordingState.query.filter_by(recording_id=rec.id, user_id=second).one().personal_notes \
            == 'my own notes'
        RecordingTag.query.filter_by(recording_id=rec.id).delete()
        db.session.delete(db.session.get(Tag, team_id))
        GroupMembership.query.filter_by(group_id=group_id).delete()
        db.session.delete(db.session.get(Group, group_id))
        db.session.commit()


def test_webhooks_go_to_everybody_with_their_own_title(fake, people):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        _hook(first)
        _hook(second)
    bot_id = _send(first, url, title='First title')
    _send(second, url, join=True, title='Second title')
    _end(bot_id)
    with app.app_context():
        for uid, title in ((first, 'First title'), (second, 'Second title')):
            sent = _hooked(uid)
            assert [e['type'] for e in sent] == ['meeting_bot.started', 'meeting_bot.recording', 'meeting_bot.ended']
            assert {e['data']['title'] for e in sent} == {title}


def test_a_failure_reaches_everybody(fake, people):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        _hook(first)
        _hook(second)
    bot_id = _meeting(url, first, second)
    _report(bot_id, 'failed', failure_reason='not_admitted')
    with app.app_context():
        for uid in (first, second):
            assert _hooked(uid)[-1]['data']['failure_reason'] == 'not_admitted'
            assert _audited(uid)[-1] == 'meeting_bot.failed'
        bot = db.session.get(MeetingBot, bot_id)
        assert bot.meeting_url is None and bot.meeting_key is None
    next(iter(fake.bots.values()))['state'] = 'failed'
    assert _send(first, url) != bot_id


def test_the_link_is_not_kept_after_the_end(fake, people):
    url = 'https://zoom.us/j/81234567890?pwd=S2VjcmV0'
    bot_id = _send(people(), url)
    _end(bot_id)
    with app.app_context():
        bot = db.session.get(MeetingBot, bot_id)
        row = {c.name: str(getattr(bot, c.name)) for c in MeetingBot.__table__.columns}
        assert bot.meeting_url is None and bot.meeting_key is None and bot.meeting_hash
        assert not [name for name, value in row.items() if '81234567890' in value or 'S2VjcmV0' in value]


def test_old_requests_go_with_their_bot(fake, people):
    url, first, second = meet_url(), people(), people()
    bot_id = _meeting(url, first, second)
    _report(bot_id, 'failed')
    with app.app_context():
        db.session.get(MeetingBot, bot_id).ended_at = datetime.utcnow() - timedelta(days=8)
        db.session.commit()
        service.purge()
        assert MeetingBotRequest.query.filter_by(bot_id=bot_id).count() == 0


# --- The calendar -------------------------------------------------------------------------

NOW = datetime.utcnow().replace(microsecond=0)


@pytest.fixture
def calendars(monkeypatch):
    """Calendars that name one online meeting: {user id: (url, is_organizer)}."""
    from src.services.meeting_calendar.microsoft import CalendarEvent
    wanted = {}
    monkeypatch.setattr(calendar, 'is_enabled', lambda: True)

    def events(connection, client, now, start, end):
        url, organizes = wanted[connection.user_id]
        organizer = next((uid for uid, (_, there) in wanted.items() if there), None)
        return [CalendarEvent(event_id=f'e{connection.user_id}', series_key=f's{connection.user_id}',
                              title=f'Sync of {connection.user_id}', start_at=NOW, end_at=NOW + timedelta(hours=1),
                              is_cancelled=False, is_all_day=False, is_organizer=organizes, organizer_email=f'{organizer}@example.test', response='accepted',
                              link_candidates=[url], text='', invitation='uid', online_links=[url])], True

    monkeypatch.setattr(calendar, '_events', events)

    def add(uid, url, organizes=False):
        wanted[uid] = (url, organizes)
        with app.app_context():
            db.session.add(CalendarConnection(user_id=uid, mode='all', refresh_token='x', status='connected',
                                              account_email=f'{uid}@example.test'))
            db.session.commit()
    return add


def _sync(at=NOW):
    db.session.expire_all()
    calendar.sync_once(now=at, client=object())
    db.session.expire_all()


def _row(uid):
    return CalendarMeeting.query.filter_by(user_id=uid).one()


def test_the_calendars_of_two_users_send_one_bot(fake, people, calendars):
    url, first, second = meet_url(), people(), people()
    calendars(first, url)
    calendars(second, url + '?authuser=1', organizes=True)
    with app.app_context():
        _sync()
        a, b = _row(first), _row(second)
        assert a.state == b.state == 'sent' and a.bot_id == b.bot_id and a.reason is b.reason is None
        assert len(fake.bots) == 1 and a.meeting_key == b.meeting_key == meeting_key(url)
        bot_id = a.bot_id
        assert {r.user_id: (r.origin, r.is_organizer) for r in delivery.requests_of(bot_id)} == \
            {first: ('calendar', False), second: ('calendar', True)}
        assert _audited(second) == ['meeting_bot.joined']
    _end(bot_id)
    with app.app_context():
        assert db.session.get(Recording, db.session.get(MeetingBot, bot_id).recording_id).user_id == second
        _sync(NOW + timedelta(minutes=30))
        assert _row(first).state == _row(second).state == 'recorded'


def test_the_calendar_takes_the_bot_that_was_sent_by_hand(fake, people, calendars):
    url, uid = meet_url(), people()
    calendars(uid, url, organizes=True)
    bot_id = _send(uid, url, invited=False)
    with app.app_context():
        _sync()
        assert (_row(uid).state, _row(uid).bot_id) == ('sent', bot_id) and len(fake.bots) == 1
        assert delivery.requests_of(bot_id)[0].is_organizer


def test_not_admitted_counts_for_the_series_of_everybody(fake, people, calendars):
    url, first, second = meet_url(), people(), people()
    calendars(first, url)
    calendars(second, url)
    with app.app_context():
        _sync()
        bot_id = _row(first).bot_id
    _report(bot_id, 'failed', failure_reason='not_admitted')
    with app.app_context():
        _sync(NOW + timedelta(minutes=5))
        for uid in (first, second):
            assert _row(uid).state == 'not_admitted'
            assert CalendarSeries.query.filter_by(user_id=uid).one().not_admitted_count == 1


def test_a_calendar_waits_for_a_bot_that_is_leaving(fake, people, calendars):
    url, first, second = meet_url(), people(), people()
    bot_id = _send(first, url)
    login_client(app, first).post(f'/api/meeting-bots/{bot_id}/leave')
    calendars(second, url)
    with app.app_context():
        _sync()
        assert (_row(second).state, _row(second).reason) == ('scheduled', 'bot_leaving')
    fake.bots[next(iter(fake.bots))]['state'] = 'processing'
    _report(bot_id, 'processing')
    with app.app_context():
        _sync(NOW + timedelta(minutes=1))
        assert _row(second).state == 'sent' and _row(second).bot_id != bot_id


def test_a_calendar_that_joined_a_bot_that_was_never_sent_tries_again(fake, people, calendars):
    url, first, second = meet_url(), people(), people()
    with app.app_context():
        key = meeting_key(url)
        bot = MeetingBot(user_id=first, provider='attendee', platform='google_meet', meeting_url=url, meeting_key=key,
                         meeting_hash=key, bot_name='Speakr recorder', state='joining', created_at=datetime.utcnow())
        bot.requests.append(MeetingBotRequest(user_id=first))
        db.session.add(bot)
        db.session.commit()
        bot_id = bot.id
    calendars(second, url)
    with app.app_context():
        _sync()
        assert (_row(second).state, _row(second).bot_id) == ('sent', bot_id)
        service._drop_claim(bot_id, first)
        _sync(NOW + timedelta(minutes=1))
        assert _row(second).state == 'sent' and _row(second).bot_id != bot_id and len(fake.bots) == 1


# --- The migration --------------------------------------------------------------------------

def test_the_migration_gives_every_bot_its_request(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from src.init_db import _add_meeting_bot_requests
    engine = create_engine(f'sqlite:///{tmp_path}/old.db')
    zoom = 'https://zoom.us/j/81234567890?pwd=x'
    with app.app_context():
        db.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text('DROP TABLE meeting_bot_request'))
            conn.execute(text('DROP INDEX uq_meeting_bot_meeting_key'))
            conn.execute(text('DROP INDEX ix_meeting_bot_meeting_hash'))
            for table, column in (('meeting_bot', 'meeting_key'), ('meeting_bot', 'meeting_hash'),
                                  ('meeting_bot', 'audio_ready_at'), ('calendar_meeting', 'meeting_key'),
                                  ('calendar_meeting', 'invitation_hash'), ('calendar_meeting', 'organizer_hash'),
                                  ('calendar_meeting', 'hosts_meeting')):
                conn.execute(text(f'ALTER TABLE {table} DROP COLUMN {column}'))
            for column in ('title VARCHAR(200)', 'tag_ids TEXT', 'folder_id INTEGER', 'notes TEXT'):
                conn.execute(text(f'ALTER TABLE meeting_bot ADD COLUMN {column}'))
            insert = text("INSERT INTO meeting_bot (id, user_id, provider, platform, meeting_url, bot_name, state, "
                          "notice_pending, recording_id, created_at, ended_at, title, tag_ids, folder_id, notes) VALUES "
                          "(:id, :user, 'vexa', 'zoom', :url, 'r', :state, 0, :rec, '2026-12-21 12:00:00', :ended, "
                          "'T', '[4]', 5, 'n')")
            for row in ({'id': 1, 'user': 7, 'url': None, 'state': 'done', 'rec': 9, 'ended': '2026-12-21 13:00:00'},
                        {'id': 2, 'user': 7, 'url': zoom, 'state': 'recording', 'rec': None, 'ended': None},
                        {'id': 3, 'user': 8, 'url': zoom, 'state': 'joining', 'rec': None, 'ended': None},
                        {'id': 4, 'user': 8, 'url': None, 'state': 'processing', 'rec': 10, 'ended': None}):
                conn.execute(insert, row)
            conn.execute(text("INSERT INTO calendar_meeting (user_id, event_id, series_key, start_at, is_organizer, "
                              "organizer_internal, has_keyword, accepted, choice, state, bot_id, created_at) VALUES "
                              "(7, 'e', 's', '2026-12-21 12:00:00', 1, 1, 0, 1, 'auto', 'sent', 2, "
                              "'2026-12-21 12:00:00')"))
        _add_meeting_bot_requests(engine, app)
        _add_meeting_bot_requests(engine, app)
        key = meeting_key(zoom)
    with engine.connect() as conn:
        assert [tuple(r) for r in conn.execute(text(
            'SELECT bot_id, user_id, title, tag_ids, folder_id, notes, origin, is_organizer, delivery, recording_id, '
            'outcome, status FROM meeting_bot_request ORDER BY bot_id'))] == [
                (1, 7, 'T', '[4]', 5, 'n', 'web', 0, 'owner', 9, 'done', 'accepted'),
                (2, 7, 'T', '[4]', 5, 'n', 'calendar', 0, None, None, None, 'accepted'),
                (3, 8, 'T', '[4]', 5, 'n', 'web', 0, None, None, None, 'accepted'),
                (4, 8, 'T', '[4]', 5, 'n', 'web', 0, 'owner', 10, None, 'accepted')]
        rows = conn.execute(text('SELECT meeting_key, meeting_hash, audio_ready_at IS NOT NULL FROM meeting_bot '
                                 'ORDER BY id')).fetchall()
        # Of two bots in one meeting, the first has the key
        assert [tuple(r) for r in rows] == [(None, None, 1), (key, key, 0), (None, None, 0), (None, None, 1)]
    expected = create_engine(f'sqlite:///{tmp_path}/new.db')
    db.metadata.create_all(expected)
    for table in ('meeting_bot_request', 'meeting_bot'):
        assert {i['name'] for i in inspect(engine).get_indexes(table)} == \
            {i['name'] for i in inspect(expected).get_indexes(table)}
