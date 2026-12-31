"""Saved Ambrose chats and their messages.

A saved chat has one owner and is either about one recording
(kind='recording') or an Ask Ambrose conversation (kind='ask'). Messages keep
the model's raw Markdown and citation references, never rendered HTML.

The ids are never used again after a deletion (AUTOINCREMENT on SQLite, a
sequence on PostgreSQL): an answer can still be arriving for a deleted chat.
"""

from datetime import datetime

from src.database import db


class AmbroseChat(db.Model):
    __tablename__ = 'ambrose_chat'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                        nullable=False)
    kind = db.Column(db.String(16), nullable=False)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='CASCADE'),
                             nullable=True, index=True)
    title = db.Column(db.String(120), nullable=True)
    title_source = db.Column(db.String(8), nullable=False, default='auto')
    pinned = db.Column(db.Boolean, nullable=False, default=False)
    filters_json = db.Column(db.Text, nullable=True)
    memory = db.Column(db.Text, nullable=True)
    memory_start_seq = db.Column(db.Integer, nullable=True)
    context_usage = db.Column(db.Integer, nullable=True)
    citation_next = db.Column(db.Integer, nullable=False, default=1)
    stale_at = db.Column(db.DateTime, nullable=True)
    stale_reason = db.Column(db.String(32), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    last_activity_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    messages = db.relationship(
        'AmbroseChatMessage', backref='chat', lazy='dynamic',
        cascade='all, delete-orphan', order_by='AmbroseChatMessage.seq',
        passive_deletes=False)

    __table_args__ = (
        db.CheckConstraint("kind IN ('recording', 'ask')", name='ck_ambrose_chat_kind'),
        db.CheckConstraint(
            "(kind = 'recording' AND recording_id IS NOT NULL) OR "
            "(kind = 'ask' AND recording_id IS NULL)",
            name='ck_ambrose_chat_target'),
        db.CheckConstraint("title_source IN ('auto', 'user')", name='ck_ambrose_chat_title_source'),
        db.CheckConstraint(
            "stale_reason IS NULL OR stale_reason IN ('trim', 'transcription', 'edit')",
            name='ck_ambrose_chat_stale_reason'),
        db.Index('ix_ambrose_chat_user_kind_activity', 'user_id', 'kind', 'last_activity_at'),
        db.Index('ix_ambrose_chat_user_recording_activity', 'user_id', 'recording_id', 'last_activity_at'),
        db.Index('ix_ambrose_chat_user_pinned_activity', 'user_id', 'pinned', 'last_activity_at'),
        db.Index('ix_ambrose_chat_last_activity', 'last_activity_at'),
        {'sqlite_autoincrement': True},
    )


class AmbroseChatMessage(db.Model):
    __tablename__ = 'ambrose_chat_message'

    id = db.Column(db.Integer, primary_key=True)
    chat_id = db.Column(db.Integer, db.ForeignKey('ambrose_chat.id', ondelete='CASCADE'),
                        nullable=False)
    seq = db.Column(db.Integer, nullable=False)
    role = db.Column(db.String(10), nullable=False)
    content = db.Column(db.Text, nullable=False, default='')
    status = db.Column(db.String(16), nullable=False, default='complete')
    error_code = db.Column(db.String(40), nullable=True)
    thinking = db.Column(db.Text, nullable=True)
    steps_json = db.Column(db.Text, nullable=True)
    steps_label = db.Column(db.String(120), nullable=True)
    activity_summary = db.Column(db.String(240), nullable=True)
    agent_step_count = db.Column(db.Integer, nullable=True)
    keyword_search = db.Column(db.Boolean, nullable=False, default=False)
    sources_json = db.Column(db.Text, nullable=True)
    client_message_id = db.Column(db.String(64), nullable=True)
    # Names the run that may write this answer (src/services/ambrose_chat_stream.py)
    turn_token = db.Column(db.String(32), nullable=True)
    stop_requested = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    finished_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.UniqueConstraint('chat_id', 'seq', name='uq_ambrose_chat_message_seq'),
        db.UniqueConstraint('chat_id', 'client_message_id',
                            name='uq_ambrose_chat_message_client_id'),
        db.CheckConstraint("role IN ('user', 'assistant')", name='ck_ambrose_chat_message_role'),
        db.CheckConstraint(
            "status IN ('complete', 'streaming', 'stopped', 'interrupted', 'failed', 'truncated')",
            name='ck_ambrose_chat_message_status'),
        db.Index('ix_ambrose_chat_message_streaming', 'status', 'updated_at'),
        {'sqlite_autoincrement': True},
    )


class AmbroseChatRecording(db.Model):
    """A recording whose content was given to the model for a saved answer
    (src/services/ambrose_chat_access.py). The row outlives the recording (with
    the negative id), so recording_id is not a foreign key."""
    __tablename__ = 'ambrose_chat_recording'

    id = db.Column(db.Integer, primary_key=True)
    chat_id = db.Column(db.Integer, db.ForeignKey('ambrose_chat.id', ondelete='CASCADE'),
                        nullable=False, index=True)
    message_id = db.Column(db.Integer, db.ForeignKey('ambrose_chat_message.id', ondelete='CASCADE'),
                           nullable=False)
    recording_id = db.Column(db.Integer, nullable=False)
    # Whether the owner of the chat owned the recording when the answer was given
    owned = db.Column(db.Boolean, nullable=False)

    __table_args__ = (
        db.UniqueConstraint('message_id', 'recording_id', name='uq_ambrose_chat_recording'),
        db.Index('ix_ambrose_chat_recording_foreign', 'recording_id', 'owned'),
    )
