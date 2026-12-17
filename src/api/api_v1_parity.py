"""Mobile and full-parity REST API v1 routes.

Extends api_v1_bp with endpoints needed by native clients (Speakr Android)
so every core web feature works cleanly over Bearer API tokens with scopes:
  - Native auth discovery and password -> API token login
  - Waveform peaks as normalized JSON bars
  - Transcript segment updates and translation queueing
  - Attachments list, upload, download, delete
  - Internal sharing list, create, revoke
  - In-app notifications list and mark-read
  - User processing job queue list and retry
  - Prompt/transcript/export/naming templates discovery
  - Speaker merge
"""

import json
import os
import struct
from datetime import datetime, timedelta

from flask import current_app, jsonify, request
from flask_login import current_user, login_required

from src.database import db
from src.models import (
    InternalShare,
    ProcessingJob,
    Recording,
    RecordingAttachment,
    TranscriptTemplate,
    User,
)
from src.services import audit, notifications as notification_service, recording_access
from src.services.storage import get_storage_service
from src.utils import system_settings
from src.utils.localization import api_error, translate
from src.utils.request_body import is_db_id, is_int_list, json_object_body



import base64
import hashlib
import hmac
import re
import secrets
import time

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


def register_parity_routes(bp, require_scope, rate_limit, public_route):
    """Attach parity routes to api_v1_bp using its existing decorators."""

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
        from src.api.tokens import issue_token
        if not is_native_server_sso_allowed():
            return jsonify({'error': 'Native server SSO flow is disabled', 'code': 'sso_disabled'}), 403
        data, body_error = json_object_body()
        if body_error:
            return body_error
        code = data.get('code')
        code_verifier = data.get('code_verifier')
        redirect_uri = data.get('redirect_uri')
        token_name = (data.get('token_name') or 'Speakr Android').strip()[:100] or 'Speakr Android'
        user_id = consume_native_sso_code(code, code_verifier, redirect_uri)
        if user_id is None:
            return jsonify({'error': 'Invalid or expired SSO code', 'code': 'invalid_sso_code'}), 401
        user = db.session.get(User, user_id)
        if not user:
            return jsonify({'error': 'User not found', 'code': 'invalid_sso_code'}), 401
        resp, status = issue_token(user.id, token_name, 0, None)
        if status != 201:
            return resp, status
        payload = resp.get_json() or {}
        audit.record('auth.login.succeeded', actor_kind='api_token', actor_user_id=user.id,
                     details={'method': 'sso'})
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

    @bp.route('/auth/login', methods=['POST'])
    @public_route
    @rate_limit('10 per minute')
    def v1_native_password_login():
        from src.api.auth import (
            _audit_login_failed,
            _dummy_password_check,
            _password_result,
            is_email_verification_required,
        )
        from src.api.tokens import issue_token
        from src.auth.sso import get_sso_config, is_sso_enabled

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

        sso_enabled = is_sso_enabled()
        sso_cfg = get_sso_config() if sso_enabled else {}
        password_disabled = bool(sso_enabled and sso_cfg.get('disable_password_login', False))

        user = User.find_by_email(identifier)
        if user is None:
            user = User.query.filter(db.func.lower(User.username) == identifier.lower()).first()

        if user and user.password:
            accepted, refusal = _password_result(user, password)
        else:
            accepted = _dummy_password_check(password)
            refusal = 'no_local_password' if user else 'unknown_account'

        if password_disabled and not (accepted and user.is_admin):
            _audit_login_failed(user, 'password_login_disabled')
            return jsonify({'error': 'Password sign-in is disabled; use Single Sign-On', 'code': 'password_login_disabled'}), 403
        if not accepted:
            _audit_login_failed(user, refusal)
            return jsonify({'error': 'Invalid credentials', 'code': 'invalid_credentials'}), 401
        if is_email_verification_required() and not user.email_verified:
            _audit_login_failed(user, 'unverified_email')
            return jsonify({'error': 'Email verification required', 'code': 'email_not_verified'}), 403

        resp, status = issue_token(user.id, token_name, expires_in_days, None)
        if status != 201:
            return resp, status
        payload = resp.get_json() or {}
        audit.record('auth.login.succeeded', actor_kind='api_token', actor_user_id=user.id,
                     details={'method': 'password'})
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

    @bp.route('/recordings/<int:recording_id>/peaks', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_recording_peaks(recording_id):
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        recording, refused = recording_access.find(recording_id, current_user, recording_access.VIEW)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403
        if recording.audio_deleted_at or not recording.audio_path:
            return jsonify({'peaks': [], 'duration': recording.get_audio_duration()})
        from src.services.waveform_peaks import get_peaks
        bars = request.args.get('bars', default=64, type=int)
        bars = max(16, min(bars, 256))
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

    @bp.route('/recordings/<int:recording_id>/transcript', methods=['PUT'])
    @require_scope('write')
    @login_required
    def v1_update_transcript(recording_id):
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        recording, refused = recording_access.find(recording_id, current_user, recording_access.EDIT)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403
        from src.services.reprocessing import transcript_edit_error
        err = transcript_edit_error(recording)
        if err:
            return jsonify(api_error(err)), 400
        data, body_error = json_object_body()
        if body_error:
            return body_error
        segments = data.get('segments')
        plain = data.get('content')
        if segments is not None:
            if not isinstance(segments, list):
                return jsonify({'error': 'segments must be a list', 'code': 'invalid_parameter'}), 400
            normalized = []
            for seg in segments:
                if not isinstance(seg, dict):
                    continue
                normalized.append({
                    'speaker': seg.get('speaker') or '',
                    'text': seg.get('text') or '',
                    'start': seg.get('start', seg.get('start_time', 0.0)),
                    'end': seg.get('end', seg.get('end_time', 0.0)),
                })
            recording.transcription = json.dumps({'segments': normalized})
        elif isinstance(plain, str):
            recording.transcription = plain
        else:
            return jsonify(api_error('no_transcription_data')), 400
        audit.edited(recording, ['transcript'])
        db.session.commit()
        return jsonify({'status': 'updated', 'recording_id': recording.id})

    @bp.route('/recordings/<int:recording_id>/translate', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_translate_transcript(recording_id):
        from src.api.recordings import translate_transcription
        return translate_transcription(recording_id)

    @bp.route('/recordings/<int:recording_id>/attachments', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_attachments(recording_id):
        if not system_settings.get('enable_attachments') or not is_db_id(recording_id):
            return jsonify({'attachments': []})
        recording, refused = recording_access.find(recording_id, current_user, recording_access.VIEW)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403
        items = [
            {
                'id': a.id,
                'recording_id': a.recording_id,
                'filename': a.filename,
                'file_size': a.file_size,
                'created_at': a.created_at.isoformat() if a.created_at else None,
            }
            for a in recording.attachments
        ]
        return jsonify({'attachments': items})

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

    @bp.route('/recordings/<int:recording_id>/internal-shares', methods=['GET'])
    @require_scope('share')
    @login_required
    def v1_list_internal_shares(recording_id):
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403
        shares = InternalShare.query.filter_by(recording_id=recording.id).all()
        out = []
        for s in shares:
            target = db.session.get(User, s.shared_with_user_id)
            perm = 'reshare' if getattr(s, 'can_reshare', False) else ('edit' if getattr(s, 'can_edit', False) else 'view')
            out.append({
                'id': s.id,
                'recording_id': s.recording_id,
                'user_id': s.shared_with_user_id,
                'username': target.username if target else None,
                'name': target.name if target else None,
                'email': target.email if target else None,
                'permission': perm,
                'created_at': s.created_at.isoformat() if getattr(s, 'created_at', None) else None,
            })
        return jsonify({'shares': out})

    @bp.route('/recordings/<int:recording_id>/internal-shares', methods=['POST'])
    @require_scope('share')
    @login_required
    def v1_create_internal_share(recording_id):
        if not system_settings.get('enable_internal_sharing'):
            return jsonify(api_error('internal_sharing_disabled')), 403
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403
        data, body_error = json_object_body()
        if body_error:
            return body_error
        identifier = (data.get('user') or data.get('identifier') or '').strip()
        perm = (data.get('permission') or 'view').strip().lower()
        if not identifier:
            return jsonify({'error': 'user identifier is required', 'code': 'invalid_parameter'}), 400
        target = User.find_by_email(identifier) or User.query.filter(db.func.lower(User.username) == identifier.lower()).first()
        if not target or target.id == current_user.id:
            return jsonify({'error': 'User not found', 'code': 'user_not_found'}), 404
        can_edit = perm in ('edit', 'reshare')
        can_reshare = perm == 'reshare'
        existing = InternalShare.query.filter_by(recording_id=recording.id, shared_with_user_id=target.id).first()
        if existing:
            existing.can_edit = can_edit
            existing.can_reshare = can_reshare
            share = existing
        else:
            share = InternalShare(
                recording_id=recording.id,
                shared_by_user_id=current_user.id,
                shared_with_user_id=target.id,
                can_edit=can_edit,
                can_reshare=can_reshare,
            )
            db.session.add(share)
        db.session.commit()
        return jsonify({
            'share': {
                'id': share.id,
                'recording_id': share.recording_id,
                'user_id': target.id,
                'username': target.username,
                'name': target.name,
                'permission': perm,
            },
        }), 201

    @bp.route('/internal-shares/<int:share_id>', methods=['DELETE'])
    @require_scope('share')
    @login_required
    def v1_revoke_internal_share(share_id):
        if not is_db_id(share_id):
            return jsonify(api_error('not_found')), 404
        share = db.session.get(InternalShare, share_id)
        if not share:
            return jsonify(api_error('not_found')), 404
        recording, refused = recording_access.find(share.recording_id, current_user, recording_access.OWN)
        if refused and share.shared_with_user_id != current_user.id:
            return jsonify(api_error('permission_denied')), 403
        db.session.delete(share)
        db.session.commit()
        return jsonify({'deleted': True, 'id': share_id})

    @bp.route('/notifications', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_notifications():
        from src.services.notice_conditions import refresh_for
        refresh_for(current_user)
        notices = notification_service.active_for(current_user)
        return jsonify({
            'notifications': [n.to_dict() for n in notices],
            'unread_count': notification_service.unread_count(current_user),
        })

    @bp.route('/notifications/read', methods=['POST'])
    @require_scope('write')
    @login_required
    def v1_mark_notifications_read():
        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        ids = data.get('ids')
        if ids is not None and not is_int_list(ids):
            return jsonify(api_error('invalid_ids_list')), 400
        marked = notification_service.mark_read(current_user, ids)
        return jsonify({
            'marked': marked,
            'unread_count': notification_service.unread_count(current_user),
        })

    @bp.route('/jobs', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_jobs():
        cutoff = datetime.utcnow() - timedelta(hours=24)
        rows = (
            ProcessingJob.query
            .filter(ProcessingJob.user_id == current_user.id)
            .filter(db.or_(ProcessingJob.status.in_(['queued', 'processing', 'failed']), ProcessingJob.created_at >= cutoff))
            .order_by(ProcessingJob.id.desc())
            .limit(50)
            .all()
        )
        out = []
        for j in rows:
            rec = db.session.get(Recording, j.recording_id)
            out.append({
                'id': j.id,
                'recording_id': j.recording_id,
                'recording_title': rec.title if rec else None,
                'job_type': j.job_type,
                'status': j.status,
                'error_message': j.error_message,
                'created_at': j.created_at.isoformat() if getattr(j, 'created_at', None) else None,
                'started_at': j.started_at.isoformat() if getattr(j, 'started_at', None) else None,
                'completed_at': j.completed_at.isoformat() if getattr(j, 'completed_at', None) else None,
            })
        return jsonify({'jobs': out})

    @bp.route('/jobs/<int:job_id>/retry', methods=['POST'])
    @require_scope('process')
    @login_required
    def v1_retry_job(job_id):
        if not is_db_id(job_id):
            return jsonify(api_error('not_found')), 404
        job = db.session.get(ProcessingJob, job_id)
        if not job or job.user_id != current_user.id:
            return jsonify(api_error('not_found')), 404
        job.status = 'queued'
        job.error_message = None
        job.retry_after_at = None
        db.session.commit()
        return jsonify({'status': 'queued', 'id': job.id})

    @bp.route('/templates', methods=['GET'])
    @require_scope('read')
    @login_required
    def v1_list_templates():
        kind = (request.args.get('kind') or 'summary').strip().lower()
        rows = TranscriptTemplate.query.filter_by(user_id=current_user.id).order_by(TranscriptTemplate.name.asc()).all()
        return jsonify({
            'templates': [
                {
                    'id': t.id,
                    'name': t.name,
                    'description': getattr(t, 'description', None),
                    'content': getattr(t, 'template', '') or getattr(t, 'content', ''),
                    'kind': kind,
                    'is_default': bool(getattr(t, 'is_default', False)),
                }
                for t in rows
            ],
        })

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
