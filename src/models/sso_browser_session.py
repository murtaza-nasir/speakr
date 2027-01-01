"""Browser sessions started with an SSO sign-in, for OIDC back-channel logout.

At an SSO sign-in in the browser whose ID token has a ``sid`` claim (the
session of the identity provider), one row is stored and its id is added
to the login id that Flask-Login keeps in the session cookie and in the
remember-me cookie (src/auth/sso_logout.py). A logout token for that
``sid`` sets ``ended_at``, and from then on the cookies of that browser
sign nobody in (load_user in src/app.py). Rows are kept as long as a
remember-me cookie can live, then removed.

There is no foreign key: the rows of a deleted account are removed with
the others when they are old enough, and a row of another account never
signs anyone in, because the account id is compared too.
"""
from datetime import datetime

from src.database import db


class SSOBrowserSession(db.Model):
    __tablename__ = 'sso_browser_session'
    __table_args__ = (
        db.Index('ix_sso_browser_session_sid', 'sid'),
        db.Index('ix_sso_browser_session_user_id', 'user_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False)
    sid = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)

    def __repr__(self):
        return f'<SSOBrowserSession {self.id} user={self.user_id} ended={self.ended_at is not None}>'
