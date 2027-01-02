"""OIDC Back-Channel Logout 1.0: the identity provider ends Speakr sessions.

When a person signs out at the provider, or an administrator there ends the
person's sessions, the provider POSTs a logout token to
``/auth/sso/backchannel-logout`` (the route is in src/api/auth.py). The URL
is registered at the provider as the back-channel logout URL of Speakr's
client. Nothing is configured in Speakr: the route works whenever SSO is on.

The logout token is a JWT, checked as section 2.6 of the specification asks:

- ``alg`` is asymmetric (ALLOWED_ALGORITHMS of src/auth/sso_access_tokens.py),
  and the signature is checked against the provider's JWKS from the
  discovery document. No URL from the token is fetched.
- ``iss`` is the issuer of the discovery document.
- ``aud`` names SSO_CLIENT_ID.
- ``iat`` is at most LOGOUT_MAX_AGE seconds old and not in the future;
  ``exp``, when present, has not passed (CLOCK_LEEWAY seconds of leeway).
- ``events`` has the back-channel logout event, and there is no ``nonce``
  (an ID token is not a logout token).
- ``sid`` or ``sub`` is present.

What ends:

- With ``sid``: the browser sessions started with that SSO session. At every
  SSO browser sign-in the ``sub`` and ``sid`` of the ID token are stored in
  sso_browser_session, the ``sid`` as the empty string when the provider sends
  none, and the random key of the row is added to the login id of the session
  cookie and of the remember-me cookie (bind_session). load_user in
  src/app.py refuses a login id whose row has ended. With ``sub`` as well,
  only the sessions started by that subject end. A row with an empty ``sid``
  is never matched by a logout token with a ``sid``.
- With ``sub`` alone: every browser session of the account (session_version,
  as a password change does), and every session started by that subject,
  including rows with an empty ``sid``, also when the account was unlinked
  from SSO since.

API tokens, including tokens from the token exchange and the token of the
native mobile app, stay. The account itself is not changed. Each logout is
recorded in the audit log as auth.sso.backchannel_logout.
"""

import logging
import time
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
LOGOUT_MAX_AGE = 600    # seconds: a logout token is sent right after the logout
MAX_TOKEN_LENGTH = 16384
MAX_SID_LENGTH = 255
# Prefix of the row key in the login id: "<user id>:<session version>:s<key>".
BINDING_PREFIX = "s"


class LogoutRejected(Exception):
    """A logout token that is not valid. The message is for the log only and
    never holds the token."""


def verify_logout_token(value):
    """The claims of a valid logout token; raises LogoutRejected."""
    from joserfc import jws, jwt
    from joserfc.errors import JoseError

    from src.auth import sso_access_tokens as sat
    from src.auth.sso import get_sso_config, is_sso_enabled

    if not is_sso_enabled():
        raise LogoutRejected("SSO is not enabled")
    if not isinstance(value, str) or not value or len(value) > MAX_TOKEN_LENGTH or value.count(".") != 2:
        raise LogoutRejected("not a signed JWT")
    try:
        header = jws.extract_compact(value.encode("ascii")).headers()
    except Exception:
        raise LogoutRejected("not a JWS compact token")
    alg = header.get("alg")
    if alg not in sat.ALLOWED_ALGORITHMS:
        raise LogoutRejected(f"algorithm {str(alg)[:20]!r} is not allowed")
    if "crit" in header:
        raise LogoutRejected("critical header parameters are not supported")

    try:
        doc = sat._discovery()
        key_set, fetched = sat._key_set(doc["jwks_uri"])
        kid = header.get("kid")
        key = sat._find_key(key_set, kid)
        if key is None and not fetched:
            key_set, _ = sat._key_set(doc["jwks_uri"], force=True)
            key = sat._find_key(key_set, kid)
    except sat.SSOTokenError as exc:
        raise LogoutRejected(str(exc))
    if key is None:
        raise LogoutRejected(f"no key for kid {kid!r}")
    try:
        claims = jwt.decode(value, key, algorithms=[alg]).claims
    except JoseError as exc:
        raise LogoutRejected(f"signature check failed: {exc.error}")
    except Exception as exc:
        raise LogoutRejected(f"token could not be decoded: {type(exc).__name__}")

    if claims.get("iss") != doc["issuer"]:
        raise LogoutRejected("another issuer")
    client_id = get_sso_config().get("client_id")
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if not client_id or client_id not in [a for a in audiences if isinstance(a, str)]:
        raise LogoutRejected("aud does not name SSO_CLIENT_ID")
    now = time.time()
    iat = claims.get("iat")
    if (not isinstance(iat, (int, float)) or isinstance(iat, bool)
            or iat > now + sat.CLOCK_LEEWAY or now - iat > LOGOUT_MAX_AGE):
        raise LogoutRejected("iat is missing or not recent")
    if "exp" in claims:
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp < now - sat.CLOCK_LEEWAY:
            raise LogoutRejected("expired")
    events = claims.get("events")
    if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_EVENT), dict):
        raise LogoutRejected("no back-channel logout event")
    if "nonce" in claims:
        raise LogoutRejected("nonce present (an ID token, not a logout token)")
    sid, sub = claims.get("sid"), claims.get("sub")
    if not (_is_text(sid) or _is_text(sub)):
        raise LogoutRejected("neither sid nor sub")
    return dict(claims)


