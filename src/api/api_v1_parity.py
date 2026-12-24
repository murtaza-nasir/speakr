"""Mobile and full-parity REST API v1 routes.

Extends ``api_v1_bp`` with thin, scope-checked routes that delegate directly to
Speakr's canonical web route handlers and services so there is one source of
truth for permissions, validation, cascade rules, auto-exports, and audit logs.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time

from flask import current_app, jsonify, request
from flask_login import current_user, login_required

from src.database import db
from src.models import User
from src.services import audit, recording_access
from src.services.storage import get_storage_service
from src.utils import system_settings
from src.utils.localization import api_error, translate
from src.utils.request_body import is_db_id, json_object_body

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


def _native_token_name(data):
    """The token name of a native login, or the 400 answer for a non-string one."""
    value = data.get('token_name')
    if value is None:
        return 'Speakr Android', None
    if not isinstance(value, str):
        return None, (jsonify(api_error('field_must_be_string', field='token_name')), 400)
    return value.strip()[:100] or 'Speakr Android', None


def _native_string_field_error(data, fields):
    """The 400 answer for the first of `fields` present as a non-string, non-null value."""
    for field in fields:
        if field in data and data[field] is not None and not isinstance(data[field], str):
            return jsonify(api_error('field_must_be_string', field=field)), 400
    return None


def _template_kind(allow_body=True):
    """(kind, None) for the template family of a request, or (None, 400 answer).

    The query string wins over the JSON body. A body that is present must be
    an object and its kind, if given, a string or null. A malformed body is
    left to the delegated route, which answers invalid_json.
    """
    body_kind = None
    if allow_body:
        payload = request.get_json(silent=True)
        if payload is not None:
            if not isinstance(payload, dict):
                return None, (jsonify(api_error('body_must_be_object')), 400)
            if 'kind' in payload:
                value = payload['kind']
                if value is not None and not isinstance(value, str):
                    return None, (jsonify(api_error('field_must_be_string', field='kind')), 400)
                body_kind = value
    kind = request.args.get('kind') or body_kind or 'summary'
    return kind.strip().lower(), None


def _native_token_request_params(data):
    """Validate the minting options of a native login.

    Returns (expires_in_days, scopes_value, error_response). The defaults are
    those of a token made in Account settings, and of every native client
    since v0.12.6: no expiry when expires_in_days is omitted or 0, and full
    access when scopes is omitted. A client that sends either one gets a
    token limited to it, through the same validation as a manually created
    token.
    """
    from src.api.tokens import is_valid_token_expires_in_days
    expires_in_days = data.get('expires_in_days', 0)
    if not is_valid_token_expires_in_days(expires_in_days):
        return None, None, (jsonify(api_error('invalid_expires_in_days')), 400)
    scopes_value = None
    if 'scopes' in data:
        from src.models.api_token import parse_scopes
        scopes_value, error = parse_scopes(data.get('scopes'))
        if error:
            return None, None, (jsonify({'error': error, 'code': 'invalid_parameter'}), 400)
        # The voice scope is given in Account settings only (#705).
        from src.services import voice_identify
        if scopes_value is not None and voice_identify.SCOPE in json.loads(scopes_value):
            return None, None, (jsonify(api_error('voice_scope_session_only')), 403)
    return expires_in_days, scopes_value, None


def _issue_native_token_response(user, token_name, method, expires_in_days, scopes_value):
    """Mint an API token for native login/SSO and return the canonical payload."""
    from src.api.tokens import issue_token
    resp, status = issue_token(user.id, token_name, expires_in_days, scopes_value)
    if status != 201:
        return resp, status
    payload = resp.get_json() or {}
    audit.record('auth.login.succeeded', actor_kind='api_token', actor_user_id=user.id,
                 details={'method': method})
    return jsonify({
        'token': payload.get('token'),
        'token_id': payload.get('id'),
        'expires_at': payload.get('expires_at'),
        'scopes': payload.get('scopes'),
        'user': {
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'name': user.name,
            'is_admin': bool(user.is_admin),
        },
    }), 201


def _downsample_spk1_peaks(path, target_bars=64):
    """Parse Speakr's SPK1 peaks file and downsample coarsest level to [0..1] floats."""
    with open(path, 'rb') as f:
        magic = f.read(4)
        if magic != b'SPK1':
            return None, None
        hdr_len = struct.unpack('<I', f.read(4))[0]
        header = json.loads(f.read(hdr_len).decode('utf-8'))
        levels = header.get('levels') or []
        if not levels:
            return [], header.get('duration')
        data_start = 8 + hdr_len
        level = levels[-1]
        length = int(level.get('length', 0))
        offset = int(level.get('offset', 0))
        if length <= 0:
            return [], header.get('duration')
        f.seek(data_start + offset)
        raw = f.read(length * 2)
    amps = []
    for i in range(0, len(raw) - 1, 2):
        lo, hi = struct.unpack_from('<bb', raw, i)
        amps.append(max(abs(lo), abs(hi)) / 127.0)
    if not amps:
        return [], header.get('duration')
    if len(amps) <= target_bars:
        return [round(v, 3) for v in amps], header.get('duration')
    step = len(amps) / float(target_bars)
    out = []
    for b in range(target_bars):
        start = int(b * step)
        end = max(start + 1, int((b + 1) * step))
        out.append(round(max(amps[start:end]), 3))
    return out, header.get('duration')


