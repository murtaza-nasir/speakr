import os
import re
from typing import Dict, Optional

from authlib.integrations.flask_client import OAuth
from flask import current_app

from src.database import db
from src.models import User
from src.utils.localization import translate
from src.utils.secret_env import secret_from_env

# Keep a single OAuth client instance
_oauth: Optional[OAuth] = None


def _str_to_bool(value: str) -> bool:
    return str(value or "").lower() == "true"


def _claim_is_truthy(value) -> bool:
    """Whether an OIDC claim should be treated as true.

    The spec says ``email_verified`` is a boolean, but some providers send it
    as a string ("true"/"false"). Accept both.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


def get_sso_config() -> Dict[str, Optional[str]]:
    """Load SSO configuration from environment variables."""
    return {
        "enabled": _str_to_bool(os.environ.get("ENABLE_SSO", "false")),
        "provider_name": os.environ.get("SSO_PROVIDER_NAME", "SSO"),
        "client_id": os.environ.get("SSO_CLIENT_ID"),
        "client_secret": secret_from_env("SSO_CLIENT_SECRET", None),
        "discovery_url": os.environ.get("SSO_DISCOVERY_URL"),
        "expected_issuer": (os.environ.get("SSO_EXPECTED_ISSUER") or "").strip() or None,
        "redirect_uri": os.environ.get("SSO_REDIRECT_URI"),
        "auto_register": _str_to_bool(os.environ.get("SSO_AUTO_REGISTER", "true")),
        "allowed_domains": os.environ.get("SSO_ALLOWED_DOMAINS"),
        "username_claim": os.environ.get("SSO_DEFAULT_USERNAME_CLAIM", "preferred_username"),
        "name_claim": os.environ.get("SSO_DEFAULT_NAME_CLAIM", "name"),
        "disable_password_login": _str_to_bool(os.environ.get("SSO_DISABLE_PASSWORD_LOGIN", "false")),
        # When true, an SSO login whose email claim is not marked verified is
        # refused before that email is used to link to (or provision) a local
        # account. Secure by default (true): otherwise a malicious or
        # misconfigured IdP — or a public IdP where a user can set an arbitrary
        # email claim — could take over a local account by asserting its email
        # (GHSA-w4q5-3526-j82j). Set SSO_REQUIRE_VERIFIED_EMAIL=false ONLY for a
        # trusted IdP that does not send an email_verified claim.
        "require_verified_email": _str_to_bool(os.environ.get("SSO_REQUIRE_VERIFIED_EMAIL", "true")),
        # Move an account that is linked to another SSO subject to the subject
        # of a sign-in with the same email address: for the change to another
        # identity provider, and to be turned off after it.
        "relink_by_email": _str_to_bool(os.environ.get("SSO_RELINK_BY_EMAIL", "false")),
        # Group rules (#839, src/auth/sso_groups.py) and the scopes of the
        # authorization request. All unset: no group rule, the default scopes.
        "groups_claim": os.environ.get("SSO_GROUPS_CLAIM", "groups"),
        "allowed_groups": os.environ.get("SSO_ALLOWED_GROUPS"),
        "admin_groups": os.environ.get("SSO_ADMIN_GROUPS"),
        "scopes": sso_scopes(os.environ.get("SSO_SCOPES")),
    }


DEFAULT_SCOPES = "openid email profile"


def sso_scopes(value: Optional[str]) -> str:
    """The scope of the authorization request from SSO_SCOPES.

    Names are separated by spaces or commas. ``openid`` is always sent, and
    an empty value gives the default."""
    names = []
    for name in str(value or "").replace(",", " ").split():
        if name not in names:
            names.append(name)
    if not names:
        return DEFAULT_SCOPES
    if "openid" not in names:
        names.insert(0, "openid")
    return " ".join(names)


def is_sso_enabled() -> bool:
    cfg = get_sso_config()
    return bool(
        cfg["enabled"]
        and cfg["client_id"]
        and cfg["client_secret"]
        and cfg["discovery_url"]
        and cfg["redirect_uri"]
    )


def normalize_issuer(value) -> Optional[str]:
    """An issuer without a trailing slash, or None when it is empty."""
    if not isinstance(value, str):
        return None
    return value.strip().rstrip("/") or None


def configured_issuer(cfg: Optional[Dict] = None) -> Optional[str]:
    """The configured issuer, without fetching anything over the network.

    SSO_EXPECTED_ISSUER is authoritative. Without it, the issuer of a cached
    discovery document of the same provider is used, else the issuer that the
    standard discovery URL stands for.
    """
    cfg = cfg if cfg is not None else get_sso_config()
    pinned = normalize_issuer(cfg.get("expected_issuer"))
    if pinned:
        return pinned
    from src.auth import sso_access_tokens
    return sso_access_tokens.configured_issuer(cfg)


def resolve_sso_issuer(claims: Optional[Dict], cfg: Optional[Dict] = None) -> Optional[str]:
    """The issuer of a verified SSO sign-in.

    The ``iss`` of the claim set wins, then SSO_EXPECTED_ISSUER and the
    configured discovery identity. No request is made to the provider here.
    """
    cfg = cfg if cfg is not None else get_sso_config()
    claimed = normalize_issuer((claims or {}).get("iss"))
    if claimed:
        return claimed
    return configured_issuer(cfg)


def sso_identity_matches(user: User, provider: Optional[str], issuer: Optional[str]) -> bool:
    """Whether ``user`` may be the account of this provider and issuer.

    Accounts created before these values were recorded keep working: a NULL
    provider or issuer is not a mismatch and is filled at the next sign-in.
    A recorded value must equal the current one (issuers without a trailing
    slash).
    """
    recorded_provider = (user.sso_provider or "").strip()
    if recorded_provider and recorded_provider != (provider or "").strip():
        return False
    recorded_issuer = normalize_issuer(user.sso_issuer)
    if recorded_issuer is not None:
        return recorded_issuer == normalize_issuer(issuer)
    return True


def init_sso_client(app) -> Optional[OAuth]:
    """Initialize OAuth client if SSO is enabled."""
    global _oauth
    if not is_sso_enabled():
        return None

    if _oauth:
        return _oauth

    cfg = get_sso_config()
    if not cfg["require_verified_email"]:
        app.logger.warning(
            "SSO_REQUIRE_VERIFIED_EMAIL=false: SSO logins are accepted even when the "
            "IdP does not mark the email claim as verified. Use this only with a "
            "trusted IdP that omits email_verified; otherwise a malicious or "
            "misconfigured IdP can take over local accounts by asserting their email."
        )
    oauth = OAuth(app)
    oauth.register(
        name="sso",
        server_metadata_url=cfg["discovery_url"],
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        client_kwargs={
            "scope": cfg["scopes"],
            # PKCE (RFC 7636). Authlib derives the verifier per login and
            # sends code_challenge/code_challenge_method on the authorize
            # request; IdPs that enforce PKCE for confidential clients
            # (kanidm by default, Keycloak and Authentik when configured)
            # otherwise refuse the login before the callback.
            "code_challenge_method": "S256",
        },
    )
    _oauth = oauth
    app.logger.info("SSO client initialized with discovery URL %s", cfg["discovery_url"])
    return _oauth


def get_sso_client() -> Optional[OAuth]:
    """Return initialized OAuth client or None."""
    return _oauth


def resolve_userinfo(oauth, token) -> Dict:
    """Resolve the full OIDC claim set for a login.

    Authlib exposes the ID token claims as ``token['userinfo']``, but many
    IdPs (Keycloak, Azure AD, LemonLDAP::NG) only publish ``email``, ``name``
    and ``preferred_username`` at the UserInfo endpoint, not inside the ID
    token. When any claim we consume is missing from the ID token, fetch the
    endpoint and use its claims only to fill gaps: claims already present in
    the (signature-verified) ID token take precedence, so the endpoint cannot
    elevate e.g. ``email_verified`` from false to true. An empty string in
    the ID token counts as a gap. ``email_verified`` is only taken together
    with the address it is about (fill_from_userinfo). Endpoint claims are discarded if their
    ``sub`` does not match the ID token's (OIDC Core 5.3.2).
    """
    cfg = get_sso_config()
    claims = dict(token.get("userinfo") or {})
    wanted = ("email", cfg["username_claim"] or "preferred_username", cfg["name_claim"] or "name")
    groups_needed = _group_claim_missing(claims)
    if claims and all(claims.get(c) for c in wanted) and not groups_needed:
        return claims

    try:
        endpoint_claims = dict(oauth.sso.userinfo(token=token))
    except Exception as e:
        if groups_needed:
            # Without the endpoint the groups are unknown. Going on would
            # read them as none and take the admin right away (#839).
            raise GroupClaimUnavailable(f"the UserInfo endpoint call failed: {type(e).__name__}")
        current_app.logger.warning(
            "SSO UserInfo endpoint call failed, falling back to ID token claims: %s", e
        )
        return claims

    if groups_needed and claims.get("sub") and endpoint_claims.get("sub") != claims["sub"]:
        raise GroupClaimUnavailable("the 'sub' of the UserInfo endpoint does not match the ID token")
    if claims.get("sub") and endpoint_claims.get("sub") and claims["sub"] != endpoint_claims["sub"]:
        current_app.logger.warning(
            "SSO UserInfo 'sub' does not match ID token 'sub'; ignoring endpoint claims"
        )
        return claims

    return fill_from_userinfo(claims, endpoint_claims)


def fill_from_userinfo(claims: Dict, info: Dict) -> Dict:
    """The claims of a token, with its gaps (absent, null, empty) filled from
    the UserInfo endpoint.

    ``email_verified`` is a statement about the ``email`` next to it. When the
    token has an address, the statement of the endpoint counts only for the
    same address. When the address comes from the endpoint, a statement there
    that it is not verified counts, whatever the token says."""
    def address(source):
        value = source.get("email")
        return User.normalize_email(value) if isinstance(value, str) and value.strip() else None

    merged = {k: v for k, v in info.items() if v is not None}
    merged.update({k: v for k, v in claims.items() if v is not None and v != ""})
    own, other = address(claims), address(info)
    if own is not None:
        if claims.get("email_verified") in (None, "") and other != own:
            merged.pop("email_verified", None)
    elif other is not None and info.get("email_verified") not in (None, "") \
            and not _claim_is_truthy(info["email_verified"]):
        merged["email_verified"] = info["email_verified"]
    return merged


class GroupClaimUnavailable(Exception):
    """A group rule is set, the ID token has no group claim, and the UserInfo
    endpoint could not supply it. The sign-in is refused."""


def _group_claim_missing(claims: Dict) -> bool:
    """True when a group rule is set and the ID token has no group claim, so
    the UserInfo endpoint is asked for it (#839)."""
    from src.auth import sso_groups
    return sso_groups.claim_is_missing(claims)


def is_domain_allowed(email: Optional[str]) -> bool:
    """Check if email domain is allowed for auto-registration."""
    if not email:
        return False
    cfg = get_sso_config()
    domains_env = cfg["allowed_domains"]
    if not domains_env:
        return True  # no restriction

    allowed = [d.strip().lower() for d in domains_env.split(",") if d.strip()]
    if not allowed:
        return True

    parts = email.lower().rsplit("@", 1)
    if len(parts) != 2:
        return False
    domain = parts[1]
    return domain in allowed


def _sanitize_username(candidate: str) -> str:
    sanitized = re.sub(r"[^a-zA-Z0-9._-]", "", candidate or "")
    return sanitized or "user"


def generate_unique_username(preferred: Optional[str]) -> str:
    """Generate a unique username based on preferred value."""
    base = _sanitize_username(preferred or "user")
    base = base[:20]

    suffix = 0
    candidate = base
    while User.query.filter_by(username=candidate).first():
        suffix += 1
        candidate = f"{base[:18]}{suffix:02d}"
    return candidate


def new_external_user(*, preferred_username: Optional[str], email: str, name: Optional[str],
                      **identity) -> User:
    """A new account for an identity of SSO or of the LDAP directory
    (src/auth/ldap_signin.py): no local password, a unique username, the
    default quota and the defaults of a new user. ``identity`` holds the
    columns that link the account (sso_provider and sso_subject, or ldap_id).
    The caller adds the account to the session and commits."""
    user = User(
        username=generate_unique_username(preferred_username),
        email=email,
        password=None,
        name=name,
        **identity,
    )
    from src.services.account_approval import approval_required
    user.approved = not approval_required()
    from src.services.storage_quota import default_quota_mb
    user.storage_quota_mb = default_quota_mb()
    from src.services.user_defaults import apply_new_user_defaults
    apply_new_user_defaults(user)
    return user


def record_object_id(user: User, claims: Dict) -> None:
    """Store the ``<tid>:<oid>`` key of an SSO sign-in on the user.

    Only Microsoft Entra ID sends both claims. A key left from an earlier
    identity is removed when the sign-in has no key, so it cannot match an
    access token of another provider. The caller has verified the sign-in, so
    a key held by another account is moved to this one.
    """
    from src.auth.sso_access_tokens import object_key
    key = object_key(claims)
    if key is None:
        if user.sso_object_id is not None:
            current_app.logger.info(
                "SSO object ID removed from user %s: the sign-in has no object ID", user.id)
            user.sso_object_id = None
        return
    if user.sso_object_id == key:
        return
    other = User.query.filter(User.sso_object_id == key, User.id != user.id).first()
    if other is not None:
        current_app.logger.info("SSO object ID moved from user %s to user %s", other.id, user.id)
        other.sso_object_id = None
        db.session.flush()
    user.sso_object_id = key


def _link_by_email(user: User, subject: str, claims: Dict, cfg: Dict) -> None:
    """Link an account that was found by its email address (no commit).

    Refused for an account of the LDAP directory, which would get a second way
    in that bypasses the directory, and for an account that is linked to
    another SSO identity. The second case is allowed when the Entra object ID
    is the same for the same provider and issuer (the subject changes with a
    new app registration), and with SSO_RELINK_BY_EMAIL=true for a move to
    another identity provider.

    Whoever registered the address may be another person than the one who now
    signs in. Access from before a first link ends, except when the address
    was proven by a verification email and for an administrator, a right that
    nobody can register for.
    """
    from src.auth.ldap_signin import is_ldap_managed
    from src.auth.sso_access_tokens import object_key
    from src.services import audit
    from src.services.account_access import address_is_proven, end_access_before_link

    if is_ldap_managed(user):
        raise PermissionError(translate('server.sso.accountOfDirectory'))
    provider = cfg["provider_name"]
    issuer = resolve_sso_issuer(claims, cfg)
    if user.sso_subject:
        key = object_key(claims)
        same_person = (key is not None and user.sso_object_id == key
                       and sso_identity_matches(user, provider, issuer))
        if not same_person and not cfg["relink_by_email"]:
            current_app.logger.warning(
                "SSO sign-in refused: user %s is linked to another SSO identity (SSO_RELINK_BY_EMAIL)", user.id)
            raise PermissionError(translate('server.sso.linkedToOtherIdentity'))
    elif not user.is_admin and not address_is_proven(user):
        end_access_before_link(user)
        current_app.logger.info("SSO: user %s was linked by email address; the password, sessions and API "
                                "tokens from before the link were removed", user.id)
    user.sso_provider = provider
    user.sso_issuer = issuer
    user.sso_subject = subject
    audit.record_in_tx('auth.sso.linked', actor_kind='system', target_user_id=user.id)


def create_or_update_sso_user(userinfo: Dict[str, str]) -> User:
    """Create or update a user from SSO (OIDC) claims.

    An account linked to a subject of another provider or issuer is not the
    account of this sign-in; such a collision is refused unless the verified
    email relink policy applies through the email link path.

    Raises ApprovalPending for a known account that is pending administrator
    approval, before the account is linked or changed. A new account is
    created and returned; the caller refuses the sign-in.
    """
    from src.services.account_approval import ApprovalPending, approval_pending
    cfg = get_sso_config()
    subject = userinfo.get("sub")
    email = User.normalize_email(userinfo.get("email"))
    username_claim = cfg["username_claim"]
    name_claim = cfg["name_claim"]
    provider = cfg["provider_name"]
    issuer = resolve_sso_issuer(userinfo, cfg)

    if not subject:
        raise ValueError(translate('server.sso.missingSubject'))

    subject_user = User.query.filter_by(sso_subject=subject).first()
    subject_matches = (subject_user is not None
                       and sso_identity_matches(subject_user, provider, issuer))

    if subject_user is not None and not subject_matches:
        # The same subject belongs to another provider or issuer. Only the
        # verified-email relink policy may move that account to this identity,
        # through the email link path below, and only when the email is the
        # account's own.
        email_user = User.find_by_email(email) if email else None
        same_email = email_user is not None and email_user.id == subject_user.id
        if not (same_email and cfg["relink_by_email"]):
            current_app.logger.warning(
                "SSO sign-in refused: user %s has subject %r for another provider or issuer",
                subject_user.id, subject)
            raise PermissionError(translate('server.sso.linkedToOtherIdentity'))

    if not cfg["auto_register"] and subject_user is None:
        raise PermissionError(translate('server.sso.autoRegistrationDisabled'))

    if email and not is_domain_allowed(email):
        raise PermissionError(translate('server.sso.domainNotAllowed'))

    # Existing by subject — already linked, so no email trust is involved.
    # This path is unaffected by require_verified_email (an already-linked user
    # keeps logging in even if the IdP omits email_verified). A row from
    # before provider/issuer recording is backfilled here.
    if subject_matches:
        user = subject_user
        if user.directory_disabled:
            raise PermissionError(translate('server.sso.accountDisabled'))
        if approval_pending(user):
            raise ApprovalPending(user)
        user.sso_provider = provider
        user.sso_issuer = issuer
        _update_profile_fields(user, userinfo, name_claim)
        record_object_id(user, userinfo)
        db.session.commit()
        return user

    # From here the email claim is used to LINK to an existing local account or
    # to PROVISION a new one. When require_verified_email is on, refuse an
    # unverified email so a malicious/misconfigured IdP can't take over an
    # account (or provision under someone else's address) by asserting it.
    if email and cfg["require_verified_email"] and not _claim_is_truthy(userinfo.get("email_verified")):
        raise PermissionError(translate('server.sso.emailNotVerified'))

    # Existing by email: attach SSO
    if email:
        existing_email_user = User.find_by_email(email)
        if existing_email_user:
            if existing_email_user.directory_disabled:
                raise PermissionError(translate('server.sso.accountDisabled'))
            if approval_pending(existing_email_user):
                raise ApprovalPending(existing_email_user)
            _link_by_email(existing_email_user, subject, userinfo, cfg)
            _update_profile_fields(existing_email_user, userinfo, name_claim)
            record_object_id(existing_email_user, userinfo)
            db.session.commit()
            return existing_email_user

    # Create new user
    preferred_username = userinfo.get(username_claim) or (email.split("@")[0] if email else None)
    name_value = userinfo.get(name_claim) if name_claim else userinfo.get("name")

    user = new_external_user(
        preferred_username=preferred_username,
        email=email or f"{subject}@placeholder.local",
        name=name_value,
        sso_provider=provider,
        sso_issuer=issuer,
        sso_subject=subject,
    )
    db.session.add(user)
    record_object_id(user, userinfo)
    db.session.commit()
    return user


def _update_profile_fields(user: User, userinfo: Dict[str, str], name_claim: Optional[str]) -> None:
    """Update optional profile fields from SSO claims."""
    if not user.email and userinfo.get("email"):
        user.email = User.normalize_email(userinfo["email"])
    if name_claim and userinfo.get(name_claim):
        user.name = userinfo[name_claim]


def update_user_profile_from_claims(user: User, userinfo: Dict[str, str]) -> None:
    """Expose profile update for external callers (e.g., account linking)."""
    cfg = get_sso_config()
    _update_profile_fields(user, userinfo, cfg["name_claim"])


