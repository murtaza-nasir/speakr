"""The directory check: accounts of the LDAP directory follow the directory.

Every LDAP_SYNC_MINUTES minutes (default 60, 0 turns it off), while LDAP
sign-in is on, one process (src/config/startup.py, the election of
DIRECTORY_SYNC_OWNER_LOCK) reads the entry of every account that is linked
to the directory (``ldap_id``) with the service account:

- The name and email of the account, and its admin right under
  LDAP_ADMIN_GROUPS, follow the entry, as at an LDAP sign-in.
- An account whose entry is gone, outside LDAP_ALLOWED_GROUPS, or disabled
  (userAccountControl) or expired (accountExpires) in Active Directory is
  turned off: ``directory_disabled_at`` is set, its browser sessions end, its
  push subscriptions are removed, its queued webhook deliveries are refused,
  and the change is recorded as auth.ldap.disabled. Such an account cannot sign in or use a session while
  LDAP_ENABLED is true, and no meeting bot is sent for it. Its API tokens
  are kept and refused while the mark is set (src/utils/token_auth.py).
- An account that the check turned off is turned on again when its entry
  may sign in again, at the next check or at its next LDAP sign-in
  (auth.ldap.enabled). Its API tokens are then accepted again. When LDAP
  sign-in was turned off, the mark is removed at the next sign-in
  (forget_mark).

Never changed: accounts that are not linked to the directory, the last
administrator who can use the account, and the administrator of
ADMIN_USERNAME (account_approval.is_bootstrap_admin). Nothing at all changes
when the directory cannot be asked, or when its answer looks like a wrong
setting and not like people who left (_doubt): no entry of a turned-on
account is found, every turned-on account would be turned off (this also
holds for a single account), or administrators would lose their right while
no entry has any group.
"""

import logging
import os
from datetime import datetime

logger = logging.getLogger(__name__)

DEFAULT_MINUTES = 60
MAX_MINUTES = 7 * 24 * 60


def sync_minutes() -> int:
    """LDAP_SYNC_MINUTES: whole minutes between two checks; 0 is off."""
    value = os.environ.get("LDAP_SYNC_MINUTES")
    if value is None or not value.strip():
        return DEFAULT_MINUTES
    try:
        minutes = int(float(value))
    except (TypeError, ValueError, OverflowError):
        logger.warning("LDAP_SYNC_MINUTES %r is not a number; %d is used", value, DEFAULT_MINUTES)
        return DEFAULT_MINUTES
    return min(max(minutes, 0), MAX_MINUTES)


def is_due() -> bool:
    """Whether the check runs: LDAP sign-in on and LDAP_SYNC_MINUTES above 0."""
    from src.auth.ldap_signin import is_ldap_enabled
    return is_ldap_enabled() and sync_minutes() > 0


def enable_again(user) -> bool:
    """Turn on an account that the directory check turned off (no commit).
    Returns True when it was off."""
    from src.services import audit
    if user.directory_disabled_at is None:
        return False
    user.directory_disabled_at = None
    audit.record_in_tx('auth.ldap.enabled', actor_kind='system', target_user_id=user.id)
    logger.info("LDAP: user %s was turned on again; its directory entry may sign in", user.id)
    return True


def _protected(user) -> bool:
    from src.services.account_approval import is_bootstrap_admin, other_admins
    if is_bootstrap_admin(user):
        return True
    return bool(user.is_admin) and other_admins(user) == 0


def forget_mark(user) -> None:
    """After a sign-in while LDAP sign-in is off: the directory no longer
    decides about the account, so the mark of the check is removed and the
    API tokens are accepted again. Commits when there was a mark."""
    if user.directory_disabled_at is None or user.directory_disabled:
        return
    from src.database import db
    enable_again(user)
    db.session.commit()


# Why the check turns an account off, as written to the audit log, and in words
REASONS = {"gone": "gone from the directory", "not_allowed": "outside LDAP_ALLOWED_GROUPS",
           "disabled": "disabled in the directory", "expired": "past its expiry date in the directory"}


def _refusal(cfg, entry):
    """Why an account with this entry (None: gone) is turned off; None when it may sign in."""
    from src.auth import ldap_signin
    if entry is None:
        return "gone"
    if not ldap_signin.is_allowed(cfg, entry):
        return "not_allowed"
    if entry.disabled:
        return "disabled"
    return "expired" if entry.expired else None


