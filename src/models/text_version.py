"""An earlier version of a transcript, a summary or notes.

Written by src/services/version_history.py when the text is replaced, and
shown to the owner of the recording only.
"""

from datetime import datetime

from sqlalchemy.orm import deferred

from src.database import db


class TextVersion(db.Model):
    __tablename__ = 'text_version'

    # Increasing: a higher id is a newer version of the same text.
    id = db.Column(db.Integer, primary_key=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='CASCADE'), nullable=False, index=True)
    field = db.Column(db.String(16), nullable=False)
    # When the text was replaced, and when the same editing session last did.
    replaced_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    last_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    # What replaced it: codes of version_history.REASONS with commas, and who.
    reason = db.Column(db.String(64), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='SET NULL'), nullable=True, index=True)
    # The name of the API token, stored only for a token of the recording's owner.
    token_name = db.Column(db.String(100), nullable=True)
    # The newest version of a text is stored whole, an older one as the
    # changes that make it from the version after it. Both are compressed.
    is_whole = db.Column(db.Boolean, nullable=False, default=True)
    size = db.Column(db.Integer, nullable=False)
    data = deferred(db.Column(db.LargeBinary, nullable=False))

    user = db.relationship('User', foreign_keys=[user_id])
    recording = db.relationship('Recording', backref=db.backref('text_versions', cascade='all, delete-orphan',
                                                                order_by='TextVersion.id', lazy='select'))
