"""A meeting bot sent to record a meeting for a user (src/services/meeting_bots/).

One row per bot. The row exists before any recording: the recording is
created when the provider has the audio ready, and its id is stored here.
The meeting URL can hold a passcode, so it is kept only while the bot is
active and cleared when the bot ends. The provider handle (the provider's id
of the bot) is never shown to a user or an administrator and never logged.
Ended rows are removed after RETENTION_DAYS. Migration 0013 adds the table
and its indexes to existing databases.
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
# How long a claimed webhook delivery is kept (service.purge): far beyond
# the 300-second freshness window a signed Attendee event must satisfy, so
# a delivery id is never forgotten while a replay of it could still pass.
WEBHOOK_DELIVERY_RETENTION_DAYS = 1


class MeetingBot(db.Model):
    __tablename__ = 'meeting_bot'
    __table_args__ = (
        db.Index('ix_meeting_bot_state', 'state'),
        db.Index('ix_meeting_bot_user_created', 'user_id', 'created_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    provider = db.Column(db.String(20), nullable=False)
    provider_handle = db.Column(db.String(500), nullable=True)
    platform = db.Column(db.String(20), nullable=False)
    meeting_url = db.Column(db.Text, nullable=True)
    bot_name = db.Column(db.String(100), nullable=False)
    title = db.Column(db.String(200), nullable=True)
    # JSON list of tag ids, applied to the recording.
    tag_ids = db.Column(db.Text, nullable=True)
    folder_id = db.Column(db.Integer, db.ForeignKey('folder.id', ondelete='SET NULL'), nullable=True)
    # Whether a chat notice is to be posted where the provider posts it after
    # the bot joined (Vexa on Meet). Cleared once it is posted.
    notice_pending = db.Column(db.Boolean, nullable=False, default=False)
    state = db.Column(db.String(20), nullable=False, default='joining')
    failure_reason = db.Column(db.String(40), nullable=True)
    started_at = db.Column(db.DateTime, nullable=True)
    recording_started_at = db.Column(db.DateTime, nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='SET NULL'), nullable=True)
    # The user's notes, written while the bot is in the meeting; they become
    # the notes of the recording (0014).
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    # Deleting a user deletes the user's bots (the database cascade covers
    # PostgreSQL; SQLite runs without foreign keys).
    user = db.relationship('User', backref=db.backref('meeting_bots', lazy='dynamic',
                                                      cascade='all, delete-orphan'))

    def tag_id_list(self):
        try:
            value = json.loads(self.tag_ids or '[]')
        except (TypeError, ValueError):
            return []
        return [v for v in value if isinstance(v, int)] if isinstance(value, list) else []

    def to_dict(self):
        """The bot as users see it: never the meeting URL or the provider handle."""
        return {
            'id': self.id,
            'platform': self.platform,
            'title': self.title,
            'bot_name': self.bot_name,
            'state': self.state,
            'failure_reason': self.failure_reason,
            'created_at': utc_iso(self.created_at),
            'recording_started_at': utc_iso(self.recording_started_at),
            'ended_at': utc_iso(self.ended_at),
            'recording_id': self.recording_id,
            'notes': self.notes or '',
        }

    def __repr__(self):
        return f'<MeetingBot {self.id} {self.platform} {self.state}>'


class MeetingBotWebhookDelivery(db.Model):
    """One provider webhook delivery already claimed (src/services/meeting_bots/).

    Attendee signs each delivery with its own idempotency_key; the service
    inserts a row for a delivery before acting on it, under a unique
    (provider, delivery_id), so the same delivery sent again is
    acknowledged and goes no further, in any process and after a restart.
    Rows are removed by service.purge once they are far older than the
    freshness window. The table comes from create_all() on every start
    (src/init_db.py), like the other model-only tables, so no numbered
    migration is needed; the unique constraint is plain SQLAlchemy and
    holds on SQLite and PostgreSQL alike.
    """

    __tablename__ = 'meeting_bot_webhook_delivery'
    __table_args__ = (
        db.UniqueConstraint('provider', 'delivery_id', name='uq_meeting_bot_webhook_delivery'),
    )

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(20), nullable=False)
    delivery_id = db.Column(db.String(200), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'<MeetingBotWebhookDelivery {self.provider} {self.delivery_id}>'
