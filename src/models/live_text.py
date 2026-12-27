"""The draft text of a recording that is still running.

The recorder sends short pieces of sound while it records
(src/api/live_text.py). The text of each piece is kept here until the
recording is uploaded or discarded, or a day has passed (src/services/live_text.py). The draft is not part of a recording: it
is not searched, summarized, exported or shared.
"""

import uuid
from datetime import datetime

from src.database import db


class LiveText(db.Model):
    __tablename__ = 'live_text'

    # A UUID, as for a recorder session: an id cannot be guessed.
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    language = db.Column(db.String(20), nullable=True)
    # The highest piece number received. Pieces are numbered from 1.
    piece_count = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_seen_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    # The voices heard so far, as JSON: {label: {"seconds", "sum"}}, the sum of
    # the voice embeddings of the label. Removed with the draft.
    voices = db.Column(db.Text, nullable=True)
    # JSON {label: name} of the labels that match a saved voice profile.
    speaker_names = db.Column(db.Text, nullable=True)
    # A piece is at work until then (src/services/live_text.py).
    busy_until = db.Column(db.DateTime, nullable=True)
    # Set when the recording stops.
    ended_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', backref=db.backref('live_texts', cascade='all, delete-orphan'))
    segments = db.relationship('LiveTextSegment', backref='live_text', cascade='all, delete-orphan',
                               order_by='LiveTextSegment.id')


class LiveTextSegment(db.Model):
    __tablename__ = 'live_text_segment'

    # Increasing, so the id is also the cursor of a reader.
    id = db.Column(db.Integer, primary_key=True)
    live_text_id = db.Column(db.String(36), db.ForeignKey('live_text.id', ondelete='CASCADE'),
                             nullable=False, index=True)
    piece = db.Column(db.Integer, nullable=False)
    start_ms = db.Column(db.Integer, nullable=False)
    end_ms = db.Column(db.Integer, nullable=False)
    # SPEAKER_00 and so on, the same label for one voice in all pieces; None
    # when the voice is not known.
    speaker = db.Column(db.String(50), nullable=True)
    text = db.Column(db.Text, nullable=False)

    def to_dict(self):
        return {'id': self.id, 'start_time': self.start_ms / 1000, 'end_time': self.end_ms / 1000,
                'speaker': self.speaker, 'text': self.text}
