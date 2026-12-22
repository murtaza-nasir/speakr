# Speakr - Audio Transcription and Summarization App
if __name__ == '__main__':
    # Started as a script (python src/app.py). The file is loaded once, as the
    # module src.app. Left to run on as __main__, it would be loaded a second
    # time as soon as another module imports src.app: a second application
    # object, a second run of the startup steps and two logger names (app and
    # src.app) in one log.
    import argparse as _argparse
    import os as _os
    import sys as _sys
    _parser = _argparse.ArgumentParser()
    _parser.add_argument('--debug', action='store_true', help='Run in debug mode')
    _args = _parser.parse_args()
    _root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    if _root not in _sys.path:
        _sys.path.insert(0, _root)
    from src.app import main as _main
    _main(debug=_args.debug)
    raise SystemExit(0)

import os
import sys
from flask import Flask, request, jsonify, send_file, redirect, url_for, flash, session, current_app, abort
from urllib.parse import urlparse
from datetime import datetime, timedelta
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.routing import IntegerConverter
from src.utils.request_body import DB_INT_MAX
from dotenv import load_dotenv # Import load_dotenv
import re
import mimetypes

# Add common audio MIME type mappings that might be missing
from src.utils.mime import SPEAKR_MEDIA_TYPES
for _media_type, _media_ext in SPEAKR_MEDIA_TYPES:
    mimetypes.add_type(_media_type, _media_ext)
from flask_login import LoginManager, current_user, login_required
from flask_bcrypt import Bcrypt
from flask_wtf.csrf import CSRFProtect, CSRFError
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import logging
from src.utils.localization import api_error, format_number, translate

# Optional imports for embedding functionality
try:
    import numpy as np
    from sentence_transformers import SentenceTransformer
    from sklearn.metrics.pairwise import cosine_similarity
    EMBEDDINGS_AVAILABLE = True
except ImportError:
    EMBEDDINGS_AVAILABLE = False
    # Create dummy classes to prevent import errors
    class SentenceTransformer:
        def __init__(self, *args, **kwargs):
            pass
        def encode(self, *args, **kwargs):
            return []
    
    np = None
    cosine_similarity = None

# Load environment variables from .env file
load_dotenv()

# Hot-applied System Settings (high priority) with environment fallback.
from src.config import settings_spec
from src.utils import system_settings
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_AUTO_DELETION',
    'GLOBAL_RETENTION_DAYS',
    'DELETION_MODE',
    'ENABLE_INTERNAL_SHARING',
    'SHOW_USERNAMES_IN_UI',
    'ENABLE_PUBLIC_SHARING',
    'VIDEO_RETENTION',
    'DISABLE_BROWSER_RECORDING',
)

# Early check for Inquire Mode configuration (needed for startup message)
ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()

# Auto-deletion and retention configuration

# Permission-based deletion control

# Internal sharing configuration

# Public sharing configuration

# Video retention - when enabled, video files keep their video stream for playback

# Log embedding status on startup. Two paths can power Inquire mode: a local
# sentence-transformers model (full image) or an OpenAI-compatible HTTP
# provider (works in the lite image too, as long as scikit-learn is present
# for cosine similarity, which it is in both images).
_inquire_uses_api = bool(os.environ.get('EMBEDDING_BASE_URL', '').strip())
try:
    from sklearn.metrics.pairwise import cosine_similarity as _has_sklearn  # noqa: F401
    _SKLEARN_AVAILABLE = True
except ImportError:
    _SKLEARN_AVAILABLE = False

if ENABLE_INQUIRE_MODE and EMBEDDINGS_AVAILABLE:
    print("✅ Inquire Mode: Full semantic search enabled (local embedding model)")
elif ENABLE_INQUIRE_MODE and _inquire_uses_api and _SKLEARN_AVAILABLE:
    print("✅ Inquire Mode: Full semantic search enabled (API embedding provider)")
elif ENABLE_INQUIRE_MODE and _inquire_uses_api and not _SKLEARN_AVAILABLE:
    print("⚠️  Inquire Mode: Basic text search only (scikit-learn missing, cannot rank API embeddings)")
elif ENABLE_INQUIRE_MODE and not EMBEDDINGS_AVAILABLE:
    print("⚠️  Inquire Mode: Basic text search only (embedding dependencies not available)")
    print("   To enable semantic search, install sentence-transformers locally OR set EMBEDDING_BASE_URL to use an OpenAI-compatible API.")
elif not ENABLE_INQUIRE_MODE:
    print("ℹ️  Inquire Mode: Disabled (set ENABLE_INQUIRE_MODE=true to enable)")

# Log auto-deletion status
if _self.ENABLE_AUTO_DELETION:
    if _self.GLOBAL_RETENTION_DAYS > 0:
        print(f"✅ Auto-deletion: Enabled (global retention: {_self.GLOBAL_RETENTION_DAYS} days, mode: {_self.DELETION_MODE})")
    else:
        print("⚠️  Auto-deletion: Enabled but no global retention period set (configure GLOBAL_RETENTION_DAYS)")
else:
    print("ℹ️  Auto-deletion: Disabled (set ENABLE_AUTO_DELETION=true to enable)")

# Log deletion permissions
from src.services.recording_deletion import users_can_delete as _users_can_delete  # noqa: E402
if _users_can_delete():
    print("ℹ️  User deletion: Enabled (all users can delete their recordings)")
else:
    print("🔒 User deletion: Restricted (only admins can delete recordings)")

# Log internal sharing status
if _self.ENABLE_INTERNAL_SHARING:
    username_visibility = "visible" if _self.SHOW_USERNAMES_IN_UI else "hidden"
    print(f"✅ Internal sharing: Enabled (usernames {username_visibility})")
else:
    print("ℹ️  Internal sharing: Disabled (set ENABLE_INTERNAL_SHARING=true to enable)")

# Log public sharing status
if _self.ENABLE_PUBLIC_SHARING:
    print("✅ Public sharing: Enabled (users can create public share links)")
else:
    print("🔒 Public sharing: Disabled (public share links are not allowed)")

# Log video retention status
if _self.VIDEO_RETENTION:
    print("✅ Video retention: Enabled (video files preserve video stream for playback)")
else:
    print("ℹ️  Video retention: Disabled (video uploads extract audio only)")

# Configure logging
log_level = os.environ.get('LOG_LEVEL', 'INFO').upper()
handler = logging.StreamHandler(sys.stdout)
handler.setLevel(log_level)
# File names are taken out of tracebacks above DEBUG (#620).
from src.utils.log_filters import FileNamesOutOfTracebacks as _LogFormatter
formatter = _LogFormatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
handler.setFormatter(formatter)

# Get the root logger and clear any existing handlers to avoid duplicates
root_logger = logging.getLogger()
root_logger.handlers.clear()
root_logger.setLevel(log_level)
root_logger.addHandler(handler)

# An incognito request logs metadata only, at every level: the record factory
# replaces every other record created while such a request runs.
from src.utils.incognito_logging import install as _install_incognito_logging
_install_incognito_logging()

# httpx logs each request URL at INFO: without its query string, which holds
# the initial prompt and the hotwords of a transcription request.
from src.utils.log_filters import install as _install_log_filters
_install_log_filters()

# Silence noisy markdown extension debug logs
markdown_logger = logging.getLogger('MARKDOWN')
markdown_logger.setLevel(logging.WARNING)

