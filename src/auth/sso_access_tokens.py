"""SSO access tokens as API credentials.

Apps that sign their users in with the same OIDC provider as Speakr (Open
WebUI in its "System OAuth" mode, mailr) can send that user's access token as
``Authorization: Bearer <access token>``. When the feature is on, such a token
is accepted on the API like a scoped API token whose scopes are
``SSO_API_SCOPES``. ``POST /api/v1/tokens/exchange`` trades one for a normal
API token, for apps that work in the background.

Only JWT access tokens are supported; opaque tokens would need the provider's
introspection endpoint. Every check below is required, and any failure gives
the same 401 as an invalid API token; the reason is logged at INFO, never the
token itself.

- ``alg`` is one of ALLOWED_ALGORITHMS (asymmetric only; never ``none`` or HS*).
- The signature is checked against the JWKS from the discovery document's
  ``jwks_uri``. No URL from the token (``jku``, ``x5u``) is ever fetched.
- ``iss`` equals the discovery document's issuer. With
  ``SSO_EXPECTED_ISSUER`` set, a discovery document that names another
  issuer is refused.
- ``exp`` is in the future; ``nbf`` and ``iat`` are not in the future (with
  CLOCK_LEEWAY seconds of leeway).
- The client is in SSO_API_ALLOWED_CLIENTS. For an RFC 9068 access token
  (header ``typ`` ``at+jwt``, as Pocket ID issues) the client is the required
  ``client_id`` claim; ``aud`` there is the granted audience, often only the
  issuer. For any other JWT the client is named by ``aud`` (string or list)
  or ``azp``, and a token carrying ``nonce`` or ``at_hash`` is refused as an
  ID token.
- ``sub`` belongs to an existing, active user linked by SSO (``sso_subject``).
  With SSO_API_SUBJECT_CLAIM=oid, a token whose ``sub`` matches nobody is
  matched by its ``tid`` and ``oid`` claims (Microsoft Entra ID) against the
  ``sso_object_id`` stored at the user's SSO sign-in. Entra makes ``sub``
  pairwise per application, so an access token for an API can carry another
  ``sub`` than the ID token of Speakr's sign-in; ``oid`` is the same for every
  application in a tenant. Nobody is registered here, and email is never used
  to match.
- With SSO_ALLOWED_GROUPS set (#839, src/auth/sso_groups.py), the token has
  the group claim with at least one allowed group. The exchange route
  answers a failure of this check with sso_group_not_allowed.

A valid token whose ``sub`` matches no user is refused with a code on the
exchange route (see refusal_response); every other route gives the usual
401. The code is sso_link_required when the token carries an ``email``
claim and a Speakr account has that email, else sso_registration_closed.
In both cases the person signs in to Speakr with SSO once. A client that
may not exchange gets sso_exchange_not_allowed, as for a known user.
"""

import logging
import threading
import time
from datetime import datetime, timezone

from src.utils.system_settings import module_attributes

logger = logging.getLogger(__name__)

_self, __getattr__ = module_attributes(
    __name__,
    'SSO_API_TOKENS_ENABLED',
    'SSO_API_ALLOWED_CLIENTS',
    'SSO_API_SCOPES',
    'SSO_API_EXCHANGE_CLIENTS',
    'SSO_API_CLIENT_NAMES',
    'SSO_API_CLIENT_SCOPES',
    'SSO_API_SUBJECT_CLAIM',
)

# Asymmetric algorithms only: a symmetric (HS*) algorithm would let anyone who
# knows the provider's public key sign tokens (key confusion), and none is no
# signature at all.
ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512",
                      "ES256", "ES384", "ES512", "EdDSA")

CLOCK_LEEWAY = 60            # seconds of clock skew allowed on exp, nbf and iat
DISCOVERY_TTL = 3600         # seconds the discovery document is kept
JWKS_TTL = 3600              # seconds the key set is kept
JWKS_REFETCH_INTERVAL = 30   # at most one refetch for an unknown kid per this many seconds
HTTP_TIMEOUT = (3.05, 5)     # connect and read timeouts for the provider

