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
from src.utils.localization import api_error
from src.utils.request_body import is_db_id, json_object_body

ALLOWED_NATIVE_REDIRECTS = frozenset({
    'io.github.murtazanasir.speakr:/oauth2redirect',
    'io.github.murtazanasir.speakr.debug:/oauth2redirect',
})

_PKCE_RE = re.compile(r'^[A-Za-z0-9_-]{43,128}$')


def is_native_server_sso_allowed():
    return os.environ.get('SSO_NATIVE_SERVER_FLOW', 'true').lower() != 'false'


def is_valid_native_redirect(uri):
    return isinstance(uri, str) and uri in ALLOWED_NATIVE_REDIRECTS


def is_valid_pkce_challenge(challenge):
    return isinstance(challenge, str) and bool(_PKCE_RE.match(challenge))


def _native_auth_dir():
    base = current_app.config.get('UPLOAD_FOLDER') or '/tmp'
    d = os.path.join(base, '_native_auth')
    os.makedirs(d, mode=0o700, exist_ok=True)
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
    if time.time() > float(data.get('expires_at', 0)):
        return None
    if not hmac.compare_digest(str(data.get('redirect_uri', '')), redirect_uri):
        return None
    computed = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    if not hmac.compare_digest(computed, str(data.get('code_challenge', ''))):
        return None
    return int(data['user_id'])


def _issue_native_token_response(user, token_name, method, expires_in_days=0):
    """Mint an API token for native login/SSO and return the canonical payload."""
    from src.api.tokens import issue_token
    resp, status = issue_token(user.id, token_name, expires_in_days, None)
    if status != 201:
        return resp, status
    payload = resp.get_json() or {}
    audit.record('auth.login.succeeded', actor_kind='api_token', actor_user_id=user.id,
                 details={'method': method})
    return jsonify({
        'token': payload.get('token'),
        'token_id': payload.get('id'),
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
            'security': [],
            'responses': {'201': {'description': 'Issued API token and user profile'}},
        },
    },
    '/auth/sso/exchange-code': {
        'post': {
            'tags': ['Tokens'],
            'summary': 'Exchange a single-use PKCE-bound native SSO code for an API token',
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
            'responses': {'200': {'description': 'Job removed or canceled'}},
        },
    },
    '/templates': {
        'get': {
            'tags': ['Settings'],
            'summary': 'List user templates by kind (summary/transcript, initial_prompt, export, naming)',
            'responses': {'200': {'description': 'Templates for the requested kind'}},
        },
    },
    '/speakers/merge': {
        'post': {
            'tags': ['Speakers'],
            'summary': 'Merge one speaker profile into another',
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
            'registration_enabled': os.environ.get('ALLOW_REGISTRATION', 'false').lower() == 'true',
        })

    @bp.route('/auth/sso/exchange-code', methods=['POST'])
    @public_route
    @rate_limit('10 per minute')
    def v1_native_sso_exchange_code():
        if not is_native_server_sso_allowed():
            return jsonify({'error': 'Native server SSO flow is disabled', 'code': 'sso_disabled'}), 403
        data, body_error = json_object_body()
        if body_error:
            return body_error
        token_name = (data.get('token_name') or 'Speakr Android').strip()[:100] or 'Speakr Android'
        user_id = consume_native_sso_code(data.get('code'), data.get('code_verifier'), data.get('redirect_uri'))
        if user_id is None:
            return jsonify({'error': 'Invalid or expired SSO code', 'code': 'invalid_sso_code'}), 401
        user = db.session.get(User, user_id)
        if not user:
            return jsonify({'error': 'User not found', 'code': 'invalid_sso_code'}), 401
        return _issue_native_token_response(user, token_name, method='sso')

    @bp.route('/auth/login', methods=['POST'])
    @public_route
    @rate_limit('10 per minute')
    def v1_native_password_login():
        from src.api.auth import authenticate_password_credentials
        data, body_error = json_object_body()
        if body_error:
            return body_error
        identifier = (data.get('username') or data.get('email') or '').strip()
        password = data.get('password') or ''
        token_name = (data.get('token_name') or 'Speakr Android').strip()[:100] or 'Speakr Android'
        expires_in_days = data.get('expires_in_days', 0)
        if not identifier or not isinstance(password, str) or not password:
            return jsonify({'error': 'Username and password are required', 'code': 'invalid_parameter'}), 400
        if not isinstance(expires_in_days, int) or isinstance(expires_in_days, bool) or expires_in_days < 0:
            return jsonify(api_error('invalid_expires_in_days')), 400

        user, refusal = authenticate_password_credentials(identifier, password, allow_username=True)
        if refusal == 'password_login_disabled':
            return jsonify({'error': 'Password sign-in is disabled; use Single Sign-On', 'code': 'password_login_disabled'}), 403
        if refusal == 'unverified_email':
            return jsonify({'error': 'Email verification required', 'code': 'email_not_verified'}), 403
        if refusal is not None:
            return jsonify({'error': 'Invalid credentials', 'code': 'invalid_credentials'}), 401
        return _issue_native_token_response(user, token_name, method='password', expires_in_days=expires_in_days)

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
    def v1_update_transcript(recording_id):
        from src.api.recordings import apply_transcription_update
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        data, body_error = json_object_body()
        if body_error:
            return body_error
        segments = data.get('segments')
        new_transcription = None
        if segments is not None:
            if not isinstance(segments, list):
                return jsonify({'error': 'segments must be a list', 'code': 'invalid_parameter'}), 400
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
            return jsonify({'error': 'transcription_translation must be a string', 'code': 'invalid_parameter'}), 400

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
    def v1_upload_attachment(recording_id):
        from src.api.attachments import upload_attachment
        return upload_attachment(recording_id)

    @bp.route('/recordings/<int:recording_id>/attachments/<attachment_id>/download', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_download_attachment(recording_id, attachment_id):
        from src.api.attachments import download_attachment
        return download_attachment(recording_id, attachment_id)

    @bp.route('/recordings/<int:recording_id>/attachments/<attachment_id>', methods=['DELETE'])
    @require_scope('delete')
    @login_required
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
        kind = (request.args.get('kind') or 'summary').strip().lower()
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
            return jsonify({'error': f'Unsupported template kind: {kind}', 'code': 'invalid_parameter'}), 400
        items = resp.get_json() if hasattr(resp, 'get_json') else []
        return jsonify({'kind': kind, 'templates': items if isinstance(items, list) else []})

    # ---- Speakers (delegated directly to src.api.speakers) -----------------

    @bp.route('/speakers/merge', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_merge_speakers():
        from src.api.speakers import merge_speakers
        return merge_speakers()

    @bp.route('/recordings/<int:recording_id>/speakers/suggestions', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_speaker_suggestions(recording_id):
        from src.api.speakers import get_speaker_suggestions
        return get_speaker_suggestions(recording_id)

    @bp.route('/speakers/<int:speaker_id>/clear-embeddings', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_clear_speaker_embeddings(speaker_id):
        from src.api.speakers import clear_speaker_embeddings
        return clear_speaker_embeddings(speaker_id)