# --- Rate Limiting Setup (will be configured after app creation) ---
# RATELIMIT_ENABLED (default true) lets the test suite and any deployment that
# fronts its own rate limiting turn Flask-Limiter off. The per-endpoint auth
# limits (login/register/password-reset) are applied via the rate_limit
# decorator in src/api/auth.py and src/api/tokens.py.
_RATELIMIT_ENABLED = os.environ.get('RATELIMIT_ENABLED', 'true').lower() != 'false'
def _token_request_exempt():
    # Token traffic has per-token limits (src/utils/token_auth.require_scope);
    # the app-wide per-IP defaults apply to session traffic only (mailr spec G1).
    from src.utils.token_auth import is_token_request
    return is_token_request()


limiter = Limiter(
    get_remote_address,
    app=None,  # Defer initialization
    default_limits=["5000 per day", "1000 per hour"],
    default_limits_exempt_when=_token_request_exempt,
    enabled=_RATELIMIT_ENABLED,
)

# --- Utility Functions ---
# Utility functions (JSON parsing, markdown, datetime, security) have been extracted
# to src/utils/ and imported at the top of this file

# Who may do what with a recording: src/services/recording_access.py
from src.services.recording_access import editable_recording_ids, has_recording_access, is_owner  # noqa: E402,F401


def get_user_recording_status(recording, user):
    """
    Get the inbox and highlighted status for a recording from a user's perspective.

    For owners: Returns status from Recording model
    For shared recipients: Returns status from SharedRecordingState (creates default if not exists)

    Args:
        recording: Recording object
        user: User object (typically current_user)

    Returns:
        Tuple of (is_inbox, is_highlighted)
    """
    # Owner uses the Recording model's global fields
    if is_owner(recording, user):
        return (recording.is_inbox, recording.is_highlighted)

    # Shared recipient uses SharedRecordingState
    state = SharedRecordingState.query.filter_by(
        recording_id=recording.id,
        user_id=user.id
    ).first()

    if state:
        return (state.is_inbox, state.is_highlighted)
    else:
        # Return defaults if no state exists yet (inbox=True, highlighted=False)
        return (True, False)


def set_user_recording_status(recording, user, is_inbox=None, is_highlighted=None, commit=True):
    """
    Set the inbox and/or highlighted status for a recording from a user's perspective.

    For owners: Updates Recording model
    For shared recipients: Updates or creates SharedRecordingState

    Args:
        recording: Recording object
        user: User object (typically current_user)
        is_inbox: Boolean or None (None means don't change)
        is_highlighted: Boolean or None (None means don't change)
        commit: False leaves the commit to the caller (the API v1 PATCH routes)

    Returns:
        Tuple of (is_inbox, is_highlighted) after update
    """
    # Owner updates the Recording model's global fields
    if is_owner(recording, user):
        if is_inbox is not None:
            recording.is_inbox = is_inbox
        if is_highlighted is not None:
            recording.is_highlighted = is_highlighted
        if commit:
            db.session.commit()
        return (recording.is_inbox, recording.is_highlighted)

    # Shared recipient uses SharedRecordingState
    state = SharedRecordingState.query.filter_by(
        recording_id=recording.id,
        user_id=user.id
    ).first()

    if not state:
        # Create new state with defaults
        state = SharedRecordingState(
            recording_id=recording.id,
            user_id=user.id,
            is_inbox=True,
            is_highlighted=False
        )
        db.session.add(state)

    # Update the requested fields
    if is_inbox is not None:
        state.is_inbox = is_inbox
    if is_highlighted is not None:
        state.is_highlighted = is_highlighted

    if commit:
        db.session.commit()
    return (state.is_inbox, state.is_highlighted)


def enrich_recording_dict_with_user_status(recording_dict, recording, user):
    """
    Enrich a recording dictionary with per-user status (inbox, highlighted).

    This should be called after recording.to_dict() or recording.to_list_dict()
    to replace the owner's status with the current user's per-user status.

    Args:
        recording_dict: Dictionary from recording.to_dict() or recording.to_list_dict()
        recording: Recording object
        user: User object (typically current_user)

    Returns:
        The enriched recording_dict (modified in place, but also returned for convenience)
    """
    user_inbox, user_highlighted = get_user_recording_status(recording, user)
    recording_dict['is_inbox'] = user_inbox
    recording_dict['is_highlighted'] = user_highlighted
    from src.services.recording_state import get_user_archived
    recording_dict['is_archived'] = get_user_archived(recording, user)
    return recording_dict


app = Flask(__name__, 
            template_folder='../templates',
            static_folder='../static')


class _DbIdConverter(IntegerConverter):
    """<int:...> for the ids in the app's routes: at most DB_INT_MAX, the
    largest value of an Integer column, unless a rule says otherwise. A
    larger id names no row, so the URL matches no route and answers 404 at
    routing, before a lookup by it can overflow into a 500 (#664, #676,
    #677)."""

    def __init__(self, map, *args, **kwargs):
        if not args:
            kwargs.setdefault('max', DB_INT_MAX)
        super().__init__(map, *args, **kwargs)


# Before any blueprint registers, so every <int:...> rule uses it.
app.url_map.converters['int'] = _DbIdConverter
# Use environment variables or default paths for Docker compatibility
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('SQLALCHEMY_DATABASE_URI', 'sqlite:////data/instance/transcriptions.db')
app.config['UPLOAD_FOLDER'] = os.environ.get('UPLOAD_FOLDER', '/data/uploads')

# Static files ship with no Cache-Control by default, which lets browsers
# apply heuristic freshness (often days/weeks for rarely-changed files).
# After an image upgrade that served users a mix of new templates and stale
# JS/locale JSON — a blank UI with "Translation not found" spam (issue #357).
# max-age=0 forces a cheap conditional revalidation (304 unless changed).
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

# Connection pool sized for the request and job threads of a process (#667):
# DB_POOL_SIZE, DB_MAX_OVERFLOW, DB_POOL_TIMEOUT (src/utils/db_pool.py).
from src.utils.db_pool import pool_options as _pool_options
_engine_options = _pool_options(os.environ, app.config['SQLALCHEMY_DATABASE_URI'])
# SQLite concurrency settings for multi-worker job queue
if 'sqlite' in app.config['SQLALCHEMY_DATABASE_URI']:
    _engine_options.update({
        'connect_args': {
            'timeout': 30,  # Wait up to 30 seconds for locked database
            'check_same_thread': False  # Allow multi-threaded access
        },
        'pool_pre_ping': True  # Verify connections before use
    })
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = _engine_options
# MAX_CONTENT_LENGTH will be set dynamically after database initialization
# Set a secret key for session management and CSRF protection.

# The old code fell back to a hardcoded constant when SECRET_KEY was unset.
# That key signs the session cookie AND itsdangerous password-reset tokens,
# so a publicly-known value lets anyone forge a session cookie for any
# user_id (instant admin takeover) and mint valid reset tokens. resolve_secret_key
# refuses the known-bad default and, when nothing is configured, auto-generates
# a strong per-deployment key and persists it — so a self-hoster who never sets
# the env var is secure by default instead of silently exploitable. (The key
# only signs sessions/tokens; it does not encrypt stored data, so a lost key
# means a one-time re-login, never data loss.)
from src.utils.security import resolve_secret_key as _resolve_secret_key

try:
    _secret_key, _secret_key_action = _resolve_secret_key(
        os.environ.get('SECRET_KEY'),
        app.config['SQLALCHEMY_DATABASE_URI'],
        key_file=os.environ.get('SECRET_KEY_FILE') or None,
    )
