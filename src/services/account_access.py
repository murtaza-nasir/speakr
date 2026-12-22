"""Ending the access that an account gave out: one owner.

Three events end access that existed before them:

    a password reset (email link, or an administrator for another account)
        The browser sessions and the API tokens end. A normal password change
        ends the sessions, and the tokens when the user asks for it.
    a first link to an external identity by email address (SSO, LDAP)
        Whoever registered the address first may be another person, so what
        that person could still use is ended: password, reset and verification
        links, sessions, API tokens, webhooks, push subscriptions and the
        connected calendar.

No function commits. Webhooks are disabled and kept, so that their owner can
turn them on again.
"""

import logging

from src.database import db

logger = logging.getLogger(__name__)


def revoke_api_tokens(user, **actor):
    """Delete every API token of user; returns how many there were."""
    from src.models import APIToken
    from src.services import audit
    tokens = APIToken.query.filter_by(user_id=user.id).all()
    for token in tokens:
        audit.record_in_tx('token.revoked', target_user_id=user.id, details={'token_id': token.id}, **actor)
        db.session.delete(token)
    return len(tokens)


def address_is_proven(user):
    """Whether the holder of the account has shown that the email address is theirs.

    email_verified alone is no proof: it is also set at registration while
    email verification is off. The time of the verification email is stored
    only when one was sent.
    """
    return bool(user.email_verified and user.email_verification_sent_at)


def end_access_before_link(user):
    """End everything that opens or reports on the account from before a link
    by email address to an external identity."""
    from src.models import PushSubscription, Webhook
    from src.services import login_lock
    from src.services.meeting_calendar import service as meeting_calendar

    user.password = None
    user.password_reset_token = None
    user.password_reset_sent_at = None
    user.email_verification_token = None
    user.end_all_sessions()
    login_lock.clear_failures(user.id)
    revoke_api_tokens(user, actor_kind='system')
    Webhook.query.filter_by(user_id=user.id, enabled=True).update(
        {Webhook.enabled: False}, synchronize_session='fetch')
    PushSubscription.query.filter_by(user_id=user.id).delete(synchronize_session='fetch')
    # It would go on sending bots to the meetings of the person who connected it.
    meeting_calendar.remove_connection(user, 'account_linked', actor_kind='system')
