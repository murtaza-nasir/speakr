"""Single-use codes for native (mobile) SSO sign-in.

A native client that cannot finish the browser SSO flow itself starts it
with a PKCE challenge and one of the allowed redirect URIs. When the
browser sign-in succeeds, a code is issued for the signed-in user and
appended to the redirect URI; the client then exchanges it, with its PKCE
verifier, through ``POST /api/v1/auth/sso/exchange-code`` for an API token.

Codes are files under ``UPLOAD_FOLDER/_native_auth`` (the directory is
mode 0o700, the files 0o600), named by the SHA-256 of the code, so a code
issued by one worker can be consumed by another. Expired files are purged
when a new one is issued. Consuming a code claims its file atomically (a
rename to a ``.used`` name), so a code can be spent only once.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from flask import current_app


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
    }).encode('utf-8')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return code


def consume_native_sso_code(code, code_verifier, redirect_uri):
    """Atomically consume a native SSO code and verify PKCE S256."""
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
    if not hmac.compare_digest(str(data.get('redirect_uri', '')), redirect_uri):
        return None
    computed = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    if not hmac.compare_digest(computed, str(data.get('code_challenge', ''))):
        return None
    try:
        return int(data['user_id'])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