except ValueError as _sk_exc:
    raise RuntimeError(str(_sk_exc))
app.config['SECRET_KEY'] = _secret_key
# The file digests of the log are keyed by a value derived from the secret, so
# that a guessed file name cannot be confirmed from a log line (#620).
from src.utils.log_filters import configure as _configure_log_labels
_configure_log_labels(secret_key=_secret_key, private_dirs=[
    app.config['UPLOAD_FOLDER'],
    os.environ.get('FILE_STORAGE_STAGING_DIR', ''),
    os.environ.get('AUTO_PROCESS_WATCH_DIR', '/data/auto-process'),
    os.environ.get('AUTO_EXPORT_DIR', '/data/exports'),
])
if _secret_key_action == 'generated':
    app.logger.warning(
        "SECRET_KEY was not set; generated a strong random key and persisted "
        "it under the instance directory. It is included in a normal data-volume "
        "backup; set SECRET_KEY explicitly for multi-host or key-rotation setups."
    )
elif _secret_key_action == 'ephemeral':
    app.logger.error(
        "SECRET_KEY not set and an auto-generated key could not be persisted. "
        "Using an ephemeral key: sessions will not survive a restart. Set "
        "SECRET_KEY to fix this."
    )

# Apply ProxyFix to handle headers from a reverse proxy (like Nginx or Caddy)
# This is crucial for request.is_secure to work correctly behind an SSL-terminating proxy.
# TRUSTED_PROXY_HOPS is the hop count; TRUSTED_PROXIES, when set, limits the
# forwarded headers to requests from those peers (#498, #501).
from src.utils.proxy import TrustedProxyMiddleware, log_proxy_trust
# Byte ranges seek to their start instead of reading the file up to it (#710).
from src.utils.file_wrapper import SeekableFileWrapperMiddleware
app.wsgi_app = TrustedProxyMiddleware(SeekableFileWrapperMiddleware(app.wsgi_app))
log_proxy_trust()

# --- Secure Session Cookie Configuration ---
# Default is False so http://localhost / LAN deployments continue to
# work out of the box. Production HTTPS deployments should set
# SESSION_COOKIE_SECURE=true so the session cookie is only sent over
# TLS. Default-on would silently log users out on a fresh HTTP install,
# which is a worse failure mode for the most common self-hosted setup.
app.config['SESSION_COOKIE_SECURE'] = (
    os.environ.get('SESSION_COOKIE_SECURE', 'false').lower() == 'true'
)
app.config['SESSION_COOKIE_HTTPONLY'] = True  # Still protect against XSS
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'  # CSRF protection

# Remember-me cookie (#437). Flask-Login's defaults are a 365-day cookie with
# no Secure flag and no SameSite attribute. It now follows the session
# cookie's Secure setting, is SameSite=Lax, and lasts REMEMBER_COOKIE_DAYS
# (default 30) from the sign-in. It is set only when "Remember me" is ticked:
# REMEMBER_COOKIE_REFRESH_EACH_REQUEST stays off, because with it Flask-Login
# sets the cookie on every response for every signed-in user.
app.config['REMEMBER_COOKIE_SECURE'] = app.config['SESSION_COOKIE_SECURE']
app.config['REMEMBER_COOKIE_HTTPONLY'] = True
app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'
try:
    _remember_days = max(1, int(os.environ.get('REMEMBER_COOKIE_DAYS', '30')))
except ValueError:
    _remember_days = 30
app.config['REMEMBER_COOKIE_DURATION'] = timedelta(days=_remember_days)

# --- Security response headers ---
# Set at the app level so a deployment WITHOUT a hardening reverse proxy is
# still protected (previously the app set only X-Robots-Tag, leaving direct /
# plain-proxy deployments with no clickjacking, MIME-sniffing, or CSP defense).
# All are `setdefault`-applied in add_security_headers so an operator's proxy
# can still override them.
#
# CSP note: the frontend loads Vue's full build (in-DOM template compiler, so
# script execution needs 'unsafe-eval') and bootstraps from inline <script>
# blocks in every template ('unsafe-inline'), so the script-src cannot be
# locked down without a frontend build step that precompiles templates and
# adds per-response nonces. The policy still meaningfully constrains object-src,
# base-uri, form-action, frame-ancestors, and the connect/img/media/font
# origins. Override the whole policy via CONTENT_SECURITY_POLICY, or disable
# the block with SECURITY_HEADERS_ENABLED=false.
SECURITY_HEADERS_ENABLED = os.environ.get('SECURITY_HEADERS_ENABLED', 'true').lower() == 'true'
# Disable browser microphone/recording in the frontend. When ON, the app
# hides the "Record" tab, never calls getUserMedia/getDisplayMedia, and the
# Permissions-Policy header denies the microphone and screen capture for
# this origin. The server also refuses new recorder sessions and the quota
# exemption of in-app recordings (src/api/recording_sessions.py,
# src/services/recording_ingestion.py).
# The microphone is ENABLED by default; set the flag to true only when
# browser recording must be explicitly disabled.
# Read through src/utils/system_settings.py (key disable_browser_recording,
# .env DISABLE_BROWSER_RECORDING): it is a hot setting, so a value saved in
# System Settings applies at the next read and .env applies until then.
# Also read in src/api/recordings.py (index()) for the data-microphone-disabled
# attribute on the frontend.
_DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob: data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "worker-src 'self' blob:; "
    "manifest-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)
CONTENT_SECURITY_POLICY = os.environ.get('CONTENT_SECURITY_POLICY', _DEFAULT_CSP).strip()
# HSTS is only meaningful (and only emitted) over HTTPS. Configurable so
# operators terminating TLS elsewhere can tune or disable it.
HSTS_HEADER_VALUE = os.environ.get(
    'HSTS_HEADER', 'max-age=63072000; includeSubDomains'
).strip()
if app.config['SESSION_COOKIE_SECURE']:
    app.logger.info("Session cookies marked Secure (HTTPS-only)")
else:
    app.logger.info(
        "Session cookies are NOT marked Secure. Set "
        "SESSION_COOKIE_SECURE=true for production HTTPS deployments."
    )

# Import database instance from extracted module
from src.database import db
db.init_app(app)

# updated_at and tombstones for API clients (mailr spec G2)
from src.services.recording_changes import register_change_tracking
register_change_tracking()

# Import all models from extracted modules
from src.models import User, SharedRecordingState

# Re-exports kept for tests and scripts that import them from src.app. The
# repeated name marks each one as a deliberate re-export, so F401 stays clean.
from src.models import (
    InquireSession as InquireSession,
    Recording as Recording,
    TranscriptChunk as TranscriptChunk,
)
from src.services.embeddings import (
    deserialize_embedding as deserialize_embedding,
    generate_embeddings as generate_embeddings,
    process_recording_chunks as process_recording_chunks,
    serialize_embedding as serialize_embedding,
)
from src.transcript_chunking import chunk_transcription as chunk_transcription
from src.utils import (
    extract_json_object as extract_json_object,
    preprocess_json_escapes as preprocess_json_escapes,
    safe_json_loads as safe_json_loads,
)

# The task module is loaded at startup, as before, so an import error in it
# fails the start instead of the first job a worker picks up.
import src.tasks.processing  # noqa: F401,E402

# Import configuration helpers
from src.config.version import get_version