_cache_lock = threading.Lock()
_cache = {
    "discovery": None, "discovery_url": None, "discovery_at": 0.0,
    "jwks": None, "jwks_uri": None, "jwks_at": 0.0, "jwks_forced_at": 0.0,
}


def clear_cache():
    """Forget the discovery document and the key set (tests, settings changes)."""
    with _cache_lock:
        _cache.update(discovery=None, discovery_url=None, discovery_at=0.0,
                      jwks=None, jwks_uri=None, jwks_at=0.0, jwks_forced_at=0.0)


class SSOTokenError(Exception):
    """A token failed one of the checks. The message is for the log only."""


class SSOAccountRefused(Exception):
    """A valid token whose subject has no Speakr account.

    ``code`` is the API error code the exchange route answers with; the
    message is for the log only."""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


# The status of each refusal on the exchange route.
REFUSAL_STATUS = {
    "sso_group_not_allowed": 403,
    "sso_registration_closed": 403,
    "sso_exchange_not_allowed": 403,
    "sso_link_required": 409,
}


class SSOAccessToken:
    """A validated SSO access token, in the shape of an APIToken.

    It is not stored. current_api_token(), require_scope, the scope error
    answer and the rate limits read the same attributes as on an APIToken.
    The rate-limit key is per user ("token:sso-<user id>"), and the account
    budget is shared with that user's API tokens.
    """

    is_sso = True
    revoked = False
    last_used_at = None

    def __init__(self, user, client_id, scopes, claims, clients=None):
        self.user = user
        # Every allowed client the token names in aud or azp.
        self.clients = frozenset(clients or {client_id})
        self.user_id = user.id
        self.id = f"sso-{user.id}"
        self.client_id = client_id
        self.name = f"SSO ({client_id})"
        self._scopes = frozenset(scopes)
        self.subject = claims.get("sub")
        self.created_at = _utc_naive(claims.get("iat"))
        self.expires_at = _utc_naive(claims.get("exp"))

    @property
    def scope_set(self):
        return self._scopes

    @property
    def scope_list(self):
        return sorted(self._scopes)

    def is_expired(self):
        return self.expires_at is not None and self.expires_at < datetime.utcnow()

    def is_valid(self):
        return not self.is_expired()


def _utc_naive(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).replace(tzinfo=None)


def _split(value):
    return [part for part in str(value or "").replace(",", " ").split() if part]


def allowed_clients():
    return set(_split(_self.SSO_API_ALLOWED_CLIENTS))


def exchange_clients():
    """Clients whose tokens may be exchanged: in SSO_API_EXCHANGE_CLIENTS and
    in SSO_API_ALLOWED_CLIENTS. Empty means that no exchange is allowed."""
    return set(_split(_self.SSO_API_EXCHANGE_CLIENTS)) & allowed_clients()


def exchange_client_for(sso_token):
    """The client to record for an exchange of this token, or None when its
    primary client may not exchange. The primary client is ``client_id``
    (azp when present, else the first matched aud); an exchange-capable
    client named only as a secondary audience is never selected, so the
    granted scopes derive from the primary client's ceiling."""
    return sso_token.client_id if sso_token.client_id in exchange_clients() else None


def granted_scopes(client_id=None):
    """The scopes an SSO token carries: the known names in SSO_API_SCOPES,
    narrowed for a client listed in SSO_API_CLIENT_SCOPES.

    For a listed client the set is its list intersected with SSO_API_SCOPES;
    SSO_API_SCOPES stays the outer limit, and it applies alone to a client
    that is not listed. 'full' is never granted to an SSO token, and neither
    is a scope in EXPLICIT_SCOPES (voice, #705), so no exchanged token has
    one either; unknown names are ignored. An empty set means that the client
    is refused.
    """
    from src.models.api_token import EXPLICIT_SCOPES, TOKEN_SCOPES
    grantable = set(TOKEN_SCOPES) - EXPLICIT_SCOPES
    requested = set(_split(_self.SSO_API_SCOPES))
    unknown = requested - grantable
    if unknown:
        logger.warning("SSO_API_SCOPES lists scopes that are unknown or cannot be granted to an "
                       "SSO token, ignored: %s", ", ".join(sorted(unknown)))
    scopes = frozenset(requested & grantable)
    if client_id is not None:
        per_client = client_scopes()
        if client_id in per_client:
            scopes = scopes & per_client[client_id]
    return scopes


