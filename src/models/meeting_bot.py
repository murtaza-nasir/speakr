"""A meeting bot and the users who asked for it (src/services/meeting_bots/).

One MeetingBot row per bot, and one bot per meeting: meeting_key is unique
and set while the bot is on its way to the meeting or in it. The row is
stored before the provider is called, so a bot without a provider_handle is
one whose call has not been answered yet. One MeetingBotRequest row per user
who asked for the bot, with the title, tags, folder and notes of that user.

The recordings are created when the provider has the audio ready
(audio_ready_at); recording_id is the recording of the user who owns it, and
each request names the recording its user gets. The meeting URL can hold a
passcode, so it is kept only while the bot is active and cleared when the bot
ends; meeting_hash, a keyed hash (meeting_key.py), stays. The provider handle
(the provider's id of the bot) is never shown to a user or an administrator
and never logged. Ended rows are removed after RETENTION_DAYS. Migration 0013
adds the table to existing databases, 0024 the requests and the key.
"""

import json
from datetime import datetime

from src.database import db
from src.utils.dates import utc_iso

# The states a user sees, in the order a bot goes through them.
STATES = ('joining', 'waiting_room', 'recording', 'leaving', 'processing', 'done', 'failed')
# The bot is in the meeting or on its way there: counted by the limits.
ACTIVE_STATES = ('joining', 'waiting_room', 'recording', 'leaving')
# The bot has not reached an end yet: polled, and shown in the queue panel.
LIVE_STATES = ACTIVE_STATES + ('processing',)
ENDED_STATES = ('done', 'failed')
# Why a bot failed: not admitted, removed, link invalid, blocked by the
# meeting's policy, could not join, service error. max_duration is
# reserved: a bot that reaches meeting_bot_max_minutes leaves and ends done, with its audio.
FAILURE_REASONS = ('not_admitted', 'removed', 'invalid_url', 'blocked_by_policy', 'join_failed',
                   'provider_error', 'max_duration')
# Days an ended bot stays in the history list.
RETENTION_DAYS = 7