# Initialize Flask-Login and other extensions
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'auth.login'
login_manager.login_message_category = 'info'
bcrypt = Bcrypt()
bcrypt.init_app(app)
# Rate-limit headers, including Retry-After on 429 (mailr spec G1).
app.config.setdefault("RATELIMIT_HEADERS_ENABLED", True)
# The default in-memory storage counts in each gunicorn worker separately, so
# every limit is in effect multiplied by the number of workers. A shared
# backend (redis:// with the bundled client; memcached:// needs pymemcache)
# makes the limits exact (#484).
# While that backend is unreachable, counting falls back to memory instead of
# failing the request.
if os.environ.get("RATELIMIT_STORAGE_URI"):
    app.config.setdefault("RATELIMIT_STORAGE_URI", os.environ["RATELIMIT_STORAGE_URI"])
    app.config.setdefault("RATELIMIT_IN_MEMORY_FALLBACK_ENABLED", True)
limiter.init_app(app)


def _gunicorn_worker_count():
    """The number of gunicorn workers, as far as this process can tell;
    None when it is not running under gunicorn or the number is not known.

    gunicorn does not publish it. A worker is forked from the master and
    shares its command line, so --workers/-w is read from sys.argv, then
    from GUNICORN_CMD_ARGS, then from WEB_CONCURRENCY (gunicorn's own
    default). A gunicorn.conf.py that sets workers is not read: None."""
    import shlex
    if 'gunicorn' not in os.path.basename(sys.argv[0] if sys.argv else ''):
        return None
    for args in (sys.argv[1:], shlex.split(os.environ.get('GUNICORN_CMD_ARGS', ''))):
        for i, arg in enumerate(args):
            value = None
            if arg in ('-w', '--workers') and i + 1 < len(args):
                value = args[i + 1]
            elif arg.startswith('--workers='):
                value = arg.split('=', 1)[1]
            elif arg.startswith('-w') and arg[2:].isdigit():
                value = arg[2:]
            if value is not None and value.strip().isdigit():
                return int(value)
    concurrency = os.environ.get('WEB_CONCURRENCY', '')
    return int(concurrency) if concurrency.strip().isdigit() else None


def _log_rate_limit_storage():
    """One log line at startup, once per process (each gunicorn worker
    imports the app), when the limits count in this process's memory
    (#678): a WARNING when more than one worker is known to run, since
    every limit is then in effect multiplied by their number; an INFO when
    the number of workers cannot be told."""
    if not _RATELIMIT_ENABLED or app.config.get('RATELIMIT_STORAGE_URI'):
        return
    workers = _gunicorn_worker_count()
    if workers is not None and workers > 1:
        app.logger.warning(
            "Rate limits are counted in the memory of each of the %d gunicorn workers, so each limit "
            "allows up to %d times its number. Set RATELIMIT_STORAGE_URI (for example redis://...) "
            "to count them in one place.", workers, workers)
    elif workers is None and 'gunicorn' in os.path.basename(sys.argv[0] if sys.argv else ''):
        app.logger.info(
            "Rate limits are counted in this process's memory; with several gunicorn workers each "
            "limit allows that many times its number. RATELIMIT_STORAGE_URI counts them in one place.")


_log_rate_limit_storage()

# LDAP sign-in: whether it is on, and a warning for each unsafe setting
from src.auth.ldap_signin import log_startup as _log_ldap_startup
_log_ldap_startup(app.logger)


from flask_limiter.errors import RateLimitExceeded as _RateLimitExceeded


@app.errorhandler(_RateLimitExceeded)
def _rate_limit_exceeded(e):
    """The limiter's own 429 response, plus Retry-After in seconds (mailr spec G1)."""
    import time as _time
    resp = e.get_response()
    retry = None
    try:
        current = limiter.current_limit
        if current is not None:
            retry = max(1, int(current.reset_at - _time.time()))
    except Exception:
        retry = None
    if retry is None:
        try:
            retry = int(e.limit.limit.get_expiry())
        except Exception:
            retry = 60
    from src.utils.token_auth import is_token_request, user_rate_key
    if is_token_request():
        # API clients get JSON that says which budget ran out: the token's own
        # or the one all tokens of the account share (#484).
        from flask import jsonify
        account = getattr(e.limit, 'key_func', None) is user_rate_key
        resp = jsonify({
            'error': e.description,
            'code': 'account_rate_limit_exceeded' if account else 'token_rate_limit_exceeded',
            'limit': str(e.limit.limit),
        })
        resp.status_code = 429
    resp.headers["Retry-After"] = str(retry)
    return resp

_AUDIO_PATH = re.compile(r'/audio/\d+')

# Exempt frequently-polled status endpoints from rate limiting
@limiter.request_filter
def exempt_status_endpoints():
    """Exempt status polling endpoints from rate limiting."""
    from flask import request
    # Exempt status endpoints that are polled frequently during processing.
    # /api/v1/sso/status needs no authentication and keeps its per-IP limit.
    if request.path == '/api/v1/sso/status':
        return False
    if '/status' in request.path and request.method == 'GET':
        return True
    if request.path.endswith('/batch-status') and request.method == 'POST':
        return True
    # Exempt job queue status polling (polled every 5-30 seconds during processing)
    if request.path == '/api/recordings/job-queue-status' and request.method == 'GET':
        return True
    # Exempt server-side recording-session endpoints (#287). These are the
    # RECOMMENDED path for multi-hour recordings, which stream one chunk every
    # few seconds — at the default 5s cadence a recording emits ~720 chunks/hour,
    # and the global IP limit (1000/hour, 5000/day) is shared with all the
    # user's other requests, so a long session would otherwise start getting
    # 429'd partway through and lose its streaming guarantee. The endpoints are
    # login-protected, ownership-checked, and already bounded per user by
    # RECORDING_SESSION_MAX_BYTES_PER_USER / RECORDING_SESSION_MAX_CHUNK_BYTES,
    # so IP-based rate limiting is the wrong control here.
    if request.path.startswith('/upload/session'):
        return True
    # Exempt media playback for signed-in users (#539). A browser reads a
    # recording through HTTP range requests, and a fragmented MP4 (the format
    # OBS writes) costs one request per fragment on load and on every seek:
    # a 30-minute video used 700+ requests, enough to exhaust the hourly IP
    # limit and block playback of every recording for up to an hour. The
    # route is login-protected and access-checked; the public share route
    # keeps its limit.
    if request.method == 'GET' and _AUDIO_PATH.fullmatch(request.path):
        from flask_login import current_user
        if current_user.is_authenticated:
            return True
    return False

@app.before_request
def record_last_active():
    """Note the time of this use of the signed-in account (admin user list).

    A request of an account counts, from a browser session or with an API
    token, unless its route is one that an open tab requests on a timer
    (src/services/last_active.py holds the list). This runs before the checks
    below, so a request that one of them refuses (a CSRF rejection, a token
    scope the route does not allow) still counts. The write is made outside
    the session of the request, waits a fraction of a second at most and
    swallows its errors, so it can neither delay nor fail the request.
    """
    from src.services.last_active import counts_as_activity, record_activity
    if not counts_as_activity(request.endpoint):
        return
    if not current_user.is_authenticated:
        return
    record_activity(current_user)


