"""Access control and administrator mapping from an OIDC group claim (#839).

Three settings from ``.env`` (read through ``get_sso_config``):

- ``SSO_GROUPS_CLAIM`` (default ``groups``) names the claim that lists the
  groups of the user. The claim is looked up by its literal name first, so a
  namespaced claim such as ``https://example.com/groups`` works, and then as a
  dotted path, such as ``realm_access.roles`` (Keycloak).
- ``SSO_ALLOWED_GROUPS``: when set, an SSO identity is accepted only when it
  is in at least one listed group.
- ``SSO_ADMIN_GROUPS``: when set, the admin right of the account follows the
  membership at each SSO sign-in.

With both lists unset nothing here has any effect.

The claim is accepted as a list of strings or as one string (one group). A
string is never split: group names contain spaces and commas. Values are
compared as a whole, after trimming: Microsoft Entra ID sends object IDs,
Keycloak can send paths such as ``/staff/admins``. Letter case is ignored for
SSO_ALLOWED_GROUPS. It counts for SSO_ADMIN_GROUPS: at a provider where people
can create groups, ``speakr-admins`` can be a group that anyone made next to
``Speakr-Admins``.

A missing claim counts as membership in no group, so SSO_ALLOWED_GROUPS
refuses and SSO_ADMIN_GROUPS removes the admin right. Microsoft Entra ID
leaves ``groups`` out for a user in too many groups and sends
``_claim_names`` (or ``hasgroups``) in its place; that case is named in the
log.

Membership is checked when an identity signs in or presents an SSO access
token. A running session and stored API tokens are not checked again.
"""

import logging

logger = logging.getLogger(__name__)

MISSING = None


def _names(value):
    """A comma-separated setting as a tuple of trimmed, non-empty names."""
    return tuple(part.strip() for part in str(value or "").split(",") if part.strip())


def _fold(name):
    return name.casefold()


def matches(groups, configured):
    """Whether one of ``groups`` (the claim) is one of ``configured`` (a
    setting). Letter case is ignored."""
    wanted = {_fold(name) for name in configured}
    return any(_fold(group) in wanted for group in groups)


def claim_name():
    from src.auth.sso import get_sso_config
    return (get_sso_config().get("groups_claim") or "").strip() or "groups"


def allowed_groups():
    from src.auth.sso import get_sso_config
    return _names(get_sso_config().get("allowed_groups"))


def admin_groups():
    from src.auth.sso import get_sso_config
    return _names(get_sso_config().get("admin_groups"))


def rules_active():
    """True when SSO_ALLOWED_GROUPS or SSO_ADMIN_GROUPS is set."""
    return bool(allowed_groups() or admin_groups())


def _lookup(claims, name):
    """The value of a claim: the literal key, else the dotted path.

    At each level the longest key that matches is taken, so a key that has a
    dot itself (``resource_access.my.client.roles``) is found too."""
    if not isinstance(claims, dict) or not name:
        return MISSING
    if name in claims:
        return claims[name]
    parts = name.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        head = ".".join(parts[:cut])
        if isinstance(claims.get(head), dict):
            value = _lookup(claims[head], ".".join(parts[cut:]))
            if value is not MISSING:
                return value
    return MISSING


def read_groups(claims, name=None):
    """The groups of a claim set as a frozenset, or None when the claim is
    missing (absent, null, or neither a list nor a string)."""
    value = _lookup(claims, name or claim_name())
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return MISSING
    return frozenset(item.strip() for item in value if isinstance(item, str) and item.strip())


def is_overage(claims, name=None):
    """True for the Microsoft Entra ID shape of a user in too many groups:
    the claim is named in ``_claim_names``, or ``hasgroups`` is set."""
    if not isinstance(claims, dict):
        return False
    sources = claims.get("_claim_names")
    if isinstance(sources, dict) and (name or claim_name()) in sources:
        return True
    return claims.get("hasgroups") in (True, "true")


def claim_is_missing(claims):
    """True when group rules are set and the claim set has no group claim.
    Used to decide whether the UserInfo endpoint is asked for it."""
    return rules_active() and read_groups(claims) is MISSING