def client_scopes():
    """SSO_API_CLIENT_SCOPES as {client_id: frozenset of scopes}.

    Pairs are ``client_id=scope1 scope2``, separated by commas or new lines;
    the scopes are separated by spaces, ``+`` or ``|``. A pair without ``=``
    or with an empty client ID is ignored. Unknown scope names, 'full' and
    the scopes in EXPLICIT_SCOPES are dropped, so a listed client can end up
    with no scope, which refuses it.
    """
    from src.models.api_token import EXPLICIT_SCOPES, TOKEN_SCOPES
    known = set(TOKEN_SCOPES) - EXPLICIT_SCOPES
    result = {}
    raw = str(_self.SSO_API_CLIENT_SCOPES or "")
    for part in raw.replace("\r", "\n").replace(",", "\n").split("\n"):
        if "=" not in part:
            continue
        client_id, value = (side.strip() for side in part.split("=", 1))
        if not client_id or len(client_id) > 255:
            continue
        names = value.replace("+", " ").replace("|", " ").split()
        result[client_id] = frozenset(n for n in names if n in known)
    return result


SUBJECT_CLAIMS = ("sub", "oid")


def subject_claim():
    """SSO_API_SUBJECT_CLAIM: 'sub' (the default) or 'oid'. Any other value
    is read as 'sub'."""
    value = str(_self.SSO_API_SUBJECT_CLAIM or "").strip().lower()
    if value and value not in SUBJECT_CLAIMS:
        logger.warning("SSO_API_SUBJECT_CLAIM %r is not sub or oid; sub is used", value)
    return value if value in SUBJECT_CLAIMS else "sub"


def object_key(claims):
    """The ``<tid>:<oid>`` key of a claim set, or None without both claims.

    Microsoft Entra ID names a user by ``oid`` within the tenant ``tid``; the
    pair is the same in the tokens of every application in that tenant."""
    if not isinstance(claims, dict):
        return None
    oid, tid = claims.get("oid"), claims.get("tid")
    if not (isinstance(oid, str) and isinstance(tid, str)):
        return None
    oid, tid = oid.strip(), tid.strip()
    if not oid or not tid or len(oid) > 100 or len(tid) > 100 or ":" in tid:
        return None
    return f"{tid}:{oid}"


def is_enabled():
    """True when SSO tokens may be checked at all."""
    from src.auth.sso import get_sso_config
    cfg = get_sso_config()
    return bool(_self.SSO_API_TOKENS_ENABLED and cfg["enabled"] and cfg["discovery_url"])


def exchange_available():
    """True when an exchange can succeed for some client."""
    return bool(is_enabled() and exchange_clients())


def client_names():
    """SSO_API_CLIENT_NAMES as {client_id: name}.

    Pairs are ``client_id=Name``, separated by commas or new lines. Pairs
    without ``=``, with an empty side, or with an over-long side are ignored.
    """
    names = {}
    raw = str(_self.SSO_API_CLIENT_NAMES or "")
    for part in raw.replace("\r", "\n").replace(",", "\n").split("\n"):
        if "=" not in part:
            continue
        client_id, name = (side.strip() for side in part.split("=", 1))
        if not client_id or not name or len(client_id) > 255:
            continue
        names[client_id] = name[:CLIENT_NAME_MAX]
    return names


CLIENT_NAME_MAX = 60


def client_name(client_id):
    """The display name of an SSO client, or None when it has none."""
    if not client_id:
        return None
    try:
        return client_names().get(client_id)
    except Exception:
        return None


def looks_like_jwt(value):
    return isinstance(value, str) and value.count(".") == 2 and len(value) < 16384


def _http_get_json(url):
    """GET a JSON document from the provider, with bounded timeouts."""
    import requests
    resp = requests.get(url, timeout=HTTP_TIMEOUT, allow_redirects=False,
                        headers={"Accept": "application/json"})
    resp.raise_for_status()
    return resp.json()