@app.before_request
def refuse_query_token_writes():
    """?token= is deprecated and read-only (#500).

    resolve_request_token() ignores a token supplied only as ?token= on any
    method other than GET and HEAD. Such a request is answered here with 401
    and a clear error, before the CSRF check and before any view runs. A
    browser session takes precedence over a token, as in Flask-Login.
    """
    if not request.endpoint or request.endpoint == 'static':
        return
    from src.utils.token_auth import query_token_disabled, query_token_refused, signed_in_by_session
    if signed_in_by_session():
        return
    if query_token_disabled():
        # api_query_tokens_enabled is off (privacy review A4).
        resp = jsonify(api_error('query_token_disabled'))
        resp.status_code = 401
        resp.headers['WWW-Authenticate'] = 'Bearer error="invalid_request"'
        return resp
    if query_token_refused():
        resp = jsonify(api_error('query_token_read_only'))
        resp.status_code = 401
        resp.headers['WWW-Authenticate'] = 'Bearer error="invalid_request"'
        return resp


class TokenAwareCSRFProtect(CSRFProtect):
    """Flask-WTF's CSRF protection, with a per-request bypass for valid
    header-only API tokens.

    Flask-WTF's own before_request hook (WTF_CSRF_CHECK_DEFAULT, on) runs
    the check, so CSRF protection does not depend on a hook of this
    application (#690). Only the two decisions below are changed.

    GHSA-x4q4-3ww4-h329 (Irina Iarlykanova): an earlier hook called
    ``csrf.exempt(view_func)`` from a request handler, which mutated
    Flask-WTF's process-global ``_exempt_views`` set for the rest of the
    worker's lifetime, so any cross-origin request with ``?token=anything``
    disabled CSRF on its endpoint. The bypass is a per-request decision
    and never changes the exemption sets.
    """

    def _is_exempt(self):
        """The registration-time exemptions (``csrf.exempt(view)`` and
        ``csrf.exempt(blueprint)`` at import time).

        The exempt blueprints (api_v1_bp, webhooks_bp) exist for token
        clients. A request that carries a browser session or remember-me
        cookie is signed in by that cookie, so it still needs a CSRF token,
        which the web UI sends (#478).
        """
        view = current_app.view_functions.get(request.endpoint)
        if view is not None and f"{view.__module__}.{view.__name__}" in self._exempt_views:
            return True
        if current_app.blueprints.get(request.blueprint) in self._exempt_blueprints:
            remember_cookie = current_app.config.get('REMEMBER_COOKIE_NAME', 'remember_token')
            from src.utils.token_auth import signed_in_by_session
            return not signed_in_by_session() and remember_cookie not in request.cookies
        return False

    def protect(self, apply_exemptions=False):
        """Flask-WTF's check, skipped for a valid API token in a header.

        Tokens are accepted only from the Authorization, X-API-Token and
        API-Token headers. The query-string token is never honoured here,
        because a Simple Cross-Origin Request can carry one without a CORS
        preflight (GHSA-x4q4-3ww4-h329).
        """
        if apply_exemptions and (not request.endpoint or self._is_exempt()):
            return
        if request.method not in current_app.config['WTF_CSRF_METHODS']:
            return

        # A valid header API token comes from a programmatic client, and
        # CSRF does not apply. The token is validated against the DB.
        from src.utils.token_auth import (extract_token_from_request, load_user_from_token_headers_only,
                                          signed_in_by_session)
        if load_user_from_token_headers_only() is not None:
            return

        # A token in a header that is not valid (unknown, expired or revoked)
        # comes from a programmatic client, which needs to hear that its
        # credentials failed: 401, not a CSRF 400 (#672). The request is
        # refused either way, so no check is skipped. A browser session keeps
        # the CSRF check, and a request without any credentials (a login or
        # register form among them) still gets it too.
        if extract_token_from_request(headers_only=True) and not signed_in_by_session():
            resp = jsonify(api_error('authentication_required'))
            resp.status_code = 401
            resp.headers['WWW-Authenticate'] = 'Bearer error="invalid_token"'
            abort(resp)

        # The standard check. A failure raises CSRFError, which
        # handle_csrf_error below turns into a 400 response.
        super().protect(apply_exemptions=False)


# Registered here, so its before_request hook runs after record_last_active
# and refuse_query_token_writes, as the check of this application did.
csrf = TokenAwareCSRFProtect(app)


@app.before_request
def enforce_token_scopes():
    """Scoped API tokens (mailr spec G1), checked before any view runs.

    Sessions and full tokens (scopes NULL, every token made before scopes) pass
    unchanged. A scoped token must come from a header, may only reach routes
    marked with require_scope, and must hold every scope the route needs.
    A refused request therefore has no side effect and fires no webhook.

    A scope in EXPLICIT_SCOPES (voice, #705) is the exception for full tokens:
    a full token does not include it and is refused on a route that needs it.
    """
    if not request.endpoint or request.endpoint == 'static':
        return
    from src.utils.token_auth import resolve_request_token, scope_error_response, signed_in_by_session
    if signed_in_by_session():
        return  # a browser session takes precedence over a token, as in Flask-Login
    api_token, via_query = resolve_request_token()
    if api_token is None:
        return
    if api_token.scope_set is None:
        from src.models.api_token import EXPLICIT_SCOPES
        full_view = app.view_functions.get(request.endpoint)
        explicit = (getattr(full_view, '_required_scopes', None) or frozenset()) & EXPLICIT_SCOPES
        if explicit:
            return scope_error_response(explicit, api_token)
        return
    if via_query:
        resp = jsonify({'error': translate('server.apiError.scoped_token_header_only'),
                        'code': 'invalid_token'})
        resp.status_code = 401
        return resp
    view = app.view_functions.get(request.endpoint)
    required = getattr(view, '_required_scopes', None)
    if required is None:
        return scope_error_response(None, api_token)
    missing = required - api_token.scope_set
    if missing:
        return scope_error_response(missing, api_token)



def _csrf_rejection_message(reason):
    """Turn a Flask-WTF CSRFError description into something an admin can act on.

    Token failures (missing, expired, mismatched) are fixed by reloading the
    page. The two referrer failures are not: Flask-WTF checks the Referer
    header on every HTTPS request, so a proxy that strips it or rewrites the
    Host header makes every POST fail, however often the token is refreshed
    (issue #388). Those get a message that names the proxy setting.
    """
    if 'referrer header is missing' in reason:
        return False, translate('server.apiError.csrf_referrer_missing')
    if 'referrer does not match' in reason:
        referrer_host = urlparse(request.referrer or '').netloc
        if not referrer_host:
            return False, translate('server.apiError.csrf_referrer_mismatch_unknown', host=request.host)
        return False, translate('server.apiError.csrf_referrer_mismatch',
                                referrerHost=referrer_host, host=request.host)
    return True, translate('server.apiError.csrf_session_expired')


