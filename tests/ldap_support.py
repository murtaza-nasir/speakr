"""Shared harness for the LDAP sign-in tests.

tests/test_ldap_signin.py runs against a directory in memory and
tests/test_ldap_real_server.py against a real server. The scenarios stay
in their own files; only the harness both files duplicated lives here.
"""

from src.api.auth import authenticate_password_credentials, password_sign_in_method
from src.app import app, db
from src.models import APIToken, User

LDAP_NAMES = [
    "LDAP_ENABLED", "LDAP_URL", "LDAP_START_TLS", "LDAP_TLS_VERIFY", "LDAP_CA_CERT_PATH",
    "LDAP_ALLOW_PLAINTEXT", "LDAP_BIND_DN", "LDAP_BIND_PASSWORD", "LDAP_USER_BASE", "LDAP_USER_FILTER",
    "LDAP_ID_ATTRIBUTE", "LDAP_EMAIL_ATTRIBUTE", "LDAP_NAME_ATTRIBUTE", "LDAP_USERNAME_ATTRIBUTE",
    "LDAP_GROUP_ATTRIBUTE", "LDAP_GROUP_BASE", "LDAP_ALLOWED_GROUPS", "LDAP_ADMIN_GROUPS",
    "LDAP_NESTED_GROUPS", "LDAP_AUTO_REGISTER", "LDAP_LINK_BY_EMAIL", "LDAP_TIMEOUT", "LDAP_SYNC_MINUTES",
]


def clear_ldap_env(monkeypatch):
    for name in LDAP_NAMES:
        monkeypatch.delenv(name, raising=False)


def sign_in(login, password, address):
    """(user id or None, refusal, method) of one password sign-in."""
    with app.test_request_context(environ_base={"REMOTE_ADDR": address}):
        user, refusal = authenticate_password_credentials(login, password, allow_username=True)
        return (user.id if user is not None else None), refusal, password_sign_in_method()


def get_user(uid):
    with app.app_context():
        db.session.rollback()
        return db.session.get(User, uid)


def remove_accounts(domain, *, with_tokens=False):
    """Delete the accounts whose address matches `domain`, with their API
    tokens when `with_tokens` is set. The caller rolls back before the call
    and commits after it."""
    for user in User.query.filter(User.email.like(domain)).all():
        if with_tokens:
            APIToken.query.filter_by(user_id=user.id).delete()
        db.session.delete(user)
