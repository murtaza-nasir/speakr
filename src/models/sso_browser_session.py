"""Browser sessions started with an SSO sign-in, for OIDC back-channel logout.

At every SSO sign-in in the browser, one row is stored and its random key is
added to the login id that Flask-Login keeps in the session cookie and in the
remember-me cookie (src/auth/sso_logout.py). The row holds the ``sub`` of the
ID token and its ``sid`` claim (the session of the identity provider); when
the provider sends no ``sid``, ``sid`` is the empty string. A logout token for
that ``sid`` sets ``ended_at``, and from then on the cookies of that browser
sign nobody in (load_user in src/app.py). A logout token with ``sub`` alone
also ends rows with the empty string. Rows are kept as long as a remember-me
cookie can live, then removed. The key is random and not the row id, because
SQLite gives the id of a removed row to a later one.

There is no foreign key: the rows of a deleted account are removed with
the others when they are old enough, and a row of another account never
signs anyone in, because the account id is compared too.
"""
import secrets
from datetime import datetime

from src.database import db


def _new_key():
    return secrets.token_urlsafe(16)


class SSOBrowserSession(db.Model):
    __tablename__ = 'sso_browser_session'
    __table_args__ = (
        db.Index('ix_sso_browser_session_sid', 'sid'),
        db.Index('ix_sso_browser_session_user_id', 'user_id'),
        db.Index('ix_sso_browser_session_key', 'key', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False)
    key = db.Column(db.String(43), nullable=False, default=_new_key)
    sid = db.Column(db.String(255), nullable=False)
    # The sub of the ID token: the account can be unlinked from SSO later.
    subject = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)

    def __repr__(self):
        return f'<SSOBrowserSession {self.id} user={self.user_id} ended={self.ended_at is not None}>'