PARITY_OPENAPI_PATHS = {
    '/auth/native-config': {
        'get': {
            'tags': ['Tokens'],
            'summary': 'Discover native client authentication modes (password, server_pkce, direct_oidc)',
            'security': [],
            'responses': {'200': {'description': 'Authentication capabilities for native clients'}},
        },
    },
    '/auth/login': {
        'post': {
            'tags': ['Tokens'],
            'summary': 'Exchange local username/email and password for a personal API token',
            'description': 'Optional scopes limit the token (full access when omitted); optional expires_in_days sets its lifetime (0 or omitted: no expiry). The answer includes expires_at and scopes.',
            'security': [],
            'responses': {'201': {'description': 'Issued API token and user profile'}},
        },
    },
    '/auth/sso/exchange-code': {
        'post': {
            'tags': ['Tokens'],
            'summary': 'Exchange a single-use PKCE-bound native SSO code for an API token',
            'description': 'Optional scopes limit the token (full access when omitted); optional expires_in_days sets its lifetime (0 or omitted: no expiry). The answer includes expires_at and scopes. Invalid options are refused before the code is consumed.',
            'security': [],
            'responses': {'201': {'description': 'Issued API token and user profile'}},
        },
    },
    '/recordings/{recording_id}/peaks': {
        'get': {
            'tags': ['Audio'],
            'summary': 'Get downsampled normalized waveform peaks for a recording',
            'responses': {
                '200': {'description': 'Normalized [0..1] amplitude bars and duration'},
                '202': {'description': 'Peaks are being computed; retry after Retry-After seconds'},
            },
        },
    },
    '/recordings/{recording_id}/transcript': {
        'put': {
            'tags': ['Recordings'],
            'summary': 'Update recording transcript segments, plain transcript, or translation',
            'responses': {'200': {'description': 'Transcript updated'}},
        },
    },
    '/recordings/{recording_id}/translate': {
        'post': {
            'tags': ['Processing'],
            'summary': 'Queue transcript translation to a target language',
            'responses': {'200': {'description': 'Translation started or completed'}},
        },
    },
    '/recordings/{recording_id}/attachments': {
        'get': {
            'tags': ['Recordings'],
            'summary': 'List file attachments on a recording',
            'responses': {'200': {'description': 'List of attachments'}},
        },
        'post': {
            'tags': ['Recordings'],
            'summary': 'Upload a file attachment to a recording',
            'responses': {'201': {'description': 'Uploaded attachment metadata'}},
        },
    },
    '/recordings/{recording_id}/attachments/{attachment_id}/download': {
        'get': {
            'tags': ['Recordings'],
            'summary': 'Download a recording attachment',
            'responses': {'200': {'description': 'Binary attachment file'}},
        },
    },
    '/recordings/{recording_id}/attachments/{attachment_id}': {
        'delete': {
            'tags': ['Recordings'],
            'summary': 'Delete a recording attachment',
            'responses': {'204': {'description': 'Attachment deleted'}},
        },
    },
    '/recordings/{recording_id}/internal-shares': {
        'get': {
            'tags': ['Shares'],
            'summary': 'List internal shares for a recording',
            'responses': {'200': {'description': 'Internal share entries including owner'}},
        },
        'post': {
            'tags': ['Shares'],
            'summary': 'Share a recording internally with another Speakr user',
            'responses': {'201': {'description': 'Created internal share'}},
        },
    },
    '/internal-shares/{share_id}': {
        'patch': {
            'tags': ['Shares'],
            'summary': 'Update permissions on an internal share',
            'responses': {'200': {'description': 'Updated internal share'}},
        },
        'delete': {
            'tags': ['Shares'],
            'summary': 'Revoke an internal share (with cascade revocation)',
            'responses': {'200': {'description': 'Share revoked'}},
        },
    },
    '/notifications': {
        'get': {
            'tags': ['Settings'],
            'summary': 'List active in-app notifications and unread counts',
            'responses': {'200': {'description': 'Active notifications and counts'}},
        },
    },
    '/notifications/read': {
        'post': {
            'tags': ['Settings'],
            'summary': 'Mark specific or all notifications as read',
            'responses': {'200': {'description': 'Marked count and updated badge counts'}},
        },
    },
    '/notifications/{notification_id}': {
        'delete': {
            'tags': ['Settings'],
            'summary': 'Dismiss a single notification',
            'responses': {'200': {'description': 'Notification dismissed'}},
        },
    },
    '/jobs': {
        'get': {
            'tags': ['Processing'],
            'summary': 'List active and recent processing jobs with live progress and queue positions',
            'responses': {'200': {'description': 'Job queue status'}},
        },
    },
    '/jobs/{job_id}/retry': {
        'post': {
            'tags': ['Processing'],
            'summary': 'Retry a failed processing job',
            'responses': {'200': {'description': 'Job re-queued'}},
        },
    },
    '/jobs/{job_id}': {
        'delete': {
            'tags': ['Processing'],
            'summary': 'Cancel an active job or remove a finished job',
            'description': 'Removing the failed job of a new upload also deletes its recording and audio. A '
                           'scoped token needs the delete scope for that.',
            'responses': {'200': {'description': 'Job removed or canceled'}},
        },
    },
    '/templates': {
        'get': {
            'tags': ['Settings'],
            'summary': 'List user templates by kind (summary/transcript, initial_prompt, export, naming)',
            'responses': {'200': {'description': 'Templates for the requested kind'}},
        },
        'post': {
            'tags': ['Settings'],
            'summary': 'Create a user template by kind',
            'responses': {'201': {'description': 'Created template'}},
        },
    },
    '/speakers/merge': {
        'post': {
            'tags': ['Speakers'],
            'summary': 'Merge speaker profiles into one',
            'description': 'The voice samples and quotes of the source speakers are added to the target speaker, their name is replaced in the recordings, and the source speakers are deleted. With preview set to true, the result is described and nothing is changed.',
            'requestBody': {
                'required': True,
                'content': {'application/json': {'schema': {
                    'type': 'object',
                    'required': ['target_id', 'source_ids'],
                    'properties': {
                        'target_id': {'type': 'integer', 'description': 'The speaker to keep'},
                        'source_ids': {'type': 'array', 'items': {'type': 'integer'}, 'description': 'The speakers to merge into it'},
                        'preview': {'type': 'boolean', 'default': False},
                    },
                }}},
            },
            'responses': {'200': {'description': 'Speakers merged'}},
        },
    },
    '/recordings/{recording_id}/speakers/suggestions': {
        'get': {
            'tags': ['Speakers'],
            'summary': 'Get voice-matching speaker suggestions for a recording',
            'responses': {'200': {'description': 'Ranked speaker suggestions per label'}},
        },
    },
    '/speakers/{speaker_id}/clear-embeddings': {
        'post': {
            'tags': ['Speakers'],
            'summary': 'Clear saved voice embeddings for a speaker',
            'responses': {'200': {'description': 'Voice embeddings cleared'}},
        },
    },
    '/users/search': {
        'get': {
            'tags': ['Shares'],
            'summary': 'Search Speakr users eligible for internal sharing',
            'responses': {'200': {'description': 'Matching user candidates'}},
        },
    },
    '/shares/overview': {
        'get': {
            'tags': ['Shares'],
            'summary': 'Overview of all public links and internal shares owned or received',
            'responses': {'200': {'description': 'Shares overview payload'}},
        },
    },
    '/recordings/merge': {
        'post': {
            'tags': ['Recordings'],
            'summary': 'Merge multiple recordings into one recording',
            'description': 'Requires the write scope; setting delete_originals or '
                           'remove_original_audio also requires the delete scope for scoped tokens, and '
                           'the share scope is required when a tag or the folder of the sources shares '
                           'the merged recording with a group.',
            'responses': {'200': {'description': 'Merge job queued or completed'}},
        },
    },
    '/recordings/{recording_id}/reset-status': {
        'post': {
            'tags': ['Processing'],
            'summary': 'Reset a stuck processing recording status',
            'responses': {'200': {'description': 'Recording status reset'}},
        },
    },
    '/events/{event_id}': {
        'delete': {
            'tags': ['Events'],
            'summary': 'Delete an extracted calendar event',
            'responses': {'200': {'description': 'Event deleted'}},
        },
    },
    '/jobs/clear-completed': {
        'post': {
            'tags': ['Processing'],
            'summary': 'Clear completed jobs from the processing queue',
            'responses': {'200': {'description': 'Completed jobs cleared'}},
        },
    },
    '/jobs/clear-failed': {
        'post': {
            'tags': ['Processing'],
            'summary': 'Clear failed jobs from the processing queue',
            'responses': {'200': {'description': 'Failed jobs cleared'}},
        },
    },
    '/templates/{template_id}': {
        'put': {
            'tags': ['Settings'],
            'summary': 'Update a user template by kind',
            'responses': {'200': {'description': 'Template updated'}},
        },
        'delete': {
            'tags': ['Settings'],
            'summary': 'Delete a user template by kind',
            'responses': {'200': {'description': 'Template deleted'}},
        },
    },
    '/tokens': {
        'get': {
            'tags': ['Tokens'],
            'summary': 'List personal API tokens for the current user',
            'responses': {'200': {'description': 'Active API tokens'}},
        },
        'post': {
            'tags': ['Tokens'],
            'summary': 'Create a new personal API token',
            'responses': {'201': {'description': 'Created API token'}},
        },
    },
    '/tokens/{token_id}': {
        'delete': {
            'tags': ['Tokens'],
            'summary': 'Revoke a personal API token',
            'responses': {'200': {'description': 'API token revoked'}},
        },
    },
    '/account/usage': {
        'get': {
            'tags': ['Settings'],
            'summary': 'Get current user token budget and storage quota usage',
            'responses': {'200': {'description': 'Usage and storage meters'}},
        },
    },
    '/settings/preferences': {
        'post': {
            'tags': ['Settings'],
            'summary': 'Update user interface and recording preferences',
            'responses': {'200': {'description': 'Preferences saved'}},
        },
    },
    '/users/me': {
        'patch': {
            'tags': ['Settings'],
            'summary': 'Update current user profile and default AI prompt preferences',
            'responses': {'200': {'description': 'Updated user profile'}},
        },
    },
    '/inquire/sessions': {
        'get': {
            'tags': ['Inquire'],
            'summary': 'List saved Ambrose Inquire sessions',
            'responses': {'200': {'description': 'Inquire sessions list'}},
        },
        'post': {
            'tags': ['Inquire'],
            'summary': 'Create a saved Ambrose Inquire session',
            'responses': {'201': {'description': 'Created Inquire session'}},
        },
    },
}