def _pinned_issuer(cfg):
    """SSO_EXPECTED_ISSUER without a trailing slash, or None when it is not set."""
    pinned = cfg.get("expected_issuer")
    return (str(pinned).strip().rstrip("/") or None) if pinned else None


def _issuer_of_url(url):
    """The issuer a standard discovery URL stands for: the URL without its
    ``/.well-known/openid-configuration`` suffix. None for any other URL."""
    suffix = "/.well-known/openid-configuration"
    clean = (url or "").split("?", 1)[0].rstrip("/")
    if clean.endswith(suffix):
        return clean[: -len(suffix)].rstrip("/") or None
    return None


def _discovery():
    from src.auth.sso import get_sso_config
    cfg = get_sso_config()
    url = cfg["discovery_url"]
    now = time.monotonic()
    with _cache_lock:
        if (_cache["discovery"] is not None and _cache["discovery_url"] == url
                and now - _cache["discovery_at"] < DISCOVERY_TTL):
            return _cache["discovery"]
    try:
        doc = _http_get_json(url)
    except Exception as exc:
        raise SSOTokenError(f"discovery document could not be fetched: {type(exc).__name__}")
    if not isinstance(doc, dict) or not doc.get("issuer") or not doc.get("jwks_uri"):
        raise SSOTokenError("discovery document has no issuer or jwks_uri")
    issuer = str(doc["issuer"]).rstrip("/")
    pinned = _pinned_issuer(cfg)
    if pinned is not None:
        if issuer != pinned:
            raise SSOTokenError("discovery document issuer does not match SSO_EXPECTED_ISSUER")
    else:
        # Not refused: a discovery URL with an internal address (a container
        # name, another port) names the public issuer, and such an
        # installation worked before the setting existed.
        derived = _issuer_of_url(url)
        if derived is not None and issuer != derived:
            logger.warning("The SSO discovery document names the issuer %s, which is not the address "
                           "it was fetched from. Set SSO_EXPECTED_ISSUER to that issuer to refuse "
                           "any other.", issuer)
    with _cache_lock:
        _cache.update(discovery=doc, discovery_url=url, discovery_at=now)
    return doc


def _key_set(jwks_uri, force=False):
    """The provider's keys, cached. ``force`` refetches, at most once per
    JWKS_REFETCH_INTERVAL, for a token whose kid is not in the cached set."""
    from joserfc.jwk import KeySet
    now = time.monotonic()
    with _cache_lock:
        cached = _cache["jwks"] if _cache["jwks_uri"] == jwks_uri else None
        fresh = cached is not None and now - _cache["jwks_at"] < JWKS_TTL
        if cached is not None and (not force and fresh):
            return cached, False
        if force and cached is not None:
            if now - _cache["jwks_forced_at"] < JWKS_REFETCH_INTERVAL:
                return cached, False
            _cache["jwks_forced_at"] = now
    try:
        data = _http_get_json(jwks_uri)
        key_set = KeySet.import_key_set(data)
    except Exception as exc:
        raise SSOTokenError(f"JWKS could not be fetched or read: {type(exc).__name__}")
    with _cache_lock:
        _cache.update(jwks=key_set, jwks_uri=jwks_uri, jwks_at=now)
    return key_set, True


def _find_key(key_set, kid):
    if kid is None:
        # A token without kid is accepted only when the set holds one key.
        return key_set.keys[0] if len(key_set.keys) == 1 else None
    for key in key_set.keys:
        if key.kid == kid:
            return key
    return None


def _is_rfc9068(header):
    """True for a JWT access token profile header (RFC 9068 section 2.1)."""
    typ = header.get("typ")
    return isinstance(typ, str) and typ.strip().lower() in ("at+jwt", "application/at+jwt")