def _missing_reason(claims, name):
    if is_overage(claims, name):
        return (f"the {name!r} claim was left out because the user is in too many groups "
                "(_claim_names or hasgroups is present, as Microsoft Entra ID sends); limit the "
                "claim to groups assigned to the application, or use app roles with "
                "SSO_GROUPS_CLAIM=roles")
    return f"the {name!r} claim (SSO_GROUPS_CLAIM) is missing"


def is_allowed(claims, where="SSO sign-in", level=logging.WARNING):
    """Whether SSO_ALLOWED_GROUPS lets this claim set in. The reason of a
    refusal is logged at ``level`` with the subject, never with the token."""
    allowed = allowed_groups()
    if not allowed:
        return True
    name = claim_name()
    subject = claims.get("sub") if isinstance(claims, dict) else None
    groups = read_groups(claims, name)
    if groups is MISSING:
        logger.log(level, "%s refused for subject %s: %s", where, subject, _missing_reason(claims, name))
        return False
    if matches(groups, allowed):
        return True
    logger.log(level, "%s refused for subject %s: none of the %d values of the %r claim is in "
               "SSO_ALLOWED_GROUPS", where, subject, len(groups), name)
    logger.debug("Values of the %r claim for subject %s: %s", name, subject, sorted(groups))
    return False


def sync_admin(user, claims, *, commit=True):
    """Set the admin right of ``user`` from SSO_ADMIN_GROUPS and commit,
    unless ``commit`` is false.

    Nothing changes when the setting is unset. The admin right is never
    taken from the last administrator or from the administrator of
    ADMIN_USERNAME. Returns True when it changed."""
    admins = admin_groups()
    if not admins:
        return False
    name = claim_name()
    groups = read_groups(claims, name)
    if groups is MISSING:
        logger.warning("SSO admin mapping for user %s: %s; the user is treated as outside "
                       "SSO_ADMIN_GROUPS", user.id, _missing_reason(claims, name))
        groups = frozenset()
    wanted = bool(groups.intersection(admins))
    if not wanted and matches(groups, admins):
        logger.warning("SSO admin mapping for user %s: a group differs from SSO_ADMIN_GROUPS only in "
                       "letter case and does not count; write the name as the provider sends it", user.id)
    return set_admin_from_membership(user, wanted,
                                     source="sso_groups", label="SSO", setting="SSO_ADMIN_GROUPS",
                                     commit=commit)


def set_admin_from_membership(user, wanted, *, source, label, setting, commit=True):
    """Give or take the admin right of ``user`` and commit, unless ``commit``
    is false (then the changes are flushed and the caller commits).

    ``wanted`` says whether the identity is in the administrator groups.
    The admin right is never taken from the last administrator who can use
    the account, nor from the bootstrap administrator of ADMIN_USERNAME
    (account_approval.is_bootstrap_admin). Shared by
    SSO_ADMIN_GROUPS and LDAP_ADMIN_GROUPS (src/auth/ldap_signin.py);
    ``source`` is written to the audit event, ``label`` and ``setting`` to
    the log. Returns True when the right changed."""
    from src.database import db
    from src.services import audit
    from src.services.account_approval import is_bootstrap_admin, other_admins

    wanted = bool(wanted)
    current = bool(user.is_admin)
    if wanted == current:
        return False
    if current and not wanted:
        if is_bootstrap_admin(user):
            logger.warning("%s admin mapping: user %s is outside %s but is the administrator of "
                           "ADMIN_USERNAME; the admin right was kept", label, user.id, setting)
            return False
        if other_admins(user) == 0:
            logger.warning("%s admin mapping: user %s is outside %s but is the last "
                           "administrator; the admin right was kept", label, user.id, setting)
            return False
    user.is_admin = wanted
    audit.record_in_tx("admin.user.role_changed", actor_kind="system", target_user_id=user.id,
                       details={"old": current, "new": wanted, "source": source})
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    logger.info("%s admin mapping: admin right %s user %s", label,
                "given to" if wanted else "taken from", user.id)
    return True
