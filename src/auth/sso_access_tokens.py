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
- ``sub`` belongs to an existing, active user linked by SSO (``sso_subject``)
  to the configured provider and issuer. With SSO_API_SUBJECT_CLAIM=oid, a
  token whose ``sub`` matches nobody is matched by its ``tid`` and ``oid``
  claims (Microsoft Entra ID) against the ``sso_object_id`` stored at the
  user's SSO sign-in, again only for the same provider and issuer. Entra
  makes ``sub`` pairwise per application, so an access token for an API can
  carry another ``sub`` than the ID token of Speakr's sign-in; ``oid`` is the
  same for every application in a tenant. Nobody is registered here, and
  email is never used to match.
- With SSO_ALLOWED_GROUPS set (#839, src/auth/sso_groups.py), the token has
  the group claim with at least one allowed group. The exchange route
  answers a failure of this check with sso_group_not_allowed.

A valid token whose ``sub`` matches no user is refused with a code on the
exchange route (see refusal_response); every other route gives the usual
401. The code is sso_link_required when the token carries an ``email``
claim and a Speakr account has that email, else sso_registration_closed.
In both cases the person signs in to Speakr with SSO once. A client that
may not exchange gets sso_exchange_not_allowed, as for a known user.

Account creation at the exchange (SSO_API_EXCHANGE_PROVISIONING, off by
default; provisioning_available). With it on, SSO_AUTO_REGISTER on, and
the exchange asked by a client in SSO_API_EXCHANGE_CLIENTS, a token whose
``sub`` matches nobody creates the account, as a first SSO sign-in to
Speakr would, when every rule of that sign-in is met (see _provision):

- The token was issued to that client: ``azp`` (or ``client_id``), when
  present, is the client and not another app that only has it in ``aud``
  (_issued_to_another; the answer is that of account creation turned off).

- SSO_ALLOWED_GROUPS: the group claim of the token (sso_group_not_allowed).
- An email address: the ``email`` claim of the token, else of the provider's
  UserInfo endpoint called with the same token, whose ``sub`` must match
  (sso_email_missing; sso_userinfo_failed when the endpoint fails).
- SSO_ALLOWED_DOMAINS (sso_domain_not_allowed) and
  SSO_REQUIRE_VERIFIED_EMAIL (sso_email_not_verified). A claim of the
  token is never replaced by one of the endpoint, so ``email_verified``
  false stays false, and the ``email_verified`` of the endpoint counts only
  for the address the endpoint names (fill_from_userinfo in src/auth/sso.py).
- No account has the address, or the Entra object ID of the token
  (sso_link_required). An existing account is
  never linked here; the person signs in to Speakr once, where the rules
  of linking apply.
- REGISTRATION_REQUIRES_APPROVAL: the account is created pending and the
  exchange is refused (sso_approval_pending) until an administrator
  approves it.

The account gets the provider, issuer and subject, the Entra tenant and
object ID when present, the admin right under SSO_ADMIN_GROUPS, the default
quota and the defaults of a new user, and auth.sso.provisioned is recorded
with the client.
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
    'SSO_API_EXCHANGE_PROVISIONING',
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
    # Account creation at the exchange (_provision)
    "sso_domain_not_allowed": 403,
    "sso_email_not_verified": 403,
    "sso_email_missing": 403,
    "sso_approval_pending": 403,
    "sso_userinfo_failed": 502,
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


def provisioning_available():
    """True when an exchange for a person with no account creates the account:
    SSO_API_EXCHANGE_PROVISIONING and SSO_AUTO_REGISTER on, and the exchange
    available."""
    from src.auth.sso import get_sso_config
    return bool(_self.SSO_API_EXCHANGE_PROVISIONING and get_sso_config()["auto_register"]
                and exchange_available())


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


def configured_issuer(cfg=None):
    """The configured SSO issuer, without a network request.

    SSO_EXPECTED_ISSUER wins; else the issuer of a cached discovery document
    for the same URL, else the issuer derived from a standard discovery URL.
    """
    if cfg is None:
        from src.auth.sso import get_sso_config
        cfg = get_sso_config()
    pinned = _pinned_issuer(cfg)
    if pinned:
        return pinned
    url = cfg.get("discovery_url")
    with _cache_lock:
        doc = _cache["discovery"] if _cache["discovery_url"] == url else None
    if isinstance(doc, dict):
        cached = doc.get("issuer")
        if isinstance(cached, str) and cached.strip().rstrip("/"):
            return cached.strip().rstrip("/")
    return _issuer_of_url(url)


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


def _http_get_userinfo(url, access_token):
    """GET the UserInfo document with the access token, with bounded timeouts
    and no redirects. Returns (status code, parsed JSON or None)."""
    import requests
    resp = requests.get(url, timeout=HTTP_TIMEOUT, allow_redirects=False,
                        headers={"Accept": "application/json",
                                 "Authorization": f"Bearer {access_token}"})
    if resp.status_code != 200:
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


def _userinfo(value, subject):
    """The claims of the provider's UserInfo endpoint for this access token;
    their ``sub`` must be the token's."""
    endpoint = _discovery().get("userinfo_endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith(("https://", "http://")):
        raise SSOAccountRefused("sso_userinfo_failed", "the discovery document has no userinfo_endpoint")
    try:
        status, info = _http_get_userinfo(endpoint, value)
    except Exception as exc:
        raise SSOAccountRefused("sso_userinfo_failed",
                                f"the UserInfo endpoint could not be reached: {type(exc).__name__}")
    if status != 200 or not isinstance(info, dict):
        raise SSOAccountRefused("sso_userinfo_failed", f"the UserInfo endpoint answered {status}")
    if info.get("sub") != subject:
        raise SSOAccountRefused("sso_userinfo_failed", "the sub of the UserInfo endpoint does not match the token")
    return info


def _audit_refusal(code, subject, user_id=None):
    """auth.login.failed for a refused account creation. The exchanges of one
    app come from one address, so the subject and the code are part of the
    de-duplication key: a retry is written once a minute, the refusals of
    other people are all written."""
    import hashlib
    try:
        from src.services import audit
        extra = hashlib.sha256(f"{code}|{subject}".encode("utf-8")).hexdigest()[:16]
        audit.record('auth.login.failed', outcome='failed', actor_kind='anonymous', target_user_id=user_id,
                     details={'reason': code, 'method': 'sso_token'}, dedup=audit.DEDUP_LOGIN_FAILED,
                     dedup_extra=extra)
    except Exception:
        logger.info("Audit event for a refused SSO access token was not recorded", exc_info=True)


def _issued_to_another(claims, client_id):
    """Whether the token names another app than ``client_id`` as the one it
    was issued to. Such a token is accepted for an account that exists, since
    ``client_id`` is in its ``aud``, and creates none."""
    named = [claims.get(name) for name in ("azp", "client_id")]
    other = next((n for n in named if isinstance(n, str) and n and n != client_id), None)
    if other is not None:
        logger.info("No account is created: the token was issued to client %r, and client %r is only "
                    "in its aud", other, client_id)
    return other is not None


def _provision(value, claims, client_id):
    """Create the account of a valid token whose subject has none, at the
    exchange of a client in SSO_API_EXCHANGE_CLIENTS. Returns the account,
    or raises SSOAccountRefused with the code of the rule that refused it.
    Each refusal is recorded as auth.login.failed with its code."""
    try:
        return _create_from_token(value, claims, client_id)
    except SSOAccountRefused as exc:
        _audit_refusal(exc.code, claims.get("sub"), getattr(exc, "user_id", None))
        raise


def _create_from_token(value, claims, client_id):
    from sqlalchemy.exc import IntegrityError

    from src.auth import sso_groups
    from src.auth.sso import (_claim_is_truthy, fill_from_userinfo, get_sso_config, is_domain_allowed,
                              new_external_user, resolve_sso_issuer, sso_identity_matches)
    from src.database import db
    from src.models import User
    from src.services import audit
    from src.services.account_approval import approval_pending

    cfg = get_sso_config()
    subject = claims["sub"]
    provider = cfg["provider_name"]
    issuer = resolve_sso_issuer(claims, cfg)
    if not sso_groups.is_allowed(claims, f"SSO account creation for client {client_id!r}", logging.INFO):
        raise SSOAccountRefused("sso_group_not_allowed", "the token is in none of SSO_ALLOWED_GROUPS")

    # The claims of the token come first; the endpoint only fills gaps.
    merged = dict(claims)
    username_claim = cfg["username_claim"] or "preferred_username"
    name_claim = cfg["name_claim"] or "name"
    wanted = ["email", username_claim, name_claim]
    if cfg["require_verified_email"]:
        wanted.append("email_verified")
    # The claims that decide whether the account may be created; without
    # them a failing endpoint refuses. Username and name only have defaults.
    deciding = ["email"] + (["email_verified"] if cfg["require_verified_email"] else [])
    if not all(merged.get(c) not in (None, "") for c in wanted):
        try:
            info = _userinfo(value, subject)
        except SSOAccountRefused:
            if not all(merged.get(c) not in (None, "") for c in deciding):
                raise
            info = {}
            logger.info("SSO account creation: the UserInfo endpoint failed; the claims of the token are used")
        merged = fill_from_userinfo(claims, info)

    email = merged.get("email")
    email = User.normalize_email(email) if isinstance(email, str) and email.strip() else None
    if not email:
        raise SSOAccountRefused("sso_email_missing", "neither the token nor the UserInfo endpoint has an email")
    if not is_domain_allowed(email):
        raise SSOAccountRefused("sso_domain_not_allowed", "the email domain is not in SSO_ALLOWED_DOMAINS")
    if cfg["require_verified_email"] and not _claim_is_truthy(merged.get("email_verified")):
        raise SSOAccountRefused("sso_email_not_verified", "the email is not verified (SSO_REQUIRE_VERIFIED_EMAIL)")
    existing = User.find_by_email(email)
    if existing is not None:
        refusal = SSOAccountRefused("sso_link_required",
                                    f"user {existing.id} has this email and is not linked to this subject")
        refusal.user_id = existing.id
        raise refusal
    # An Entra identity with an account: sub differs per application there,
    # so the person is known by the object ID, for the same provider and
    # issuer only. It is never moved here.
    object_id = object_key(claims)
    holder = User.query.filter_by(sso_object_id=object_id).first() if object_id else None
    if holder is not None and sso_identity_matches(holder, provider, issuer):
        logger.warning("SSO account creation refused: user %s has the Entra object ID of the token. "
                       "Set SSO_API_SUBJECT_CLAIM=oid, so that the token is accepted for that user", holder.id)
        refusal = SSOAccountRefused("sso_link_required", f"user {holder.id} has the object ID of the token")
        refusal.user_id = holder.id
        raise refusal
    if holder is not None:
        logger.info("Ignoring object ID holder user %s: its provider or issuer does not match the token",
                    holder.id)

    preferred = merged.get(username_claim) or email.split("@")[0]
    name = merged.get(name_claim)
    user = new_external_user(preferred_username=preferred if isinstance(preferred, str) else None,
                             email=email, name=name[:100] if isinstance(name, str) else None,
                             sso_provider=provider, sso_issuer=issuer, sso_subject=subject,
                             sso_object_id=object_id)
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError:
        # A second first request for the same subject, or an address or object ID taken
        # in the meantime: the account that won is used, else the link rule.
        db.session.rollback()
        winner = User.query.filter_by(sso_subject=subject).first()
        if winner is not None and sso_identity_matches(winner, provider, issuer):
            return winner
        if object_id:
            winner = User.query.filter_by(sso_object_id=object_id).first()
            if winner is not None and sso_identity_matches(winner, provider, issuer):
                return winner
        raise SSOAccountRefused("sso_link_required", "an account with this email was created at the same time")
    pending = approval_pending(user)
    audit.record_in_tx('auth.sso.provisioned', actor_kind='system', target_user_id=user.id,
                       details={'sso_client_id': client_id, 'pending': pending})
    db.session.commit()
    logger.info("Account %s created at the SSO token exchange of client %s", user.id, client_id)
    if pending:
        refusal = SSOAccountRefused("sso_approval_pending", f"user {user.id} waits for administrator approval")
        refusal.user_id = user.id
        raise refusal
    # SSO_ADMIN_GROUPS, with the rules of a sign-in, from the claims of the token.
    sso_groups.sync_admin(user, claims)
    return user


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
        from src.auth.sso import get_sso_config, normalize_issuer, sso_identity_matches
        cfg = get_sso_config()
        provider = cfg["provider_name"]
        issuer = normalize_issuer(claims.get("iss")) or configured_issuer(cfg)
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise SSOTokenError("sub is missing")
        user = User.query.filter_by(sso_subject=subject).first()
        if user is not None and not sso_identity_matches(user, provider, issuer):
            logger.info("SSO access token: subject of user %s belongs to another provider or issuer; ignored",
                        user.id)
            user = None
        if user is None and subject_claim() == "oid":
            key = object_key(claims)
            if key is not None:
                holder = User.query.filter_by(sso_object_id=key).first()
                if holder is not None and sso_identity_matches(holder, provider, issuer):
                    user = holder
                elif holder is not None:
                    logger.info("SSO access token: object ID of user %s belongs to another provider or "
                                "issuer; ignored", holder.id)
        if user is None:
            if (_is_exchange_request() and client_id in exchange_clients()
                    and provisioning_available() and not _issued_to_another(claims, client_id)):
                user = _provision(value, claims, client_id)
            else:
                raise _no_account_refusal(claims, client_id, matched_clients)
        if not getattr(user, "is_active", True):
            raise SSOTokenError(f"user {user.id} is not active")
        from src.services.account_approval import approval_pending
        if approval_pending(user):
            if _is_exchange_request() and client_id in exchange_clients():
                # The same answer as at the exchange that created the account.
                raise SSOAccountRefused("sso_approval_pending", f"user {user.id} is not approved")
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
        try:
            from src.database import db
            db.session.rollback()
        except Exception:
            pass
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