def _is_text(value):
    return isinstance(value, str) and bool(value) and len(value) <= MAX_SID_LENGTH


def logout(claims):
    """End the browser sessions that a checked logout token names and commit.
    Returns the number of sessions ended (with ``sub`` alone, the accounts
    signed out)."""
    from src.database import db
    from src.models import SSOBrowserSession, User
    from src.services import audit

    sid = claims.get("sid") if _is_text(claims.get("sid")) else None
    sub = claims.get("sub") if _is_text(claims.get("sub")) else None
    now = datetime.utcnow()
    user = User.query.filter_by(sso_subject=sub).first() if sid is None else None
    if user is None:
        # By the SSO session, or by a subject that no account is linked to
        # (any more): the sessions that were started with it. A sid never
        # matches the empty sid of a sign-in whose provider sends no sid.
        query = SSOBrowserSession.query.filter(SSOBrowserSession.ended_at.is_(None))
        if sid is not None:
            query = query.filter(SSOBrowserSession.sid == sid)
        if sub is not None:
            query = query.filter(SSOBrowserSession.subject == sub)
        rows = query.all()
        per_user = {}
        for row in rows:
            row.ended_at = now
            per_user[row.user_id] = per_user.get(row.user_id, 0) + 1
        for user_id, count in sorted(per_user.items()):
            audit.record_in_tx('auth.sso.backchannel_logout', actor_kind='system', target_user_id=user_id,
                               details={'by_sid': sid is not None, 'sessions': count})
        db.session.commit()
        logger.info("Back-channel logout: %d browser session(s) ended", len(rows))
        return len(rows)
    user.end_all_sessions()
    SSOBrowserSession.query.filter(db.or_(SSOBrowserSession.user_id == user.id,
                                          SSOBrowserSession.subject == sub),
                                   SSOBrowserSession.ended_at.is_(None)).update(
        {SSOBrowserSession.ended_at: now}, synchronize_session=False)
    audit.record_in_tx('auth.sso.backchannel_logout', actor_kind='system', target_user_id=user.id,
                       details={'by_sid': False})
    db.session.commit()
    logger.info("Back-channel logout: every browser session of user %s ended", user.id)
    return 1


# --- Binding a browser session to the SSO session ------------------------------

def _keep_for():
    """How long a row can be needed: the life of a remember-me or session
    cookie, whichever is longer, and a day."""
    from flask import current_app
    remembered = current_app.config.get('REMEMBER_COOKIE_DURATION') or timedelta(days=30)
    return max(remembered, current_app.permanent_session_lifetime) + timedelta(days=1)


def bind_session(user, sid):
    """After login_user at an SSO sign-in: tie this browser's login to the
    SSO session ``sid`` of the ID token. A missing, blank or non-text ``sid``
    is stored as the empty string, so that a logout token with ``sub`` alone
    still ends the browser session, also after the account was unlinked.
    Commits. Never raises: the sign-in goes on without the binding."""
    sid = sid if _is_text(sid) and sid.strip() else ''
    from flask import session

    from src.database import db
    from src.models import SSOBrowserSession
    try:
        cutoff = datetime.utcnow() - _keep_for()
        SSOBrowserSession.query.filter(SSOBrowserSession.created_at < cutoff).delete(
            synchronize_session=False)
        row = SSOBrowserSession(user_id=user.id, sid=sid, subject=user.sso_subject)
        db.session.add(row)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.warning("The SSO session of user %s was not stored, so a back-channel logout "
                       "will not end this browser session: %s", user.id, type(exc).__name__)
        return None
    session['_user_id'] = f"{user.id}:{user.session_version or 0}:{BINDING_PREFIX}{row.key}"
    return row.key


def sign_in_again(user, remember):
    """login_user for the browser that is signed in to this account already,
    after a change that ended its sessions (a new password). The tie to the
    SSO session stays, so that a logout at the provider still ends it."""
    from flask import session
    from flask_login import login_user

    binding = str(session.get('_user_id') or '').partition(':')[2].partition(':')[2]
    login_user(user, remember=remember)
    if binding and binding_is_live(user.id, binding):
        session['_user_id'] = f"{user.id}:{user.session_version or 0}:{binding}"


def binding_is_live(user_id, binding):
    """Whether the ``s<key>`` part of a login id names a session of this
    account that was not ended by a logout token."""
    from src.models import SSOBrowserSession
    if not binding.startswith(BINDING_PREFIX):
        return False
    row = SSOBrowserSession.query.filter_by(key=binding[len(BINDING_PREFIX):]).first()
    return row is not None and row.user_id == user_id and row.ended_at is None
