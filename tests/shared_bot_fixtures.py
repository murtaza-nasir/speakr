"""The fixtures of the tests of one bot per meeting (imported by name)."""

import shutil
import subprocess
import uuid

import pytest

from src.app import app, db
from src.models import (
    AuditEvent, CalendarConnection, CalendarMeeting, CalendarSeries, MeetingBot, MeetingBotRequest, ProcessingJob,
    Recording, RecordingTag, Tag, User, Webhook, WebhookDelivery,
)
from src.services import audit
from src.services.meeting_bots import service as bots
from tests.shared_bot_support import FakeService

app.config['WTF_CSRF_ENABLED'] = False


@pytest.fixture(scope='session')
def meeting_audio(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg is not installed')
    path = tmp_path_factory.mktemp('sbot') / 'meeting.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-c:a', 'libmp3lame', '-b:a', '64k', str(path)], check=True, capture_output=True)
    return path.read_bytes()


@pytest.fixture
def fake(monkeypatch, meeting_audio):
    """The provider, with internal sharing on and room for many bots."""
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'attendee')
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://bots.test:8000')
    monkeypatch.setenv('MEETING_BOT_API_KEY', 'k')
    monkeypatch.setenv('MEETING_BOT_MAX_CONCURRENT', '50')
    monkeypatch.setattr('src.app.ENABLE_INTERNAL_SHARING', True, raising=False)
    monkeypatch.setattr('src.api.shares.ENABLE_INTERNAL_SHARING', True, raising=False)
    service = FakeService(meeting_audio)
    monkeypatch.setattr(bots, 'get_adapter', lambda: service)
    return service


@pytest.fixture
def people():
    """Makes users who may send bots; every row of theirs is removed afterwards."""
    made = []

    def make(allowed=True, **fields):
        with app.app_context():
            s = uuid.uuid4().hex[:10]
            user = User(username=f'sb_{s}', email=f'sb_{s}@example.test', password='x', name=f'Person {s}',
                        can_use_meeting_bot=allowed, **fields)
            db.session.add(user)
            db.session.commit()
            made.append(user.id)
            return user.id

    yield make
    with app.app_context():
        db.session.rollback()
        # Ids are given out again: no row of a removed user may arrive later
        audit.flush()
        for model in (CalendarMeeting, CalendarSeries, CalendarConnection):
            model.query.filter(model.user_id.in_(made)).delete(synchronize_session=False)
        held = [r.bot_id for r in MeetingBotRequest.query.filter(MeetingBotRequest.user_id.in_(made))]
        for bot in MeetingBot.query.filter(MeetingBot.id.in_(held) | MeetingBot.user_id.in_(made)):
            db.session.delete(bot)
        db.session.commit()
        for recording in Recording.query.filter(Recording.user_id.in_(made)):
            ProcessingJob.query.filter_by(recording_id=recording.id).delete()
            db.session.delete(recording)
        for hook in Webhook.query.filter(Webhook.user_id.in_(made)):
            WebhookDelivery.query.filter_by(webhook_id=hook.id).delete()
            db.session.delete(hook)
        db.session.commit()
        for tag in Tag.query.filter(Tag.user_id.in_(made)):
            RecordingTag.query.filter_by(tag_id=tag.id).delete()
            db.session.delete(tag)
        AuditEvent.query.filter(AuditEvent.target_user_id.in_(made) | AuditEvent.actor_user_id.in_(made)) \
            .delete(synchronize_session=False)
        for uid in made:
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()