def _verify(value):
    """Check every claim of a JWT access token. Returns (claims, client_id, clients)."""
    from joserfc import jws, jwt
    from joserfc.errors import JoseError

    clients = allowed_clients()
    if not clients:
        raise SSOTokenError("SSO_API_ALLOWED_CLIENTS is empty")
    try:
        header = jws.extract_compact(value.encode("ascii")).headers()
    except Exception:
        raise SSOTokenError("not a JWS compact token")
    alg = header.get("alg")
    if alg not in ALLOWED_ALGORITHMS:
        raise SSOTokenError(f"algorithm {alg!r} is not allowed")
    if "crit" in header:
        raise SSOTokenError("critical header parameters are not supported")

    doc = _discovery()
    jwks_uri = doc["jwks_uri"]
    key_set, fetched = _key_set(jwks_uri)
    kid = header.get("kid")
    key = _find_key(key_set, kid)
    if key is None and not fetched:
        key_set, _ = _key_set(jwks_uri, force=True)
        key = _find_key(key_set, kid)
    if key is None:
        raise SSOTokenError(f"no key for kid {kid!r}")

    try:
        token = jwt.decode(value, key, algorithms=[alg])
    except JoseError as exc:
        if "nonce" in header:
            # Microsoft Graph access tokens have a nonce in the header and
            # cannot be verified outside Graph. Entra issues one when the app
            # requests no scope of another API.
            raise SSOTokenError(f"signature check failed: {exc.error} (nonce in the header, as in "
                                "a Microsoft Graph access token; the app must request a scope "
                                "of an API exposed for Speakr)")
        raise SSOTokenError(f"signature check failed: {exc.error}")
    except Exception as exc:
        raise SSOTokenError(f"token could not be decoded: {type(exc).__name__}")

    claims = token.claims
    if claims.get("iss") != doc["issuer"] and claims.get("ver") == "1.0":
        raise SSOTokenError(f"v1.0 access token (iss={claims.get('iss')!r}); set "
                            "requestedAccessTokenVersion to 2 in the manifest of the API")
    registry = jwt.JWTClaimsRegistry(
        leeway=CLOCK_LEEWAY,
        iss={"essential": True, "value": doc["issuer"]},
        exp={"essential": True},
        sub={"essential": True},
    )
    try:
        registry.validate(claims)
    except JoseError as exc:
        raise SSOTokenError(f"claim check failed: {exc.description or exc.error}")
    if not isinstance(claims.get("exp"), (int, float)) or isinstance(claims.get("exp"), bool):
        raise SSOTokenError("exp is not a number")

    if _is_rfc9068(header):
        client_id = claims.get("client_id")
        if not isinstance(client_id, str) or not client_id:
            raise SSOTokenError("at+jwt token has no client_id")
        if client_id not in clients:
            raise SSOTokenError(f"client not allowed (client_id={client_id!r})")
        return claims, client_id, {client_id}
    if "nonce" in claims or "at_hash" in claims:
        raise SSOTokenError("ID token, not an access token (nonce or at_hash present)")

    aud = claims.get("aud")
    if isinstance(aud, str):
        audiences = [aud]
    elif isinstance(aud, list):
        audiences = [a for a in aud if isinstance(a, str)]
    else:
        audiences = []
    azp = claims.get("azp") if isinstance(claims.get("azp"), str) else None
    matched = [a for a in audiences if a in clients]
    if matched:
        client_id = azp if azp in clients else matched[0]
    elif azp in clients:
        client_id = azp
    else:
        raise SSOTokenError(f"client not allowed (aud={audiences!r}, azp={azp!r})")
    return claims, client_id, set(matched) | ({azp} if azp in clients else set())


def _no_account_refusal(claims, client_id, matched_clients):
    """The refusal for a valid token whose subject has no account.

    The exchange route answers with its code; every other route gives 401.
    The email claim of the token, when there is one, only chooses between
    sso_link_required and sso_registration_closed: it never links or signs
    anyone in."""
    from src.models import User
    if not _is_exchange_request():
        return SSOTokenError("no user is linked to this subject")
    # The same rule as exchange_client_for(): only the primary client counts.
    if client_id not in exchange_clients():
        return SSOAccountRefused("sso_exchange_not_allowed",
                                 f"client {client_id!r} may not exchange")
    email = claims.get("email")
    verified = claims.get("email_verified") is True
    email = User.normalize_email(email) if isinstance(email, str) and verified else None
    existing = User.find_by_email(email) if email else None
    if existing is not None:
        return SSOAccountRefused("sso_link_required",
                                 f"user {existing.id} has this email and is not linked to this subject")
    return SSOAccountRefused("sso_registration_closed", "no user is linked to this subject")


