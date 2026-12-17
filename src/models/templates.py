"""
TranscriptTemplate model for user-defined transcript formatting.

This module defines the TranscriptTemplate model for storing
custom templates for transcript formatting.
"""

from datetime import datetime
from src.database import db


class TranscriptTemplate(db.Model):
    """Stores user-defined templates for transcript formatting."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    template = db.Column(db.Text, nullable=False)
    description = db.Column(db.String(500), nullable=True)
    # Optional text written once above the rendered segments (e.g. WEBVTT).
    header = db.Column(db.Text, nullable=True)
    is_default = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships. foreign_keys is explicit because User also has FK columns
    # pointing back here (summary/chat timestamp template, #304), which would
    # otherwise make this join ambiguous.
    user = db.relationship('User', foreign_keys=[user_id], backref=db.backref('transcript_templates', lazy=True, cascade='all, delete-orphan'))

    def to_dict(self):
        """Convert model to dictionary representation."""
        return {
            'id': self.id,
            'name': self.name,
            'template': self.template,
            'description': self.description,
            'header': self.header,
            'is_default': self.is_default,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }
