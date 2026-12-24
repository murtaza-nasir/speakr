"""A user's connected calendar and the meetings a meeting bot is sent to from it.

src/services/meeting_calendar/ holds the rules. One CalendarConnection per
user: the provider's refresh token, encrypted (crypto.py), and the user's
choice of which meetings get a bot. One CalendarMeeting per calendar event
seen in the look-ahead window: its time, title, platform, organizer and
attendees, the user's choice for this one event and what happened to it. The
meeting link is not stored, only a keyed hash that names the meeting: the
link is read from the calendar in the same pass that sends the bot. One CalendarSeries per recurring meeting (or single
meeting) whose bot was not admitted: after SERIES_PAUSE_AFTER refusals in a
row the series is paused. Migration 0020 adds the three tables to existing
databases.
"""

import json
from datetime import datetime

from src.database import db
from src.utils.dates import utc_iso

PROVIDERS = ('microsoft',)

# Which meetings get a bot: none, every online meeting, those the user
# organises, those organised by someone of an internal domain, those whose
# subject or text holds the keyword. For all and keyword, the user must have
# accepted the meeting or organise it: anyone can send an invitation.
MODES = ('off', 'all', 'organizer', 'internal_organizer', 'keyword')
DEFAULT_KEYWORD = '#speakr'
KEYWORD_MAX_LENGTH = 50

# connected: the token works. reauth_required: the provider refused the
# refresh token (revoked, expired, password changed); the user connects
# again. error: the last sync failed for another reason and is retried.
CONNECTION_STATUSES = ('connected', 'reauth_required', 'error')

# The user's choice for one meeting: follow the mode, always send, never send.
CHOICES = ('auto', 'on', 'off')

# What happened to a meeting:
#   scheduled  a bot is due at its start (or would be, per the decision)
#   sent       the bot was sent (bot_id); it may still be in the meeting
#   recorded   the bot recorded the meeting
#   not_admitted, failed   the bot ended without a recording
#   missed     the meeting was not joined (refused or past its start)
#   cancelled  the meeting was cancelled or removed from the calendar
MEETING_STATES = ('scheduled', 'sent', 'recorded', 'not_admitted', 'failed', 'missed', 'cancelled')

# Refusals in a row after which a series gets no bot until the user resumes it.
SERIES_PAUSE_AFTER = 3


class CalendarConnection(db.Model):
    __tablename__ = 'calendar_connection'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, unique=True)
    provider = db.Column(db.String(20), nullable=False, default='microsoft')
    # The address of the connected mailbox, as the provider names the calendar's owner.
    account_email = db.Column(db.String(255), nullable=True)
    # Encrypted with a key derived from SECRET_KEY (crypto.py).
    refresh_token = db.Column(db.Text, nullable=True)
    access_token = db.Column(db.Text, nullable=True)
    access_token_expires_at = db.Column(db.DateTime, nullable=True)
    mode = db.Column(db.String(30), nullable=False, default='off')
    keyword = db.Column(db.String(KEYWORD_MAX_LENGTH), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='connected')
    # A short code of the last failure (never a token or a provider text).
    last_error = db.Column(db.String(60), nullable=True)
    last_sync_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('calendar_connection', uselist=False,
                                                      cascade='all, delete-orphan'))

    def to_dict(self):
        """The connection as its user sees it: never a token."""
        return {
            'provider': self.provider,
            'account_email': self.account_email,
            'mode': self.mode,
            'keyword': self.keyword or DEFAULT_KEYWORD,
            'status': self.status,
            'last_error': self.last_error,
            'last_sync_at': utc_iso(self.last_sync_at),
            'connected_at': utc_iso(self.created_at),
        }

    def __repr__(self):
        return f'<CalendarConnection {self.id} user={self.user_id} {self.provider} {self.status}>'


class CalendarMeeting(db.Model):
    __tablename__ = 'calendar_meeting'
    __table_args__ = (
        db.UniqueConstraint('user_id', 'event_id', name='uq_calendar_meeting_user_event'),
        db.Index('ix_calendar_meeting_user_start', 'user_id', 'start_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    # The provider's id of the event (of the occurrence, for a recurring meeting).
    event_id = db.Column(db.String(512), nullable=False)
    # The series, or the event itself for a single meeting (CalendarSeries.series_key).
    series_key = db.Column(db.String(512), nullable=False)
    title = db.Column(db.String(200), nullable=True)
    # The people as the meeting list names them (the name, else the address):
    # the organizer, and a JSON list of the others without rooms. They live
    # and go with the row, and are never logged or audited.
    organizer_name = db.Column(db.String(200), nullable=True)
    attendee_names = db.Column(db.Text, nullable=True)
    start_at = db.Column(db.DateTime, nullable=False)
    end_at = db.Column(db.DateTime, nullable=True)
    # teams, zoom, google_meet, webex; None when the event has no usable link.
    platform = db.Column(db.String(20), nullable=True)
    # A keyed hash of the meeting (src/services/meeting_bots/meeting_key.py):
    # what a bot asked for by hand has in common with this row (0024).
    meeting_key = db.Column(db.String(64), nullable=True)
    # Keyed hashes (src/services/meeting_bots/invitation.py) of the invitation,
    # the same in the calendars of everyone invited, and of the address of
    # the organizer.
    invitation_hash = db.Column(db.String(64), nullable=True)
    organizer_hash = db.Column(db.String(64), nullable=True)
    # The user organizes the event, and the online meeting of the event itself
    # is this meeting: never a link from the location or the text.
    hosts_meeting = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    is_organizer = db.Column(db.Boolean, nullable=False, default=False)
    organizer_internal = db.Column(db.Boolean, nullable=False, default=False)
    has_keyword = db.Column(db.Boolean, nullable=False, default=False)
    # The user organises the meeting or accepted it, also tentatively.
    accepted = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    choice = db.Column(db.String(10), nullable=False, default='auto')
    state = db.Column(db.String(20), nullable=False, default='scheduled')
    # Why a meeting was not joined: an api_error code of the meeting bot
    # (limit_user, quota, ...) or late, series_paused.
    reason = db.Column(db.String(40), nullable=True)
    bot_id = db.Column(db.Integer, db.ForeignKey('meeting_bot.id', ondelete='SET NULL'), nullable=True)
    # The start the meeting was handled for (bot sent, or given up): a
    # meeting moved after that is planned again for its new start.
    handled_for_start = db.Column(db.DateTime, nullable=True)
    last_seen_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('calendar_meetings', lazy='dynamic',
                                                      cascade='all, delete-orphan'))

    @property
    def attendees(self):
        return json.loads(self.attendee_names) if self.attendee_names else []

    @attendees.setter
    def attendees(self, names):
        self.attendee_names = json.dumps(names, ensure_ascii=False) if names else None

    def __repr__(self):
        return f'<CalendarMeeting {self.id} user={self.user_id} {self.state}>'


class CalendarSeries(db.Model):
    __tablename__ = 'calendar_series'
    __table_args__ = (
        db.UniqueConstraint('user_id', 'series_key', name='uq_calendar_series_user_key'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    series_key = db.Column(db.String(512), nullable=False)
    not_admitted_count = db.Column(db.Integer, nullable=False, default=0)
    paused_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', backref=db.backref('calendar_series', lazy='dynamic',
                                                      cascade='all, delete-orphan'))

    @property
    def paused(self):
        return self.paused_at is not None

    def __repr__(self):
        return f'<CalendarSeries {self.id} user={self.user_id} refused={self.not_admitted_count}>'
