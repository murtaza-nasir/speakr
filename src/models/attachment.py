"""Files supplied by the owner of a recording, independent of its audio."""

from datetime import datetime
from uuid import uuid4

from src.database import db


class RecordingAttachment(db.Model):
    __tablename__ = 'recording_attachment'

    id = db.Column(db.String(32), primary_key=True, default=lambda: uuid4().hex)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='CASCADE'),
                             nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    file_size = db.Column(db.BigInteger, nullable=False)
    locator = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    recording = db.relationship('Recording', backref=db.backref(
        'attachments', cascade='all, delete-orphan', order_by=(created_at, id)))

    def to_dict(self):
        # A file is only addressable through the recording's access check.
        return {'id': self.id, 'filename': self.filename, 'file_size': self.file_size}