def _doubt(cfg, users, found):
    """(code, explanation) when the answer of the directory looks like a wrong
    setting or unreadable attributes, so that nothing may be changed; else None."""
    on = [user for user in users if user.directory_disabled_at is None and not _protected(user)]
    if on and all(found.get(user.id) is None for user in on):
        return "none_found", ("no entry was found under LDAP_USER_BASE (check LDAP_USER_BASE and "
                              "LDAP_ID_ATTRIBUTE)")
    entries = [entry for entry in found.values() if entry is not None]
    admins = [user for user in on if user.is_admin and found.get(user.id) is not None]
    if cfg["admin_groups"] and admins and not any(entry.groups for entry in entries):
        return "no_groups", ("no entry has a group (check LDAP_GROUP_ATTRIBUTE and whether the service account "
                             "may read it)")
    if on and all(_refusal(cfg, found.get(user.id)) for user in on):
        return "all_refused", "every account would be turned off (check LDAP_ALLOWED_GROUPS)"
    return None


def disable(user, reason) -> bool:
    """Turn off an account for one of REASONS (no commit). Returns True when
    it was turned off."""
    from src.database import db
    from src.models import PushSubscription, Webhook, WebhookDelivery
    from src.services import audit
    from src.services.webhook_dispatch import DIRECTORY_DISABLED_ERROR

    if user.directory_disabled_at is not None:
        return False
    if _protected(user):
        logger.warning("LDAP directory check: user %s is %s, but it is the last administrator or the "
                       "administrator of ADMIN_USERNAME; the account stays on", user.id, REASONS[reason])
        return False
    user.directory_disabled_at = datetime.utcnow()
    user.end_all_sessions()
    PushSubscription.query.filter_by(user_id=user.id).delete(synchronize_session='fetch')
    hook_ids = [webhook_id for (webhook_id,) in db.session.query(Webhook.id).filter_by(user_id=user.id)]
    if hook_ids:
        WebhookDelivery.query.filter(
            WebhookDelivery.webhook_id.in_(hook_ids),
            WebhookDelivery.status.in_(('pending', 'failed')),
        ).update({
            'status': 'refused',
            'next_retry_at': None,
            'error_message': f'{DIRECTORY_DISABLED_ERROR}: {REASONS.get(reason, reason)}',
        }, synchronize_session='fetch')
    audit.record_in_tx('auth.ldap.disabled', actor_kind='system', target_user_id=user.id,
                       details={'reason': reason})
    db.session.flush()
    logger.info("LDAP directory check: user %s was turned off (%s)", user.id, reason)
    return True


def run(user_ids=None) -> dict:
    """One directory check. Commits. Returns counts, or the reason it was skipped.
    ``user_ids`` limits the check to these accounts (tests)."""
    from src.auth import ldap_signin
    from src.database import db
    from src.models import User

    if not ldap_signin.is_ldap_enabled():
        return {"skipped": "ldap_off"}
    cfg = ldap_signin.get_ldap_config()
    query = User.query.filter(User.ldap_id.isnot(None))
    if user_ids is not None:
        query = query.filter(User.id.in_(list(user_ids)))
    users = query.order_by(User.id).all()
    if not users:
        return {"accounts": 0, "disabled": 0, "enabled": 0}

    found = {}
    try:
        with ldap_signin.Directory(cfg) as directory:
            for user in users:
                entry = directory.find_id(user.ldap_id)
                if entry is not None and ldap_signin.group_rules_active(cfg) and cfg["nested_groups"]:
                    entry.groups = entry.groups | directory.nested_groups(entry)
                found[user.id] = entry
    except ldap_signin.LdapUnavailable as e:
        logger.error("LDAP directory check: the directory could not be asked, nothing was changed: %s", e)
        return {"skipped": "unavailable"}
    doubt = _doubt(cfg, users, found)
    if doubt:
        logger.error("LDAP directory check of %d accounts: nothing was changed, because %s",
                     len(users), doubt[1])
        return {"skipped": doubt[0]}

    stats = {"accounts": len(users), "disabled": 0, "enabled": 0, "admin_changed": 0}
    for user in users:
        entry = found.get(user.id)
        reason = _refusal(cfg, entry)
        try:
            # First and on its own: a name or email that cannot be stored
            # must not keep an account on.
            if reason and disable(user, reason):
                stats["disabled"] += 1
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.error("LDAP directory check: user %s was not turned off: %s", user.id, type(e).__name__)
        if entry is None:
            continue
        try:
            ldap_signin._update_profile(user, entry)
            db.session.commit()
            if ldap_signin.sync_admin(cfg, user, entry):
                stats["admin_changed"] += 1
            if not reason and enable_again(user):
                stats["enabled"] += 1
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.error("LDAP directory check: user %s was not updated: %s", user.id, type(e).__name__)
    logger.info("LDAP directory check: %(accounts)d accounts, %(disabled)d turned off, "
                "%(enabled)d turned on, %(admin_changed)d admin rights changed", stats)
    return stats