def register_parity_routes(bp, require_scope, rate_limit, public_route, openapi_spec=None):
    """Attach parity routes to api_v1_bp and merge their OpenAPI paths."""
    if isinstance(openapi_spec, dict):
        paths = openapi_spec.setdefault('paths', {})
        for path, ops in PARITY_OPENAPI_PATHS.items():
            if path in paths:
                for method, op in ops.items():
                    paths[path].setdefault(method, op)
            else:
                paths[path] = dict(ops)

    # ---- Auth & Discovery --------------------------------------------------

    @bp.route('/auth/native-config', methods=['GET'])
    @public_route
    @rate_limit('30 per minute')
    def v1_native_auth_config():
        from src.auth.sso import get_sso_config, is_sso_enabled
        from src.auth.sso_access_tokens import exchange_available
        sso_enabled = is_sso_enabled()
        sso_cfg = get_sso_config() if sso_enabled else {}
        password_disabled = bool(sso_enabled and sso_cfg.get('disable_password_login', False))
        try:
            exchange = bool(exchange_available())
        except Exception:
            exchange = False
        native_client_id = (os.environ.get('SSO_NATIVE_CLIENT_ID') or '').strip() or None
        discovery_url = sso_cfg.get('discovery_url') if sso_enabled else None
        if sso_enabled and native_client_id and exchange and discovery_url:
            sso_mode = 'direct_oidc'
        elif sso_enabled and is_native_server_sso_allowed():
            sso_mode = 'server_pkce'
        else:
            sso_mode = 'none'
        return jsonify({
            'password_login': not password_disabled,
            'sso_enabled': sso_enabled and sso_mode != 'none',
            'sso_mode': sso_mode,
            'sso_provider_name': sso_cfg.get('provider_name') if sso_enabled else None,
            'oidc_client_id': native_client_id if sso_mode == 'direct_oidc' else None,
            'oidc_discovery_url': discovery_url if sso_mode == 'direct_oidc' else None,
            'sso_token_exchange': exchange,
            'registration_enabled': bool(system_settings.get('allow_registration')),
        })

    @bp.route('/auth/sso/exchange-code', methods=['POST'])
    @public_route
    @rate_limit('10 per minute')
    def v1_native_sso_exchange_code():
        if not is_native_server_sso_allowed():
            return jsonify({'error': translate('server.flash.ssoNotConfigured'), 'code': 'sso_disabled'}), 403
        data, body_error = json_object_body()
        if body_error:
            return body_error
        token_name, token_name_error = _native_token_name(data)
        if token_name_error:
            return token_name_error
        expires_in_days, scopes_value, params_error = _native_token_request_params(data)
        if params_error:
            return params_error
        user_id = consume_native_sso_code(data.get('code'), data.get('code_verifier'), data.get('redirect_uri'))
        if user_id is None:
            return jsonify({'error': translate('server.flash.ssoLoginFailed'), 'code': 'invalid_sso_code'}), 401
        user = db.session.get(User, user_id)
        if not user:
            return jsonify({'error': translate('server.flash.userNotFound'), 'code': 'invalid_sso_code'}), 401
        from src.utils import system_settings
        if system_settings.get('registration_requires_approval') and not user.approved:
            return jsonify({'error': translate('server.flash.loginPendingApproval'), 'code': 'pending_approval'}), 403
        return _issue_native_token_response(user, token_name, method='sso',
                                            expires_in_days=expires_in_days, scopes_value=scopes_value)

    @bp.route('/auth/login', methods=['POST'])
    @public_route
    @rate_limit('10 per minute')
    def v1_native_password_login():
        from src.api.auth import (authenticate_password_credentials, ldap_refusal_message,
                                  password_sign_in_method)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        token_name, token_name_error = _native_token_name(data)
        if token_name_error:
            return token_name_error
        field_error = _native_string_field_error(data, ('username', 'email'))
        if field_error:
            return field_error
        identifier = (data.get('username') or data.get('email') or '').strip()
        password = data.get('password') or ''
        if not identifier or not isinstance(password, str) or not password:
            return jsonify(api_error('missing_required_field', field='username')), 400
        expires_in_days, scopes_value, params_error = _native_token_request_params(data)
        if params_error:
            return params_error

        user, refusal = authenticate_password_credentials(identifier, password, allow_username=True)
        if refusal == 'password_login_disabled':
            return jsonify({'error': translate('server.flash.passwordLoginDisabled'), 'code': 'password_login_disabled'}), 403
        if refusal == 'unverified_email':
            return jsonify({'error': translate('server.flash.verificationLinkInvalid'), 'code': 'email_not_verified'}), 403
        if refusal == 'pending_approval':
            return jsonify({'error': translate('server.flash.loginPendingApproval'), 'code': 'pending_approval'}), 403
        if ldap_refusal_message(refusal):
            return jsonify({'error': ldap_refusal_message(refusal), 'code': refusal}), 403
        if refusal is not None:
            return jsonify({'error': translate('server.flash.loginFailed'), 'code': 'invalid_credentials'}), 401
        return _issue_native_token_response(user, token_name, method=password_sign_in_method(),
                                            expires_in_days=expires_in_days, scopes_value=scopes_value)

    # ---- Waveform Peaks ----------------------------------------------------

    @bp.route('/recordings/<int:recording_id>/peaks', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_recording_peaks(recording_id):
        from src.api.recordings import _playable_recording
        from src.services.waveform_peaks import get_peaks
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        recording = _playable_recording(recording_id)
        if recording is None:
            return jsonify(api_error('recording_not_found')), 404
        if recording.audio_deleted_at or not recording.audio_path:
            return jsonify({'peaks': [], 'duration': recording.get_audio_duration()})
        bars = max(16, min(request.args.get('bars', default=64, type=int), 256))
        result = get_peaks(
            get_storage_service(),
            current_app.config['UPLOAD_FOLDER'],
            recording.id,
            recording.audio_path,
            log=current_app.logger,
        )
        if result.status == 'pending':
            resp = jsonify({'status': 'pending', 'peaks': [], 'retry_after': 2})
            resp.headers['Retry-After'] = '2'
            return resp, 202
        if result.status != 'ready' or not result.path or not os.path.exists(result.path):
            return jsonify({'peaks': [], 'duration': recording.get_audio_duration()})
        peaks, duration = _downsample_spk1_peaks(result.path, target_bars=bars)
        return jsonify({'peaks': peaks or [], 'duration': duration or recording.get_audio_duration()})

    # ---- Transcript Edit & Translate (canonical helpers/routes) ------------

    @bp.route('/recordings/<int:recording_id>/transcript', methods=['PUT'])
    @require_scope('write')
    @login_required
    @audit.emits('recording.edited')
    def v1_update_transcript(recording_id):
        from src.api.recordings import apply_transcription_update
        from src.services.reprocessing import transcript_edit_error
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        rec, error = recording_access.authorized(recording_id, current_user, recording_access.EDIT)
        if error:
            return error
        if (edit_err := transcript_edit_error(rec)):
            return jsonify(api_error(edit_err)), 400
        data, body_error = json_object_body()
        if body_error:
            return body_error
        segments = data.get('segments')
        new_transcription = None
        if segments is not None:
            if not isinstance(segments, list):
                return jsonify(api_error('no_transcription_data')), 400
            normalized = [
                {
                    'speaker': seg.get('speaker') or '',
                    'text': seg.get('text') or '',
                    'start': seg.get('start', seg.get('start_time', 0.0)),
                    'end': seg.get('end', seg.get('end_time', 0.0)),
                }
                for seg in segments
                if isinstance(seg, dict)
            ]
            new_transcription = json.dumps({'segments': normalized})
        elif isinstance(data.get('transcription'), str):
            new_transcription = data['transcription']
        elif isinstance(data.get('content'), str):
            new_transcription = data['content']

        new_translation = data.get('transcription_translation')
        if new_translation is not None and not isinstance(new_translation, str):
            return jsonify(api_error('field_must_be_string', field='transcription_translation')), 400

        recording, error = apply_transcription_update(
            recording_id,
            new_transcription=new_transcription,
            new_translation=new_translation,
        )
        if error:
            return error
        return jsonify({'status': 'updated', 'recording_id': recording.id})

    @bp.route('/recordings/<int:recording_id>/translate', methods=['POST'])
    @require_scope('process')
    @login_required
    @audit.emits('recording.reprocessed')
    def v1_translate_transcript(recording_id):
        from src.api.recordings import translate_transcription
        return translate_transcription(recording_id)

    # ---- Attachments (delegated directly to src.api.attachments) -----------

    @bp.route('/recordings/<int:recording_id>/attachments', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_attachments(recording_id):
        from src.api.attachments import _authorized
        recording, error = _authorized(recording_id, recording_access.VIEW)
        if error:
            return error
        return jsonify({'attachments': [a.to_dict() for a in recording.attachments]})

    @bp.route('/recordings/<int:recording_id>/attachments', methods=['POST'])
    @require_scope('write')
    @login_required
    @audit.emits('recording.edited')
    def v1_upload_attachment(recording_id):
        from src.api.attachments import upload_attachment
        return upload_attachment(recording_id)

    @bp.route('/recordings/<int:recording_id>/attachments/<attachment_id>/download', methods=['GET'])
    @require_scope('read')
    @login_required
    @audit.emits('recording.downloaded')
    def v1_download_attachment(recording_id, attachment_id):
        from src.api.attachments import download_attachment
        return download_attachment(recording_id, attachment_id)

    @bp.route('/recordings/<int:recording_id>/attachments/<attachment_id>', methods=['DELETE'])
    @require_scope('delete')
    @login_required
    @audit.emits('recording.edited')
    def v1_delete_attachment(recording_id, attachment_id):
        from src.api.attachments import delete_attachment
        return delete_attachment(recording_id, attachment_id)

    # ---- Internal Shares (delegated directly to src.api.shares) ------------

    @bp.route('/recordings/<int:recording_id>/internal-shares', methods=['GET'])
    @require_scope('share')
    @login_required
    def v1_list_internal_shares(recording_id):
        from src.api.shares import get_internal_shares
        return get_internal_shares(recording_id)

    @bp.route('/recordings/<int:recording_id>/internal-shares', methods=['POST'])
    @require_scope('share')
    @login_required
    @audit.emits('share.internal.created')
    def v1_create_internal_share(recording_id):
        from src.api.shares import share_recording_internal
        return share_recording_internal(recording_id)

    @bp.route('/internal-shares/<int:share_id>', methods=['PATCH'])
    @require_scope('share')
    @login_required
    def v1_update_internal_share(share_id):
        from src.api.shares import update_internal_share
        return update_internal_share(share_id)

    @bp.route('/internal-shares/<int:share_id>', methods=['DELETE'])
    @require_scope('share')
    @login_required
    def v1_revoke_internal_share(share_id):
        from src.api.shares import revoke_internal_share
        return revoke_internal_share(share_id)

    # ---- Notifications (delegated directly to src.api.notifications) -------

    @bp.route('/notifications', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_notifications():
        from src.api.notifications import list_notifications
        return list_notifications()

    @bp.route('/notifications/read', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_mark_notifications_read():
        from src.api.notifications import mark_notifications_read
        return mark_notifications_read()

    @bp.route('/notifications/<int:notification_id>', methods=['DELETE'])
    @require_scope('write')
    @login_required
    def v1_dismiss_notification(notification_id):
        from src.api.notifications import dismiss_notification
        return dismiss_notification(notification_id)

    # ---- Processing Job Queue (delegated directly to src.api.recordings) ---

    @bp.route('/jobs', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_jobs():
        from src.api.recordings import get_job_queue_status
        return get_job_queue_status()

    @bp.route('/jobs/<int:job_id>/retry', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_retry_job(job_id):
        from src.api.recordings import retry_failed_job
        return retry_failed_job(job_id)

    @bp.route('/jobs/<int:job_id>', methods=['DELETE'])
    @require_scope('process')
    @login_required
    def v1_delete_job(job_id):
        from src.api.recordings import delete_job
        return delete_job(job_id)

    # ---- Templates (delegated directly to canonical template routes) -------

    @bp.route('/templates', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_templates():
        kind, kind_error = _template_kind(allow_body=False)
        if kind_error:
            return kind_error
        if kind in ('summary', 'transcript'):
            from src.api.templates import get_transcript_templates
            resp = get_transcript_templates()
        elif kind in ('initial_prompt', 'transcription'):
            from src.api.initial_prompt_templates import get_initial_prompt_templates
            resp = get_initial_prompt_templates()
        elif kind == 'export':
            from src.api.export_templates import get_export_templates
            resp = get_export_templates()
        elif kind == 'naming':
            from src.api.naming_templates import get_naming_templates
            resp = get_naming_templates()
        else:
            return jsonify(api_error('invalid_setting_type', types='summary, initial_prompt, export, naming')), 400
        items = resp.get_json() if hasattr(resp, 'get_json') else []
        return jsonify({'kind': kind, 'templates': items if isinstance(items, list) else []})

    # ---- Speakers (delegated directly to src.api.speakers) -----------------

    @bp.route('/speakers/merge', methods=['POST'])
    @require_scope('write', 'delete')
    @login_required
    def v1_merge_speakers():
        from src.api.speakers import merge_speaker_profiles
        return merge_speaker_profiles()

    @bp.route('/recordings/<int:recording_id>/speakers/suggestions', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_speaker_suggestions(recording_id):
        from src.api.speakers import get_speaker_suggestions
        return get_speaker_suggestions(recording_id)

    @bp.route('/speakers/<int:speaker_id>/clear-embeddings', methods=['POST'])
    @require_scope('delete')
    @login_required
    def v1_clear_speaker_embeddings(speaker_id):
        from src.api.speakers import clear_speaker_embeddings
        return clear_speaker_embeddings(speaker_id)

    @bp.route('/templates', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_create_template():
        kind, kind_error = _template_kind()
        if kind_error:
            return kind_error
        if kind in ('summary', 'transcript'):
            from src.api.templates import create_transcript_template
            return create_transcript_template()
        if kind in ('initial_prompt', 'transcription'):
            from src.api.initial_prompt_templates import create_initial_prompt_template
            return create_initial_prompt_template()
        if kind == 'export':
            from src.api.export_templates import create_export_template
            return create_export_template()
        if kind == 'naming':
            from src.api.naming_templates import create_naming_template
            return create_naming_template()
        return jsonify(api_error('invalid_setting_type', types='summary, initial_prompt, export, naming')), 400

    @bp.route('/templates/<int:template_id>', methods=['PUT'])
    @require_scope('write')
    @login_required
    def v1_update_template(template_id):
        kind, kind_error = _template_kind()
        if kind_error:
            return kind_error
        if kind in ('summary', 'transcript'):
            from src.api.templates import update_transcript_template
            return update_transcript_template(template_id)
        if kind in ('initial_prompt', 'transcription'):
            from src.api.initial_prompt_templates import update_initial_prompt_template
            return update_initial_prompt_template(template_id)
        if kind == 'export':
            from src.api.export_templates import update_export_template
            return update_export_template(template_id)
        if kind == 'naming':
            from src.api.naming_templates import update_naming_template
            return update_naming_template(template_id)
        return jsonify(api_error('invalid_setting_type', types='summary, initial_prompt, export, naming')), 400

    @bp.route('/templates/<int:template_id>', methods=['DELETE'])
    @require_scope('delete')
    @login_required
    def v1_delete_template(template_id):
        kind, kind_error = _template_kind(allow_body=False)
        if kind_error:
            return kind_error
        if kind in ('summary', 'transcript'):
            from src.api.templates import delete_transcript_template
            return delete_transcript_template(template_id)
        if kind in ('initial_prompt', 'transcription'):
            from src.api.initial_prompt_templates import delete_initial_prompt_template
            return delete_initial_prompt_template(template_id)
        if kind == 'export':
            from src.api.export_templates import delete_export_template
            return delete_export_template(template_id)
        if kind == 'naming':
            from src.api.naming_templates import delete_naming_template
            return delete_naming_template(template_id)
        return jsonify(api_error('invalid_setting_type', types='summary, initial_prompt, export, naming')), 400

    # ---- Shares overview & user search (canonical src.api.shares) ----------

    @bp.route('/users/search', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_search_users():
        from src.api.shares import search_users
        return search_users()

    @bp.route('/shares/overview', methods=['GET'])
    @require_scope('share')
    @login_required
    def v1_shares_overview():
        from src.api.shares import get_shares_overview
        return get_shares_overview()

    # ---- Recording merge, reset-status, event delete, job clearing ---------

    @bp.route('/recordings/merge', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_merge_recordings():
        from src.api.recordings import merge_recordings_endpoint
        return merge_recordings_endpoint()

    @bp.route('/recordings/<int:recording_id>/reset-status', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_reset_recording_status(recording_id):
        from src.api.recordings import reset_status
        return reset_status(recording_id)

    @bp.route('/events/<int:event_id>', methods=['DELETE'])
    @require_scope('delete')
    @login_required
    def v1_delete_event(event_id):
        from src.api.events import delete_event
        return delete_event(event_id)

    @bp.route('/jobs/clear-completed', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_clear_completed_jobs():
        from src.api.recordings import clear_completed_jobs
        return clear_completed_jobs()

    @bp.route('/jobs/clear-failed', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_clear_failed_jobs():
        from src.api.recordings import clear_failed_jobs
        return clear_failed_jobs()

    # ---- Account, Preferences, Usage & API Tokens --------------------------

    @bp.route('/tokens', methods=['GET'])
    @require_scope('account')
    @login_required
    def v1_list_tokens():
        from src.api.tokens import list_tokens
        return list_tokens()

    @bp.route('/tokens', methods=['POST'])
    @require_scope('account')
    @login_required
    def v1_create_token():
        from src.api.tokens import create_token
        return create_token()

    @bp.route('/tokens/<int:token_id>', methods=['DELETE'])
    @require_scope('account')
    @login_required
    def v1_revoke_token(token_id):
        from src.api.tokens import revoke_token
        return revoke_token(token_id)

    @bp.route('/account/usage', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_account_usage():
        from src.api.system import get_user_token_budget
        return get_user_token_budget()

    @bp.route('/settings/preferences', methods=['POST'])
    @require_scope('account')
    @login_required
    def v1_save_preferences():
        from src.api.system import save_user_preferences
        return save_user_preferences()

    @bp.route('/users/me', methods=['PATCH'])
    @require_scope('account')
    @login_required
    def v1_update_current_user():
        from src.api.api_v1 import get_current_user
        data, body_error = json_object_body()
        if body_error:
            return body_error
        str_fields = {
            'name': 100,
            'job_title': 100,
            'company': 100,
            'summary_prompt': 20000,
            'title_prompt': 10000,
            'transcription_language': 10,
            'output_language': 50,
            'transcription_hotwords': 4000,
            'transcription_initial_prompt': 4000,
        }
        bool_fields = (
            'auto_summarization',
            'auto_speaker_labelling',
            'extract_events',
            'diarize',
            'summary_include_notes',
            'summary_include_timestamps',
        )
        for field, max_len in str_fields.items():
            if field in data:
                val = data[field]
                if val is None or (isinstance(val, str) and not val.strip()):
                    setattr(current_user, field, None)
                elif isinstance(val, str):
                    setattr(current_user, field, val.strip()[:max_len])
                else:
                    return jsonify(api_error('field_must_be_string', field=field)), 400
        for field in bool_fields:
            if field in data:
                val = data[field]
                if not isinstance(val, bool):
                    return jsonify(api_error('invalid_boolean_flag', key=field)), 400
                setattr(current_user, field, val)
        db.session.commit()
        return get_current_user()

    # ---- Inquire Sessions (canonical src.api.inquire) ----------------------

    @bp.route('/inquire/sessions', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_inquire_sessions():
        from src.api.inquire import get_inquire_sessions
        return get_inquire_sessions()

    @bp.route('/inquire/sessions', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_create_inquire_session():
        from src.api.inquire import create_inquire_session
        return create_inquire_session()
