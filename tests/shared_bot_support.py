"""A meeting-bot provider in memory, for the tests of one bot per meeting.

FakeService stands in for the adapter of a provider, for any number of
threads. Like Vexa it refuses a second bot in one meeting with 409 (dedup).
Every bot it was asked for is in .bots, by handle; hold makes create_bot wait,
as a slow provider does.
"""

import threading
import uuid
from datetime import datetime, timedelta

from src.services.meeting_bots.base import BotStatus, CreatedBot, MeetingBotAdapter, NotReady, ProviderError
from src.services.meeting_bots.platforms import meeting_identity
from tests.support import login_client

TEAMS_THREAD = 'https://teams.microsoft.com/l/meetup-join/19%3ameeting_{id}%40thread.v2/0?context=%7b%22Tid%22%3a%22t%22%7d'


def meet_url(query=''):
    """A new Google Meet link."""
    letters = ''.join(chr(ord('a') + int(c, 16)) for c in uuid.uuid4().hex[:10])
    return f'https://meet.google.com/{letters[:3]}-{letters[3:7]}-{letters[7:10]}{query}'


class FakeService(MeetingBotAdapter):
    name = 'Fake'
    platforms = ('teams', 'zoom', 'google_meet', 'webex')
    notice_platforms = ()

    def __init__(self, audio=b''):
        self.lock = threading.Lock()
        self.bots = {}
        self.left = []
        self.fetches = []
        self.audio = audio
        self.error = None
        self.dedup = True
        # Lets create_bot go on; entered is set once a call is waiting.
        self.hold = threading.Event()
        self.hold.set()
        self.entered = threading.Event()

    def create_bot(self, url, platform, name, notice, *, image=None, max_seconds=None, request_id=None):
        self.entered.set()
        assert self.hold.wait(20)
        if self.error is not None:
            raise self.error
        meeting = meeting_identity(url)
        with self.lock:
            if self.dedup and any(b['meeting'] == meeting and b['state'] in ('joining', 'recording')
                                  for b in self.bots.values()):
                raise ProviderError('refused', permanent=True, status=409)
            return self.add(meeting, request_id, name)

    def add(self, meeting, request_id, name='recorder'):
        handle = f'h-{uuid.uuid4().hex}'
        self.bots[handle] = {'meeting': meeting, 'request_id': request_id, 'name': name, 'state': 'joining'}
        return CreatedBot(handle, BotStatus(state='joining'))

    def find_bot(self, url, platform, *, request_id=None, known=frozenset()):
        for handle, bot in self.bots.items():
            if bot['request_id'] == request_id and handle not in known:
                return CreatedBot(handle, BotStatus(state='joining'))
        return None

    def in_meeting_of(self, handle, url, platform):
        return self.bots[handle]['meeting'] == meeting_identity(url)

    def bot_state(self, handle):
        state = self.bots[handle]['state']
        return BotStatus(state=state, recording_ready=state == 'processing')

    def leave(self, handle):
        self.left.append(handle)
        if self.error is not None:
            raise self.error

    def fetch_audio(self, handle, dest_path):
        if not self.audio:
            raise NotReady('no audio yet')
        self.fetches.append(handle)
        with open(dest_path, 'wb') as fh:
            fh.write(self.audio)
        return '.mp3'


def invite(app, url, *uids, organizer=None, invitation=None, **fields):
    """Put one invitation to the meeting of url into the calendars of uids, on
    now and accepted; organizer is the user whose own online meeting it is."""
    from src.database import db
    from src.models import CalendarConnection, CalendarMeeting, User
    from src.services.meeting_bots.invitation import address_hash, invitation_hash
    from src.services.meeting_bots.meeting_key import meeting_key
    with app.app_context():
        now = datetime.utcnow()
        key = meeting_key(url)
        address = db.session.get(User, organizer).email if organizer is not None else 'host@example.test'
        for uid in uids:
            if organizer == uid and CalendarConnection.query.filter_by(user_id=uid).first() is None:
                db.session.add(CalendarConnection(user_id=uid, mode='off', status='connected', account_email=address))
            db.session.add(CalendarMeeting(**{**dict(
                user_id=uid, event_id=uuid.uuid4().hex, series_key='s', platform='google_meet', state='missed',
                start_at=now, end_at=now + timedelta(hours=1), last_seen_at=now, accepted=True,
                is_organizer=uid == organizer, hosts_meeting=uid == organizer, meeting_key=key,
                organizer_hash=address_hash(address), invitation_hash=invitation_hash(invitation or f'uid of {key}'),
            ), **fields}))
        db.session.commit()


def invite_once(app, url, uid):
    """invite() for a user who has no event for the meeting yet."""
    from src.models import CalendarMeeting
    from src.services.meeting_bots.meeting_key import meeting_key
    with app.app_context():
        there = CalendarMeeting.query.filter_by(user_id=uid, meeting_key=meeting_key(url)).count()
    if not there:
        invite(app, url, uid)


def post_bot(app, uid, url, invited=True, **body):
    """Ask for a bot as uid, who has the invitation to the meeting unless invited is False."""
    if invited:
        invite_once(app, url, uid)
    return login_client(app, uid).post('/api/meeting-bots', json={'url': url, **body})


def together(app, *calls):
    """Run each call in a thread with an app context of its own, all at the
    same moment. Returns their results in order; an exception is raised."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(index, call):
        with app.app_context():
            barrier.wait(20)
            try:
                results[index] = call()
            except Exception as e:
                results[index] = e

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()
    for result in results:
        if isinstance(result, Exception):
            raise result
    return results


class Behind:
    """One call in a thread of its own, still running while the test goes on."""

    def __init__(self, app, call):
        self.result = None
        self.error = None

        def run():
            with app.app_context():
                try:
                    self.result = call()
                except Exception as e:
                    self.error = e

        self.thread = threading.Thread(target=run)
        self.thread.start()

    def running(self, seconds=0.4):
        self.thread.join(seconds)
        return self.thread.is_alive()

    def wait(self):
        self.thread.join(60)
        assert not self.thread.is_alive()
        if self.error is not None:
            raise self.error
        return self.result