def _same_origin_request():
    """True when the Origin header, or the Referer when there is no Origin,
    names this host. Browsers send Origin on every cross-site POST."""
    origin = request.headers.get('Origin')
    if origin and origin != 'null':
        return urlparse(origin).netloc == request.host
    if origin == 'null':
        return False
    referrer = request.referrer
    return bool(referrer) and urlparse(referrer).netloc == request.host


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    """Answer fetch/XHR callers with JSON that says why CSRF validation failed.

    Flask-WTF's default is an HTML 400 page. The frontend cannot tell a
    referrer failure from an expired token in that page, so it refreshes the
    token, retries, fails again and shows a generic error, while the server
    logs nothing. Browser form posts still get the HTML page.
    """
    reason = error.description or ''
    retryable, message = _csrf_rejection_message(reason.lower())
    app.logger.warning(
        'CSRF validation failed for %s %s: %s (Referer host: %s, request host: %s, scheme: %s)',
        request.method, request.path, reason,
        urlparse(request.referrer or '').netloc or '-', request.host, request.scheme,
    )
    is_form_navigation = (
        request.mimetype in ('application/x-www-form-urlencoded', 'multipart/form-data')
        and 'text/html' in request.headers.get('Accept', '')
    )
    if is_form_navigation:
        same_origin = _same_origin_request()
        # Sign out from a page whose token has expired. Only a request from
        # Speakr's own pages is accepted, so a cross-site form still cannot
        # sign anyone out.
        if request.endpoint == 'auth.logout' and same_origin:
            from flask_login import logout_user
            from src.api.auth import signed_out_redirect
            logout_user()
            return signed_out_redirect()
        # Any other form with an expired or missing token: back to the page
        # it was sent from, with a message, in place of a bare 400 page.
        if retryable and same_origin and request.referrer:
            flash(translate('server.flash.pageExpired'), 'warning')
            return redirect(request.referrer)
        return error
    return jsonify({
        'error': message,
        'csrf_reason': reason,
        'csrf_retryable': retryable,
    }), 400


@app.errorhandler(RequestEntityTooLarge)
def handle_request_entity_too_large(_error):
    """Keep oversized requests JSON-shaped even when parsing fails early."""
    limit_mb = float(app.config['MAX_CONTENT_LENGTH']) / (1024 * 1024)
    return jsonify({
        **api_error('file_too_large_max', maxSize=format_number(limit_mb)),
        'max_size_mb': limit_mb,
        'effective_limit_mb': limit_mb,
        'audio_only_mode': False,
    }), 413


# Add context processor to make 'now' available to all templates
@app.context_processor
def inject_now():
    return {'now': datetime.now()}

# Expose the app version to templates so the service worker registration URL
# (and therefore its cache namespace) changes on every release, forcing the
# browser to install the new worker and refetch the app shell (issue #357).
_app_version = get_version()

@app.context_processor
def inject_app_version():
    return {'app_version': _app_version}

# js_module_url() and js_module_preload() for the templates: the entry files
# of the JavaScript bundle (static/dist, scripts/build_js.sh) when it is
# built, else the source modules under static/js (#725).
from src.utils import js_bundle as _js_bundle
_js_bundle.init_app(app, _app_version)
# Versioned static files (?v=<app version>) of a built release are kept by
# the browser for 30 days; STATIC_IMMUTABLE_CACHE=false: not registered.
# Registered after js_bundle's hook, so it runs before it, and the one-year
# header of a hashed bundle file is set last.
from src.utils import static_cache as _static_cache
_static_cache.init_app(app)

from src.utils.assistant_limits import MAX_QUESTION_CHARS as _max_question_chars

@app.context_processor
def inject_assistant_limits():
    """The longest question the chat routes accept, for the composer's maxlength (#634)."""
    return {'max_question_chars': _max_question_chars}

from src.utils.i18n_bootstrap import i18n_bootstrap as _i18n_bootstrap

@app.context_processor
def inject_i18n_bootstrap():
    """Translations embedded in pages that load i18n.js (includes/i18n_bootstrap.html)."""
    return {'i18n_bootstrap': _i18n_bootstrap}

@app.context_processor
def inject_account_theme():
    """The theme saved with the signed-in user's account (D#419), for
    includes/theme_account.html. None for a visitor who is not signed in.

    theme_defaults is the color scheme and UI theme a page shows when neither
    the account nor the browser has one saved: for a signed-in account, the
    meaning of NULL (blue, the default theme); for a visitor, the look for new accounts
    (src/config/ui_themes.py new_user_theme), so a fresh install's sign-in
    page looks like a new account."""
    from flask import has_request_context
    from flask_login import current_user
    from src.config import ui_themes
    if not has_request_context() or not current_user.is_authenticated:
        return {'account_theme': None,
                'theme_defaults': {'colorScheme': ui_themes.new_user_color_scheme(),
                                   'uiTheme': ui_themes.new_user_theme()}}
    return {'account_theme': {'dark': current_user.theme_dark_mode,
                              'scheme': current_user.theme_color_scheme,
                              'ui_theme': current_user.ui_theme},
            'theme_defaults': {'colorScheme': ui_themes.DEFAULT_COLOR_SCHEME,
                               'uiTheme': ui_themes.DEFAULT_THEME}}


@app.context_processor
def inject_ui_themes():
    """UI themes (src/config/ui_themes.py) for includes/ui_theme.html, the
    theme cards (includes/ui_theme_picker.html) and the template slots
    (themes/slot.html). Only available themes are listed."""
    from flask import has_request_context, url_for
    from flask_login import current_user
    from src.config import ui_themes
    from src.utils.localization import translate

    def static_url(path):
        return url_for('static', filename=path) if has_request_context() else '/static/' + path

    available = ui_themes.available_themes()
    signed_in = has_request_context() and current_user.is_authenticated
    return {
        'ui_theme_assets': {t.id: (static_url(t.stylesheet) if t.stylesheet else '') for t in available},
        'ui_theme_choices': [{'id': t.id, 'name': translate(t.name_key),
                              'description': translate(t.description_key),
                              'preview_url': static_url(t.preview)} for t in available],
        'ui_theme_labels': {key: translate(f'uiTheme.{key}')
                            for key in ('title', 'help', 'appearance', 'colorSchemeLink')},
        'account_ui_theme': ui_themes.resolve_theme(current_user.ui_theme) if signed_in
                            else ui_themes.DEFAULT_THEME,
        'ui_theme_slot_overrides': ui_themes.slot_overrides,
    }


@app.context_processor
def inject_loading_overlay_text():
    """Text of the full-page loading overlay (includes/loading_overlay.html),
    which is drawn before the page's scripts and their translations load."""
    from src.utils.localization import translate
    return {'loading_overlay_text': {
        'loading': translate('common.loading'),
        'stalled': translate('server.loadingOverlay.stalled'),
        'reload': translate('server.loadingOverlay.reload'),
    }}


@app.context_processor
def inject_assistant_name():
    """The assistant's name (src/utils/assistant_name.py) for the templates,
    and for scripts through includes/i18n_bootstrap.html
    (window.speakrAssistantName). The default for a visitor."""
    from flask import has_request_context
    from flask_login import current_user
    from src.utils.assistant_name import assistant_name_of, assistant_initial
    user = current_user if has_request_context() and current_user.is_authenticated else None
    name = assistant_name_of(user)
    return {'assistant_name': name, 'assistant_initial': assistant_initial(name)}


@app.context_processor
def inject_recording_status():
    """The status sets (src/models/recording_status.py) for the server-rendered templates."""
    from src.models import recording_status
    return {'recording_status': recording_status}


@app.context_processor
def inject_inquire_mode_flag():
    """The shared header shows the Inquire button on every page."""
    return {'inquire_mode_enabled': ENABLE_INQUIRE_MODE}


@app.context_processor
def inject_help_center_link():
    """Optional custom help link in the user menu (#371).

    Admins hosting their own FAQ/tutorial page set HELP_CENTER_URL (and
    optionally HELP_CENTER_LABEL) to surface it prominently for users.
    """
    return {
        'help_center_url': system_settings.get('help_center_url') or '',
        'help_center_label': system_settings.get('help_center_label') or '',
    }

@app.context_processor
def inject_registration_flag():
    """The login page offers the register link only when /register accepts (#479)."""
    from src.api.auth import registration_enabled
    return {'registration_enabled': registration_enabled()}

