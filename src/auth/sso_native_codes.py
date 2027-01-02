"""Single-use codes for native (mobile) SSO sign-in.

The mobile app opens the SSO sign-in in a browser with a PKCE challenge and
one of the allowed redirect URIs. After the sign-in, a code for the user is
added to the redirect URI. The app sends the code and the PKCE verifier to
``POST /api/v1/auth/sso/exchange-code`` and receives an API token.

Codes are files under ``UPLOAD_FOLDER/_native_auth`` (the directory is
mode 0o700, the files 0o600), named by the SHA-256 of the code, so a code
issued by one worker can be consumed by another. Expired files are purged
when a new one is issued. Before a code is checked, its file is renamed to a
``.used`` name. The rename is atomic, so a code can be used only once.

A code is bound to the account it was issued for: the payload snapshots the
account's ``session_version``, ``sso_subject`` and ``sso_provider``. Exchange
refuses the code unless the account still has that identity and generation,
is active, and has no raw directory-disable mark. A deleted account, or a new
account that later reuses the same numeric id, does not match.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from flask import current_app, has_app_context


ALLOWED_NATIVE_REDIRECTS = frozenset({
    'io.github.murtazanasir.speakr:/oauth2redirect',
})

_DEBUG_NATIVE_REDIRECT = 'io.github.murtazanasir.speakr.debug:/oauth2redirect'

_PKCE_RE = re.compile(r'^[A-Za-z0-9_-]{43,128}$')


def is_native_server_sso_allowed():
    return os.environ.get('SSO_NATIVE_SERVER_FLOW', 'true').lower() != 'false'


def is_valid_native_redirect(uri):
    if not isinstance(uri, str):
        return False
    if uri in ALLOWED_NATIVE_REDIRECTS:
        return True
    if uri == _DEBUG_NATIVE_REDIRECT:
        return os.environ.get('SSO_NATIVE_ALLOW_DEBUG_REDIRECT', 'false').lower() in ('true', '1', 'yes')
    return False


def is_valid_pkce_challenge(challenge):
    return isinstance(challenge, str) and bool(_PKCE_RE.match(challenge))


def _native_auth_dir():
    base = current_app.config.get('UPLOAD_FOLDER') or '/tmp'
    d = os.path.join(base, '_native_auth')
    os.makedirs(d, mode=0o700, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _purge_expired_codes(auth_dir, now):
    try:
        for name in os.listdir(auth_dir):
            full = os.path.join(auth_dir, name)
            try:
                if now - os.path.getmtime(full) > 120:
                    os.unlink(full)
            except OSError:
                pass
    except OSError:
        pass


def _account_binding(user_id):
    """Snapshot the identity and generation of the account a code is issued for.

    Missing claims when no account can be loaded are safe: consumption rejects
    a null/absent bind, so a row created later under the same numeric id never
    matches. Lookups outside an app context (unit callers) also get the empty
    snapshot instead of failing issuance.
    """
    binding = {'session_version': None, 'sso_subject': None, 'sso_provider': None}
    if not has_app_context():
        return binding
    try:
        from src.database import db
        from src.models import User
        user = db.session.get(User, int(user_id))
    except Exception:
        return binding
    if user is None:
        return binding
    return {
        'session_version': user.session_version or 0,
        'sso_subject': user.sso_subject,
        'sso_provider': user.sso_provider,
    }


def issue_native_sso_code(user_id, code_challenge, redirect_uri, ttl_seconds=60):
    """Store a single-use, PKCE-bound, 60-second code shared across workers."""
    auth_dir = _native_auth_dir()
    now = time.time()
    _purge_expired_codes(auth_dir, now)
    code = secrets.token_urlsafe(32)
    digest = hashlib.sha256(code.encode('ascii')).hexdigest()
    path = os.path.join(auth_dir, f'{digest}.json')
    payload = json.dumps({
        'user_id': int(user_id),
        'code_challenge': code_challenge,
        'redirect_uri': redirect_uri,
        'expires_at': now + ttl_seconds,
        **_account_binding(user_id),
    }).encode('utf-8')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return code


def _payload_binding(data):
    """The binding claims of a consumed code, or None when the shape is wrong."""
    if not isinstance(data, dict):
        return None
    for key in ('session_version', 'sso_subject', 'sso_provider'):
        if key not in data:
            return None
    version = data.get('session_version')
    if version is not None and (
        isinstance(version, bool) or not isinstance(version, int) or version < 0
    ):
        return None
    subject = data.get('sso_subject')
    provider = data.get('sso_provider')
    if subject is not None and not isinstance(subject, str):
        return None
    if provider is not None and not isinstance(provider, str):
        return None
    return {
        'session_version': version,
        'sso_subject': subject,
        'sso_provider': provider,
    }


def consume_native_sso_code_claims(code, code_verifier, redirect_uri):
    """Atomically consume a native SSO code and return its verified claims.

    The returned dict holds ``user_id``, ``session_version``, ``sso_subject``
    and ``sso_provider``. It does not say whether a current account matches;
    callers check that with :func:`native_sso_claims_match_user`.
    """
    if not isinstance(code, str) or not code or not isinstance(code_verifier, str) or not _PKCE_RE.match(code_verifier):
        return None
    if not is_valid_native_redirect(redirect_uri):
        return None
    auth_dir = _native_auth_dir()
    digest = hashlib.sha256(code.encode('ascii')).hexdigest()
    src_path = os.path.join(auth_dir, f'{digest}.json')
    claimed_path = os.path.join(auth_dir, f'{digest}.used')
    try:
        os.rename(src_path, claimed_path)
    except OSError:
        return None
    try:
        with open(claimed_path, 'rb') as f:
            data = json.loads(f.read().decode('utf-8'))
    except Exception:
        return None
    finally:
        try:
            os.unlink(claimed_path)
        except OSError:
            pass
    try:
        expires_at = float(data.get('expires_at', 0))
    except (AttributeError, TypeError, ValueError):
        return None
    if time.time() > expires_at:
        return None
    if not isinstance(data, dict):
        return None
    if not hmac.compare_digest(str(data.get('redirect_uri', '')), redirect_uri):
        return None
    computed = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    if not hmac.compare_digest(computed, str(data.get('code_challenge', ''))):
        return None
    binding = _payload_binding(data)
    if binding is None:
        return None
    try:
        user_id = int(data['user_id'])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return {'user_id': user_id, **binding}


def consume_native_sso_code(code, code_verifier, redirect_uri):
    """Atomically consume a native SSO code and verify PKCE S256."""
    claims = consume_native_sso_code_claims(code, code_verifier, redirect_uri)
    return None if claims is None else claims['user_id']


def native_sso_claims_match_user(claims, user):
    """Whether an account still matches the identity and generation of a code."""
    if not isinstance(claims, dict) or user is None:
        return False
    if not getattr(user, 'is_active', False):
        return False
    if getattr(user, 'directory_disabled_at', None) is not None:
        return False
    version = claims.get('session_version')
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        return False
    if version != (user.session_version or 0):
        return False
    if claims.get('sso_subject') != user.sso_subject:
        return False
    if claims.get('sso_provider') != user.sso_provider:
        return False
    return True