def _check_groups(claims, client_id, matched_clients, user):
    """Apply SSO_ALLOWED_GROUPS to an access token (src/auth/sso_groups.py).

    The token must have the group claim itself: no UserInfo request is made
    for the token of another client, and a token without the claim is
    refused. The admin right is never changed here. The exchange route
    answers with sso_group_not_allowed; every other route gives 401."""
    from src.auth import sso_groups
    if sso_groups.is_allowed(claims, f"SSO access token of client {client_id!r}", logging.INFO):
        return
    try:
        from src.services import audit
        audit.record('auth.login.failed', outcome='failed', actor_kind='anonymous',
                     target_user_id=user.id,
                     details={'reason': 'sso_group_not_allowed', 'method': 'sso_token'},
                     dedup=audit.DEDUP_LOGIN_FAILED)
    except Exception:
        logger.info("Audit event for a refused SSO access token was not recorded", exc_info=True)
    if not _is_exchange_request():
        raise SSOTokenError(f"user {user.id} is in none of SSO_ALLOWED_GROUPS")
    if not (exchange_clients() & set(matched_clients)):
        raise SSOAccountRefused("sso_exchange_not_allowed", f"client {client_id!r} may not exchange")
    raise SSOAccountRefused("sso_group_not_allowed", f"user {user.id} is in none of SSO_ALLOWED_GROUPS")


def _is_exchange_request():
    from flask import has_request_context, request
    return has_request_context() and request.endpoint == "api_v1.exchange_sso_token"


def _record_refusal(code):
    from flask import has_request_context, request
    if has_request_context():
        request.environ["_speakr_sso_refusal"] = code


def refusal_code():
    """The refusal code of this request's SSO token, or None."""
    from flask import has_request_context, request
    if not has_request_context():
        return None
    return request.environ.get("_speakr_sso_refusal")


def refusal_response():
    """The (body, status) for the refusal of an SSO token whose subject has
    no account, on the exchange route, or None when the request had none."""
    code = refusal_code()
    if code is None:
        return None
    from src.utils.localization import api_error
    return api_error(code), REFUSAL_STATUS.get(code, 403)


def validate(value):
    """The SSOAccessToken for a bearer value, or None. Never raises."""
    if not looks_like_jwt(value):
        return None
    try:
        if not is_enabled():
            return None
        claims, client_id, matched_clients = _verify(value)
        scopes = granted_scopes(client_id)
        if not scopes:
            raise SSOTokenError(f"no scope is granted to client {client_id!r} "
                                "(SSO_API_SCOPES and SSO_API_CLIENT_SCOPES)")
        from src.models import User
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise SSOTokenError("sub is missing")
        user = User.query.filter_by(sso_subject=subject).first()
        if user is None and subject_claim() == "oid":
            key = object_key(claims)
            if key is not None:
                user = User.query.filter_by(sso_object_id=key).first()
        if user is None:
            raise _no_account_refusal(claims, client_id, matched_clients)
        if not getattr(user, "is_active", True):
            raise SSOTokenError(f"user {user.id} is not active")
        from src.utils import system_settings
        if system_settings.get('registration_requires_approval') and not getattr(user, "approved", False):
            raise SSOTokenError(f"user {user.id} is not approved")
        _check_groups(claims, client_id, matched_clients, user)
        return SSOAccessToken(user, client_id, scopes, claims, matched_clients)
    except SSOTokenError as exc:
        logger.info("SSO access token refused: %s", exc)
    except SSOAccountRefused as exc:
        logger.info("SSO access token refused (%s): %s", exc.code, exc)
        _record_refusal(exc.code)
    except Exception as exc:  # never let a provider problem become a 500
        logger.info("SSO access token refused: unexpected %s", type(exc).__name__)
    return None


def token_for_request(value):
    """validate(), once per request and value (kept in the WSGI environ)."""
    from flask import has_request_context, request
    if not has_request_context():
        return validate(value)
    cache = request.environ.setdefault("_speakr_sso_tokens", {})
    if value not in cache:
        cache[value] = validate(value)
    return cache[value]
