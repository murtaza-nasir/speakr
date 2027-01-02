"""Directory identities whose Speakr account was deleted.

Deleting an LDAP-linked account removes only the local rows. Without a record
of the deletion, LDAP_AUTO_REGISTER would create the account again at the
next sign-in of the same directory entry. A row here is the durable local
block for that entry: src/auth/ldap_signin.py refuses the identity after the
directory accepted the password, before an account is created, linked or
updated. Rows are kept until an administrator removes them.
"""
from datetime import datetime

from src.database import db


class LDAPAccountRevocation(db.Model):
    __tablename__ = 'ldap_account_revocation'
    __table_args__ = (
        db.UniqueConstraint('ldap_id', name='uq_ldap_account_revocation_ldap_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    ldap_id = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def __repr__(self):
        return f'<LDAPAccountRevocation {self.ldap_id}>'