@app.context_processor
def inject_ui_languages():
    """The interface languages, for the selects that list them."""
    from src.utils.localization import UI_LANGUAGES
    return {'ui_languages': UI_LANGUAGES}

@app.context_processor
def inject_output_languages():
    """Shared list of output/translation target language names (#translation)."""
    from src.utils.language import OUTPUT_LANGUAGES
    return {'output_languages': OUTPUT_LANGUAGES}

@app.context_processor
def inject_group_admin_status():
    """Inject is_group_admin flag and the admin-group list into all templates.

    user_admin_groups feeds the shared tag/folder modals (group assignment
    dropdown), which render on the account page AND the main app now that
    tags/folders can be created inline from the upload dialog.
    """
    from flask_login import current_user
    from src.models.organization import GroupMembership

    user_admin_groups = []
    can_create_groups = False
    if current_user.is_authenticated:
        # Users who may create groups reach the group management page (#576)
        from src.api.groups import can_create_groups as _can_create_groups
        can_create_groups = _can_create_groups(current_user)
        memberships = GroupMembership.query.filter_by(
            user_id=current_user.id,
            role='admin'
        ).all()
        user_admin_groups = [
            {'id': m.group.id, 'name': m.group.name}
            for m in memberships if m.group
        ]

    return {
        'is_group_admin': bool(user_admin_groups),
        'user_admin_groups': user_admin_groups,
        'can_create_groups': can_create_groups,
    }

# Ensure upload and instance directories exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Ensure upload and instance directories exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
# Assuming the instance folder is handled correctly by Flask or created by the container entrypoint
# os.makedirs(os.path.dirname(app.config['SQLALCHEMY_DATABASE_URI'].replace('sqlite:///', '/')), exist_ok=True)


# --- User loader for Flask-Login ---
@login_manager.user_loader
def load_user(user_id):
    # "<id>" or "<id>:<session_version>" (see User.get_id). A sign-in made
    # before the password was last set carries an older version and is
    # refused (#437).
    uid, _, version = str(user_id).partition(':')
    try:
        user = db.session.get(User, int(uid))
        version = int(version or 0)
    except ValueError:
        return None
    if user is None or (user.session_version or 0) != version:
        return None
    return user


@login_manager.request_loader
def load_user_from_request(request):
    """
    Load user from API token in the request.

    This enables token-based authentication for API access
    (e.g., from curl, n8n, Zapier, etc.).
    """
    from src.utils.token_auth import load_user_from_token
    return load_user_from_token()


@login_manager.unauthorized_handler
def handle_unauthorized():
    """API requests get a JSON 401; browser page loads keep the login redirect.

    Flask-Login's default is a 302 to /login for everything. Nearly every
    HTTP client follows redirects and treats the resulting 200 text/html
    login page as success, so integrations with a missing/invalid/expired
    token "pass" their connection checks and fail later with confusing
    JSON parse errors — or worse, report an upload as successful after the
    redirect silently dropped the multipart body (issue #333).

    A request is API-shaped when it targets an /api/ path or presented an
    API token in any of the forms token_auth accepts; a token client
    deserves a 401 whichever path it hits.
    """
    presented_token = bool(
        request.headers.get('Authorization', '').startswith('Bearer ')
        or request.headers.get('X-API-Token')
        or request.headers.get('API-Token')
        or request.args.get('token')
    )
    if request.path.startswith('/api/') or presented_token:
        response = jsonify(api_error('authentication_required'))
        response.status_code = 401
        response.headers['WWW-Authenticate'] = 'Bearer'
        return response

    # Browser page load: replicate Flask-Login's default behavior
    # (flash the login message, redirect to the login view with ?next=).
    from flask_login.utils import login_url as _login_url
    if login_manager.login_message:
        from src.utils.localization import translate
        flash(translate('server.flash.loginRequired'), category=login_manager.login_message_category)
    return redirect(_login_url(url_for(login_manager.login_view), request.url))


# --- Embedding and Chunking Utilities ---

from src.api.auth import auth_bp, init_auth_extensions
from src.api.tokens import tokens_bp, init_tokens_helpers
from src.api.shares import shares_bp, init_shares_helpers
from src.api.recordings import recordings_bp, init_recordings_helpers
from src.api.attachments import attachments_bp
from src.api.tags import tags_bp, init_tags_helpers
from src.api.folders import folders_bp, init_folders_helpers
from src.api.groups import groups_bp, init_groups_helpers
from src.api.admin import admin_bp, init_admin_helpers
from src.api.speakers import speakers_bp, init_speakers_helpers
from src.api.inquire import inquire_bp, init_inquire_helpers
from src.api.templates import templates_bp, init_templates_helpers
from src.api.naming_templates import naming_templates_bp
from src.api.export_templates import export_templates_bp
from src.api.initial_prompt_templates import initial_prompt_templates_bp
from src.api.events import events_bp, init_events_helpers
from src.api.system import system_bp, init_system_helpers
from src.api.push_notifications import push_bp
from src.api.notifications import notifications_bp
# Registers the session hook that raises a notice for every internal share
import src.services.notice_conditions  # noqa: F401,E402
from src.api.api_v1 import api_v1_bp, init_api_v1_helpers
from src.api.recording_sessions import recording_sessions_bp
from src.api.webhooks import webhooks_bp
from src.api.meeting_bots import meeting_bots_bp
from src.api.meeting_calendar import meeting_calendar_bp

# Database initialization (extracted to src/init_db.py)
from src.init_db import initialize_database
with app.app_context():
    from src.models.system import register_system_setting_cache_invalidation
    register_system_setting_cache_invalidation()
    initialize_database(app)
    # One-time migration of the legacy transcription-model settings into the
    # asr_config_json document. Best effort: a failure must not stop startup.
    try:
        from src.services import asr_config as _asr_config
        from src.services.transcription import get_registry as _get_registry
        # The migration reads the environment connector. An environment
        # without one is reported once, by initialize_config() below.
        with _get_registry().failures_reported_by_caller():
            _asr_config.ensure_migrated()
    except Exception as _asr_migration_error:  # noqa: BLE001
        app.logger.warning('ASR configuration migration failed: %s', _asr_migration_error)

# Application configuration (extracted to src/config/app_config.py)
from src.config.app_config import initialize_config
chunking_service, version = initialize_config(app)

# Initialize blueprint helpers (inject extensions and utility functions)
init_auth_extensions(bcrypt, csrf, limiter)
init_tokens_helpers(bcrypt, csrf, limiter)
init_shares_helpers(limiter)
init_recordings_helpers(get_user_recording_status=get_user_recording_status, set_user_recording_status=set_user_recording_status, enrich_recording_dict_with_user_status=enrich_recording_dict_with_user_status, bcrypt=bcrypt, csrf=csrf, limiter=limiter, chunking_service=chunking_service)
init_tags_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_folders_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_groups_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_admin_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_speakers_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_inquire_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_templates_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_events_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter)
init_system_helpers(bcrypt=bcrypt, csrf=csrf, limiter=limiter, chunking_service=chunking_service)
init_api_v1_helpers(get_user_recording_status=get_user_recording_status, set_user_recording_status=set_user_recording_status, enrich_recording_dict_with_user_status=enrich_recording_dict_with_user_status, bcrypt=bcrypt, csrf=csrf, limiter=limiter, chunking_service=chunking_service)

