"""Administrator approval of accounts: the one owner of the rule.

An account with ``approved`` False is pending. While
registration_requires_approval is on, a pending account cannot be used: every
sign-in is refused, and so are the sessions and API tokens from before. A
pending administrator is not counted in the last-administrator checks. While
the setting is off, a pending account can be used like any other.
"""

SETTING = 'registration_requires_approval'


class ApprovalPending(PermissionError):
    """An external identity was matched to an account that is pending."""

    def __init__(self, user):
        super().__init__(f"user {user.id} is pending administrator approval")
        self.user = user


def approval_required() -> bool:
    """Whether administrator approval is required (read at every call)."""
    from src.utils import system_settings
    return bool(system_settings.get('registration_requires_approval'))


def approval_pending(user) -> bool:
    """Whether the account is refused because no administrator has approved it."""
    return not user.approved and approval_required()


def other_admins(user) -> int:
    """How many administrators besides ``user`` can use their account.

    An account that the directory check turned off (src/auth/ldap_sync.py)
    is not counted while LDAP_ENABLED is true."""
    from src.models import User
    query = User.query.filter(User.is_admin.is_(True), User.id != user.id)
    if approval_required():
        query = query.filter(User.approved.is_(True))
    from src.auth.ldap_signin import is_ldap_flag_on
    if is_ldap_flag_on():
        query = query.filter(User.directory_disabled_at.is_(None))
    return query.count()


def is_bootstrap_admin(user) -> bool:
    """Whether ``user`` is the administrator created from ADMIN_USERNAME and
    ADMIN_EMAIL at startup (scripts/docker_create_admin.py).

    The username must be ADMIN_USERNAME and, when ADMIN_EMAIL is set, the
    email address must be ADMIN_EMAIL, so that an account of the provider or
    the directory that took the same username is not mistaken for it. The
    admin right of this account is never taken by a group rule, and the
    directory check never turns it off: it is the way in when the provider
    or the directory is wrong."""
    import os
    from src.models import User
    username = (os.environ.get('ADMIN_USERNAME') or '').strip()
    if not username or user is None or user.username != username:
        return False
    email = User.normalize_email((os.environ.get('ADMIN_EMAIL') or '').strip())
    return not email or User.normalize_email(user.email) == email


def before_setting_change(key, value):
    """Called before an administrator saves System Setting ``key``.

    ``value`` is the cleaned text, or None when the saved value is cleared and
    .env applies again. Returns the response of a refusal, or None.

    The approval cannot be turned off with an API token. The administrator who turns the
    approval on is approved in the same transaction, because a pending
    administrator would be signed out by the change.
    """
    if key != SETTING:
        return None
    from flask_login import current_user
    from src.services import audit
    from src.utils import system_settings
    from src.utils.token_auth import browser_session_refusal
    required = system_settings.env_value(key) if value is None else value == 'true'
    if not required:
        return browser_session_refusal() if approval_required() else None
    if current_user.approved:
        return None
    refusal = browser_session_refusal()
    if refusal:
        return refusal
    current_user.approved = True
    audit.record_in_tx('admin.user.approval_changed', target_user_id=current_user.id,
                       details={'old': False, 'new': True})
    return None
