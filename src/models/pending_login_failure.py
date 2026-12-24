"""Failed LDAP sign-ins for directory entries that have no account yet.

A directory entry with no Speakr account has no LoginFailure row to count
on, so its wrong passwords are counted here, keyed by pending_key: the
SHA-256 hash built in src/auth/ldap_signin.py from the stable ID of the
entry and the client address. Neither the ID nor the address is stored in
plain text. When failed_count reaches the configured maximum, sign-ins for
that entry from that address are refused until locked_until and the count
starts again from zero, as for an account. A successful sign-in deletes the
row. Storing the rows in the database means every worker sees the same
count and the same lock.
"""
from datetime import datetime

from src.database import db


class PendingLoginFailure(db.Model):
    __tablename__ = 'pending_login_failure'
    __table_args__ = (
        db.UniqueConstraint('pending_key', name='uq_pending_login_failure_pending_key'),
    )

    id = db.Column(db.Integer, primary_key=True)
    pending_key = db.Column(db.String(64), nullable=False)
    failed_count = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'<PendingLoginFailure count={self.failed_count}>'