# Register blueprints
app.register_blueprint(auth_bp)
app.register_blueprint(tokens_bp)
app.register_blueprint(shares_bp)
app.register_blueprint(recordings_bp)
app.register_blueprint(attachments_bp)
app.register_blueprint(tags_bp)
app.register_blueprint(folders_bp)
app.register_blueprint(groups_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(speakers_bp)
app.register_blueprint(inquire_bp)
app.register_blueprint(templates_bp)
app.register_blueprint(naming_templates_bp)
app.register_blueprint(export_templates_bp)
app.register_blueprint(initial_prompt_templates_bp)
app.register_blueprint(events_bp)
app.register_blueprint(system_bp)
app.register_blueprint(push_bp)
app.register_blueprint(notifications_bp)
app.register_blueprint(api_v1_bp)
csrf.exempt(api_v1_bp)  # token clients only; browser sessions still need CSRF (#478)

# Recording sessions (#287 c/d): the streaming client POSTs binary chunk
# bodies via fetch with the session cookie. CSRF tokens are easy to attach
# from JS, so we keep the protection on by default — but each individual
# chunk request is a fetch call from our own SPA, which already carries
# the token, so no exemption is needed here.
app.register_blueprint(recording_sessions_bp)

# Webhooks (#275): under /api/v1, CSRF-exempt so API-token clients can
# manage their endpoints programmatically. SPA callers still attach the
# X-CSRFToken header for cookie-auth requests.
app.register_blueprint(webhooks_bp)
csrf.exempt(webhooks_bp)

# Meeting bots: the SPA routes keep CSRF. The provider's webhook carries no
# session and is checked by its signature instead, so only it is exempted.
app.register_blueprint(meeting_bots_bp)
from src.api.meeting_bots import meeting_bot_webhook as _meeting_bot_webhook_view
csrf.exempt(_meeting_bot_webhook_view)

# Meeting calendar: the SPA routes keep CSRF; the two GET routes of the
# Microsoft sign-in change no data but the pending sign-in of the session.
app.register_blueprint(meeting_calendar_bp)

# PWA Web Share Target (issue #285): the native share sheet cannot round-trip
# a CSRF token, so the share-target endpoint is exempted. Authentication still
# happens via the session cookie carried by the browser; @login_required
# bounces unauthenticated visitors to /login.
from src.api.recordings import share_target as _share_target_view
csrf.exempt(_share_target_view)

# File monitor and scheduler initialization functions below

# Startup functions (extracted to src/config/startup.py)
from src.config.startup import run_startup_tasks

# Run startup tasks
run_startup_tasks(app)

# Session idle timeout, and warnings about cookies and plain-http services.
from src.services import session_policy as _session_policy
_session_policy.init_app(app)
from src.config.outbound_warnings import log_plain_http_warnings as _log_plain_http_warnings
_log_plain_http_warnings(app)

# Temporary files left by an incognito request that did not end normally.
# In every process: only entries older than incognito_temp_max_age_hours are
# removed, so workers starting together and a request in flight are safe.
from src.services.incognito_temp import cleanup_stale as _cleanup_incognito_temp
with app.app_context():
    _cleanup_incognito_temp()

# --- Response compression ---------------------------------------------------
# Flask runs after_request callbacks in reverse registration order. This hook
# is registered before the four header hooks below (no-crawl, static release,
# query-token deprecation, security headers), so it runs after them and sees
# their headers. It is registered after js_bundle's immutable_bundle_headers
# (js_bundle.init_app above), so it runs before that hook: the Cache-Control
# of a hashed bundle file is set on the already compressed response, which is
# fine, since that hook only sets Cache-Control and this one only reads
# no-transform, which a view sets. RESPONSE_COMPRESSION=false: not registered.
from src.utils import response_compression as _response_compression
_response_compression.init_app(app)

# --- No-Crawl System: HTTP Headers ---
@app.after_request
def add_no_crawl_headers(response):
    """
    Add HTTP headers to discourage search engine crawling and indexing.
    This provides defense-in-depth alongside robots.txt and meta tags.
    """
    response.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive, nosnippet, noimageindex'
    return response


@app.after_request
def add_static_release_header(response):
    """Name the release of each static file (#712). The service worker
    answers a transient error for an unversioned module with its cached copy
    only when that copy carries the release of the worker and of the page,
    so a page never runs files of two releases."""
    if request.endpoint == 'static':
        response.headers['X-Speakr-Version'] = _app_version
    return response


@app.after_request
def add_query_token_deprecation_header(response):
    """Mark responses to requests that sent an API token as ?token= (#500)."""
    from src.utils.token_auth import query_token_used
    if query_token_used():
        response.headers['Deprecation'] = 'true'
    return response


@app.after_request
def add_security_headers(response):
    """Set baseline security headers so the app is safe even without a
    hardening reverse proxy. Uses setdefault so a proxy that already sets a
    header wins (no duplicates). See the SECURITY_HEADERS config block above.
    """
    if not SECURITY_HEADERS_ENABLED:
        return response
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    # Deny sensors the app never uses; allow mic + screen capture
    # (recording) unless browser recording is disabled, in which case the
    # microphone and screen capture are denied for this origin too.
    if _self.DISABLE_BROWSER_RECORDING:
        response.headers.setdefault(
            'Permissions-Policy',
            'geolocation=(), camera=(), microphone=(), display-capture=(), interest-cohort=()'
        )
    else:
        response.headers.setdefault(
            'Permissions-Policy',
            'geolocation=(), camera=(), microphone=(self), display-capture=(self), interest-cohort=()'
        )
    if CONTENT_SECURITY_POLICY:
        response.headers.setdefault('Content-Security-Policy', CONTENT_SECURITY_POLICY)
    # HSTS only over HTTPS (request.is_secure reflects X-Forwarded-Proto via ProxyFix).
    if HSTS_HEADER_VALUE and request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', HSTS_HEADER_VALUE)
    return response

# --- No-Crawl System: Serve robots.txt ---
@app.route('/robots.txt')
def robots_txt():
    """Serve robots.txt to instruct crawlers not to index the site."""
    return send_file(os.path.join(app.static_folder, 'robots.txt'), mimetype='text/plain')

# --- Third-party notices ------------------------------------------------------
@app.route('/third-party-notices')
@login_required
def third_party_notices():
    """The notices of the third-party components, as plain text.

    The file is THIRD-PARTY-NOTICES.md of the installed release (in an image,
    /app/THIRD-PARTY-NOTICES.md), so the list matches the components in use.
    The About tab of the account page links to it.
    """
    path = os.path.join(os.path.dirname(app.root_path), 'THIRD-PARTY-NOTICES.md')
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype='text/plain')


# --- Service worker -----------------------------------------------------------
@app.route('/sw.js')
def service_worker():
    """Serve static/sw.js from the root, so that its scope is the whole app.

    A worker's widest scope is the directory of its URL: served from
    /static/sw.js it controlled no page. No Service-Worker-Allowed header is
    needed for a file at the root. The browser's update check must see a new
    release at once, so the file is revalidated on every request.
    """
    response = send_file(os.path.join(app.static_folder, 'sw.js'), mimetype='text/javascript', max_age=0)
    response.headers['Cache-Control'] = 'no-cache'
    return response


def main(debug=False):
    """The development server, for python src/app.py (see the top of this file).

    Production runs gunicorn with src.app:app.
    """
    app.run(host='0.0.0.0', port=8899, debug=debug)