class MeetingBot(db.Model):
    __tablename__ = 'meeting_bot'
    __table_args__ = (
        db.Index('ix_meeting_bot_state', 'state'),
        db.Index('ix_meeting_bot_user_created', 'user_id', 'created_at'),
        db.Index('uq_meeting_bot_meeting_key', 'meeting_key', unique=True),
        db.Index('ix_meeting_bot_meeting_hash', 'meeting_hash'),
    )

    id = db.Column(db.Integer, primary_key=True)
    # The first user who asked: the bot has the name that user chose.
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    provider = db.Column(db.String(20), nullable=False)
    provider_handle = db.Column(db.String(500), nullable=True)
    platform = db.Column(db.String(20), nullable=False)
    meeting_url = db.Column(db.Text, nullable=True)
    # The meeting (meeting_key.py) while the bot is in ACTIVE_STATES, else
    # NULL: unique, so a meeting has at most one bot at a time. A separate bot,
    # sent by a user who was not accepted for the first one, has a key of the
    # meeting and that user.
    meeting_key = db.Column(db.String(64), nullable=True)
    # The meeting, kept after the bot has ended.
    meeting_hash = db.Column(db.String(64), nullable=True)
    bot_name = db.Column(db.String(100), nullable=False)
    # Whether a chat notice is to be posted where the provider posts it after
    # the bot joined (Vexa on Meet). Cleared once it is posted.
    notice_pending = db.Column(db.Boolean, nullable=False, default=False)
    state = db.Column(db.String(20), nullable=False, default='joining')
    failure_reason = db.Column(db.String(40), nullable=True)
    started_at = db.Column(db.DateTime, nullable=True)
    recording_started_at = db.Column(db.DateTime, nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)
    # When the owner of the recording was decided and the recordings were
    # created; set once, also when a recording is deleted later.
    audio_ready_at = db.Column(db.DateTime, nullable=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    # Deleting a user deletes the user's bots (the database cascade covers
    # PostgreSQL; SQLite runs without foreign keys).
    user = db.relationship('User', backref=db.backref('meeting_bots', lazy='dynamic',
                                                      cascade='all, delete-orphan'))

    def __repr__(self):
        return f'<MeetingBot {self.id} {self.platform} {self.state}>'


# How a user gets the recording: as its owner, as a share of the owner's
# recording, or as a recording of their own made from the same audio.
DELIVERIES = ('owner', 'share', 'separate')
ORIGINS = ('web', 'calendar')
# accepted: the user sent the bot, has the same invitation, or was accepted,
# and gets the recording. asked: the user waits for an answer and gets
# nothing. declined: the answer was no. withdrawn: the user took the question
# back; the row stays to count the questions, and is shown to nobody.
REQUEST_STATUSES = ('accepted', 'asked', 'declined', 'withdrawn')


class MeetingBotRequest(db.Model):
    __tablename__ = 'meeting_bot_request'
    __table_args__ = (
        db.UniqueConstraint('bot_id', 'user_id', name='uq_meeting_bot_request_bot_user'),
        db.Index('ix_meeting_bot_request_user_id', 'user_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    bot_id = db.Column(db.Integer, db.ForeignKey('meeting_bot.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    title = db.Column(db.String(200), nullable=True)
    # JSON list of tag ids
    tag_ids = db.Column(db.Text, nullable=True)
    folder_id = db.Column(db.Integer, db.ForeignKey('folder.id', ondelete='SET NULL'), nullable=True)
    # The user's notes, written while the bot is in the meeting
    notes = db.Column(db.Text, nullable=True)
    origin = db.Column(db.String(20), nullable=False, default='web')
    # One of REQUEST_STATUSES. Only an accepted request counts as asked for
    # the bot anywhere: for the limits, the notices and the recording.
    status = db.Column(db.String(20), nullable=False, default='accepted', server_default='accepted')
    # How often the user asked for the recording
    questions = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    # The calendar invitation the user has for this meeting, as a keyed hash
    # (src/services/meeting_bots/invitation.py), or None
    invitation_hash = db.Column(db.String(64), nullable=True)
    # The user is the organizer of the meeting (invitation.py)
    is_organizer = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    # When the user left the meeting; the bot leaves when every user has.
    released_at = db.Column(db.DateTime, nullable=True)
    # One of DELIVERIES, once the recordings are created
    delivery = db.Column(db.String(20), nullable=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='SET NULL'), nullable=True)
    # done or failed, once the recording of this user is stored or given up
    outcome = db.Column(db.String(20), nullable=True)

    # SQLite runs without foreign keys: deleting a bot or a user in the
    # session deletes the requests.
    bot = db.relationship('MeetingBot', backref=db.backref('requests', lazy='dynamic', cascade='all, delete-orphan'))
    user = db.relationship('User', backref=db.backref('meeting_bot_requests', lazy='dynamic',
                                                      cascade='all, delete-orphan'))

    def tag_id_list(self):
        try:
            value = json.loads(self.tag_ids or '[]')
        except (TypeError, ValueError):
            return []
        return [v for v in value if isinstance(v, int)] if isinstance(value, list) else []

    def set_status(self, status):
        if status not in REQUEST_STATUSES:
            raise ValueError(f'Unknown status of a meeting bot request {status!r}')
        self.status = status

    @property
    def state(self):
        """The state of the bot for this user, one of STATES."""
        return self.outcome or self.bot.state

    @property
    def failure_reason(self):
        if self.state != 'failed':
            return None
        return self.bot.failure_reason or 'provider_error'

    def waiting_dict(self, state, can_send_separate=False):
        """The request of a user who was not accepted: what the user typed and
        the state of the question, nothing of the bot or the recording."""
        return {
            'id': self.bot_id,
            'platform': self.bot.platform,
            'title': self.title,
            'bot_name': None,
            'state': state,
            'failure_reason': None,
            'created_at': utc_iso(self.created_at),
            'recording_started_at': None,
            'ended_at': None,
            'recording_id': None,
            'notes': '',
            'released': False,
            'held_by_others': False,
            'shared': False,
            'people': [],
            'can_answer': False,
            # The user may send a bot of their own to this meeting
            'can_send_separate': can_send_separate,
        }

    def to_dict(self, *, recording_id=None, held_by_others=False, people=(), can_answer=False):
        """The bot as this user sees it: never the meeting URL or the provider
        handle. people: the other users this user may see."""
        bot = self.bot
        return {
            'id': bot.id,
            'platform': bot.platform,
            'title': self.title,
            'bot_name': bot.bot_name,
            'state': self.state,
            'failure_reason': self.failure_reason,
            'created_at': utc_iso(self.created_at),
            'recording_started_at': utc_iso(bot.recording_started_at),
            'ended_at': utc_iso(bot.ended_at),
            'recording_id': recording_id,
            'notes': self.notes or '',
            # The user has left; the bot stays while others need it
            'released': self.released_at is not None,
            'held_by_others': held_by_others,
            # The recording belongs to someone else and is shared with the user
            'shared': self.delivery == 'share',
            # Who else gets or asked for the recording, for the user who sent
            # the bot and the owner of the recording: {request_id, name, status}
            'people': list(people),
            'can_answer': can_answer,
            'can_send_separate': False,
        }

    def __repr__(self):
        return f'<MeetingBotRequest bot={self.bot_id} user={self.user_id}>'
