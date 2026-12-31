"""
System info and configuration.

This blueprint was auto-generated from app.py route extraction.
"""

import os
from flask import Blueprint, jsonify, current_app
from flask_login import login_required, current_user

from src.services.recording_deletion import users_can_delete
from src.services.folder_assign import folders_enabled as _folders_enabled
from src.database import db
from src.models import SystemSetting
from src.utils.route_errors import internal_error
from src.config.version import get_version
from src.utils.localization import format_file_size, api_error, translate
from src.services import llm_config
from src.config import settings_spec
from src.config.app_config import ASR_BASE_URL, USE_NEW_TRANSCRIPTION_ARCHITECTURE, legacy_asr_endpoint
from src.services.budget import usage_summary
from src.services.transcription import TranscriptionCapability
from src.utils.request_body import json_object_body

# Create blueprint
system_bp = Blueprint('system', __name__)

# Configuration from environment
USE_ASR_ENDPOINT = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'
ENABLE_CHUNKING = settings_spec.ENABLE_CHUNKING.read()
ENABLE_AUTO_EXPORT = os.environ.get('ENABLE_AUTO_EXPORT', 'false').lower() == 'true'

# Import chunking service (will be set from app)
chunking_service = None

# Global helpers (will be injected from app)
bcrypt = None
csrf = None
limiter = None

def init_system_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global bcrypt, csrf, limiter, chunking_service
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')
    chunking_service = kwargs.get('chunking_service')



# Color scheme ids, as in colorSchemes in static/js/app.modular.js.
from src.config.ui_themes import COLOR_SCHEMES as THEME_COLOR_SCHEMES


def _user_search_scope():
    """The user_search_scope level in force, for the share window."""
    from src.services import user_lookup
    return user_lookup.search_scope()


# --- Routes ---

@system_bp.route('/api/user/preferences', methods=['POST'])
@login_required
def save_user_preferences():
    """Save user preferences including UI language"""
    data, body_error = json_object_body()
    if body_error:
        return body_error

    # A shipped interface locale, stored as its canonical code ('de-AT' is
    # 'de'), or null for none (#659)
    if 'language' in data:
        from src.utils.localization import match_language
        value = data['language']
        if value is not None:
            value = match_language(value)
            if not value:
                return jsonify(api_error('invalid_ui_language')), 400
        current_user.ui_language = value

    # Speaker-count entry mode for the transcription UIs (#362):
    # 'range' (min/max fields) or 'single' (one count stored as min == max).
    if 'speaker_count_mode' in data:
        mode = data['speaker_count_mode']
        if mode not in ('range', 'single'):
            return jsonify(api_error('invalid_speaker_count_mode')), 400
        current_user.speaker_count_mode = mode

    # Theme, saved when the user changes it so other devices follow (D#419).
    if 'dark_mode' in data:
        if not isinstance(data['dark_mode'], bool):
            return jsonify(api_error('invalid_dark_mode')), 400
        current_user.theme_dark_mode = data['dark_mode']
    if 'color_scheme' in data:
        if data['color_scheme'] not in THEME_COLOR_SCHEMES:
            return jsonify(api_error('invalid_color_scheme')), 400
        current_user.theme_color_scheme = data['color_scheme']
    # UI theme (src/config/ui_themes.py): an available theme id, or null to
    # go back to the default. Ids that are unknown or not offered yet are
    # refused.
    if 'ui_theme' in data:
        from src.config import ui_themes
        value = data['ui_theme']
        if value is not None and not ui_themes.is_available(value):
            return jsonify(api_error('invalid_ui_theme')), 400
        current_user.ui_theme = value
    # The assistant's name (src/utils/assistant_name.py): a short plain
    # name; empty or null goes back to the default.
    if 'assistant_name' in data:
        from src.utils.assistant_name import clean_assistant_name
        try:
            current_user.assistant_name = clean_assistant_name(data['assistant_name'])
        except ValueError:
            return jsonify(api_error('invalid_assistant_name')), 400

    db.session.commit()

    from src.utils.assistant_name import assistant_name_of
    return jsonify({
        'success': True,
        'message': translate('server.apiMessage.preferencesSaved'),
        'ui_language': current_user.ui_language,
        'assistant_name': assistant_name_of(current_user),
    })


@system_bp.route('/api/user/whats-new/seen', methods=['POST'])
@login_required
def mark_whats_new_seen():
    """Record that the user has read the current release's What's new notes."""
    from src.config.version import release_key
    current_user.whats_new_seen = release_key()
    db.session.commit()
    return jsonify({'success': True, 'seen': current_user.whats_new_seen})


def _storage_meter(user):
    """Storage against the quota; has_quota is False without one. The labels
    are in the interface language's number format (#481)."""
    try:
        from src.services.storage_quota import usage
        u = usage(user)
    except Exception as e:
        current_app.logger.warning(f"Could not read storage usage for user {user.id}: {e}")
        return {'has_quota': False}

    if not u['quota_bytes']:
        return {'has_quota': False, 'used_bytes': u['used_bytes']}
    return {'has_quota': True, 'used_bytes': u['used_bytes'], 'quota_bytes': u['quota_bytes'],
            'percentage': u['percentage'], 'level': u['level'], 'used_label': format_file_size(u['used_bytes']),
            'quota_label': format_file_size(u['quota_bytes'])}


@system_bp.route('/api/user/token-budget', methods=['GET'])
@login_required
def get_user_token_budget():
    """Get current user's token budget status, and storage against the
    quota for the header meters (#413)."""
    try:
        user = current_user
        storage = _storage_meter(user)

        tokens = usage_summary(user)['tokens']
        # No budget: has_budget false, and usage and percentage 0
        if not tokens['limit']:
            return jsonify({
                'has_budget': False,
                'budget': None,
                'usage': 0,
                'percentage': 0,
                'level': None,
                'storage': storage,
            })

        return jsonify({
            'has_budget': True,
            'budget': tokens['limit'],
            'usage': tokens['used'],
            'percentage': tokens['percentage'],
            'level': tokens['level'],
            'storage': storage,
        })
    except Exception as e:
        current_app.logger.error(f"Error getting token budget for user {current_user.id}: {e}")
        return internal_error(e)


# --- System Info API Endpoint ---


@system_bp.route('/api/system/info', methods=['GET'])
@login_required
def get_system_info():
    """Get system information including version and model details.

    Needs a signed-in user (#499). The LLM and transcription service
    addresses go to administrators only; everyone else gets the version,
    model names and connector capabilities.
    """
    try:
        # Use the same version detection logic as startup
        version = get_version()

        # The default connector: the default model saved in System settings,
        # else the environment. 'unknown' with every capability off when
        # there is none. The deprecated flag decides only with
        # USE_NEW_TRANSCRIPTION_ARCHITECTURE=false.
        legacy_asr = legacy_asr_endpoint(USE_ASR_ENDPOINT, USE_NEW_TRANSCRIPTION_ARCHITECTURE)
        transcription_info = {
            'connector': 'unknown',
            'model': None,
            'supports_diarization': legacy_asr,
            'supports_speaker_embeddings': False,
        }
        saved_default_endpoint = None

        if USE_NEW_TRANSCRIPTION_ARCHITECTURE:
            try:
                from src.services import asr_config
                connector = asr_config.default_connector()
                if connector:
                    transcription_info = {
                        'connector': asr_config.default_connector_name() or 'unknown',
                        'model': getattr(connector, 'model', None),  # Model name if available
                        'supports_diarization': connector.supports_diarization,
                        'supports_speaker_embeddings': connector.supports(TranscriptionCapability.SPEAKER_EMBEDDINGS),
                    }
                    if asr_config.default_profile_id() is not None:
                        base_url = getattr(connector, 'base_url', None)
                        saved_default_endpoint = base_url if isinstance(base_url, str) else None
            except Exception as e:
                current_app.logger.warning(f"Could not get connector info: {e}")

        # ASR status: the default connector, or the deprecated flag with the
        # legacy architecture.
        is_asr_connector = transcription_info.get('connector') == 'asr_endpoint'
        asr_enabled = is_asr_connector or legacy_asr

        # The address transcriptions go to. A saved default has its own; the
        # environment variables describe the environment connector only.
        if saved_default_endpoint is not None:
            active_endpoint = saved_default_endpoint
        elif asr_enabled:
            active_endpoint = ASR_BASE_URL
        else:
            active_endpoint = os.environ.get('TRANSCRIPTION_BASE_URL', 'https://api.openai.com/v1')

        llm = llm_config.resolve_config('text')
        info = {
            'version': version,
            'llm_model': llm['model_name'],
            'asr_enabled': asr_enabled,
            'transcription': transcription_info,
        }
        if current_user.is_admin:
            info.update({
                'llm_endpoint': llm['base_url'],
                'transcription_endpoint': active_endpoint,  # The actual endpoint being used
                # Legacy fields for backwards compatibility
                'whisper_endpoint': os.environ.get('TRANSCRIPTION_BASE_URL', 'https://api.openai.com/v1'),
                'asr_endpoint': ASR_BASE_URL if asr_enabled else None,
            })
        return jsonify(info)
    except Exception as e:
        current_app.logger.error(f"Error getting system info: {e}")
        return jsonify(api_error('system_info_unavailable')), 500

# --- Tag API Endpoints ---


def _get_transcription_model_options():
    """The visible configured profiles for the upload dropdown.

    One option per visible profile, carrying the connector and the capability
    map so the upload form adapts without another request. With no configured
    profiles the list is empty, exactly as before the feature, so the dropdown
    stays hidden and the environment default is used (issue #266).
    """
    try:
        from src.services import asr_config as _ac
        return [
            {
                'value': model['id'],
                'label': model['label'],
                'connector': model['connector'],
                'model': model['model'],
                'capabilities': model['capabilities'],
            }
            for model in _ac.visible_models()
        ]
    except Exception:
        return []


def _get_transcription_environment_option():
    """The environment (id, label, model) for tag and folder defaults that
    name its model, or None."""
    try:
        from src.services import asr_config as _ac
        return _ac.environment_option()
    except Exception:
        return None


@system_bp.route('/api/config', methods=['GET'])
@login_required
def get_config():
    """Get application configuration settings for the frontend.

    Needs a signed-in user (#502): only pages behind sign-in read it, and it
    carries the administrator's default summary prompt.
    """
    try:
        # Get configurable file size limit
        max_file_size_mb = SystemSetting.get_setting('max_file_size_mb', 250)
        # Audio-only video uploads: only the extracted audio is stored, so
        # the upload itself can be larger than max_file_size_mb. Used by
        # the frontend pre-check when "Keep audio only" is on (explicitly
        # via toggle when VIDEO_RETENTION=true, or implicitly when
        # VIDEO_RETENTION=false).
        max_audio_only_video_size_mb = SystemSetting.get_setting(
            'max_audio_only_video_size_mb',
            int(max_file_size_mb) * 4 if max_file_size_mb else 1000,
        )

        # Get chunking configuration (supports both legacy and new formats)
        chunking_info = {}
        if ENABLE_CHUNKING and chunking_service:
            mode, limit_value = chunking_service.parse_chunk_limit()
            chunking_info = {
                'chunking_enabled': True,
                'chunking_mode': mode,  # 'size' or 'duration'
                'chunking_limit': limit_value,  # Value in MB or seconds
                'chunking_limit_display': f"{limit_value}{'MB' if mode == 'size' else 's'}"
            }
        else:
            chunking_info = {
                'chunking_enabled': False,
                'chunking_mode': 'size',
                'chunking_limit': 20,
                'chunking_limit_display': '20MB'
            }

        # Check if current user can delete (for authenticated requests)
        can_delete = True  # Default to true for unauthenticated config requests
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                from src.services.recording_deletion import may_delete_recordings
                can_delete = may_delete_recordings(current_user)
        except Exception:
            pass  # If not authenticated, use default

        # The "Audio removed" filter matters when retention removes audio, or
        # when the user can remove audio by hand (same right as deleting).
        enable_audio_removed_filter = (_self.ENABLE_AUTO_DELETION and _self.DELETION_MODE == 'audio_only') or can_delete

        # The capabilities of the default connector: the default model saved
        # in System settings, else the environment. Without a connector every
        # capability is off. The deprecated flag decides only with
        # USE_NEW_TRANSCRIPTION_ARCHITECTURE=false.
        legacy_asr = legacy_asr_endpoint(USE_ASR_ENDPOINT, USE_NEW_TRANSCRIPTION_ARCHITECTURE)
        connector_supports_diarization = legacy_asr
        connector_supports_speaker_count = legacy_asr  # ASR endpoint supports min/max speakers
        connector_supports_exact_speaker_count = False  # Exact-N connectors (openasr) declare it (#362)
        connector_supports_hotwords = legacy_asr
        connector_supports_initial_prompt = legacy_asr
        is_asr_connector = False
        if USE_NEW_TRANSCRIPTION_ARCHITECTURE:
            try:
                from src.services import asr_config
                connector = asr_config.default_connector()
                if connector:
                    connector_supports_diarization = connector.supports_diarization
                    connector_supports_speaker_count = connector.supports_speaker_count_control
                    connector_supports_exact_speaker_count = connector.supports_exact_speaker_count
                    connector_supports_hotwords = connector.supports_hotwords
                    connector_supports_initial_prompt = connector.supports_initial_prompt
                    is_asr_connector = asr_config.default_connector_name() == 'asr_endpoint'
            except Exception as e:
                current_app.logger.warning(f"Could not get connector capabilities: {e}")

        # ASR status: the default connector, or the deprecated flag with the
        # legacy architecture.
        asr_enabled = is_asr_connector or legacy_asr

        # Get user's default transcription language if authenticated
        user_transcription_language = ''
        user_summary_prompt = ''
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                if current_user.transcription_language:
                    user_transcription_language = current_user.transcription_language
                if current_user.summary_prompt:
                    user_summary_prompt = current_user.summary_prompt
        except Exception:
            pass

        # Admin-defined default summary prompt. Used by the upload form to
        # surface `{{name}}` placeholders that would otherwise substitute to
        # empty strings on uploads that fall through to this prompt.
        admin_default_summary_prompt = SystemSetting.get_setting('admin_default_summary_prompt', '') or ''

        payload = {
            'max_file_size_mb': max_file_size_mb,
            'recording_disclaimer': SystemSetting.get_setting('recording_disclaimer', ''),
            'upload_disclaimer': SystemSetting.get_setting('upload_disclaimer', ''),
            'custom_banner': SystemSetting.get_setting('custom_banner', ''),
            'use_asr_endpoint': asr_enabled,  # Derived from connector or legacy env var
            'connector_supports_diarization': connector_supports_diarization,  # Connector capability
            'connector_supports_speaker_count': connector_supports_speaker_count,  # Min/max speakers
            'connector_supports_exact_speaker_count': connector_supports_exact_speaker_count,  # Exact-N only (#362)
            'connector_supports_hotwords': connector_supports_hotwords,
            'connector_supports_initial_prompt': connector_supports_initial_prompt,
            'enable_audio_removed_filter': enable_audio_removed_filter,
            # The hot settings the browser reads (src/utils/system_settings.py),
            # with the search scope in effect in place of the saved one.
            **system_settings.exposed_values(),
            # An unreadable allow-list is null here. exposed_values sends the
            # stored text, which would look like a list the picker could use.
            'allowed_attachment_extensions': system_settings.attachment_extensions_for_client(),
            'user_search_scope': _user_search_scope(),
            'can_delete_recordings': can_delete,
            'users_can_delete_enabled': users_can_delete(),
            'enable_folders': _folders_enabled(),
            'enable_auto_export': ENABLE_AUTO_EXPORT,
            'max_audio_only_video_size_mb': max_audio_only_video_size_mb,
            'user_transcription_language': user_transcription_language,
            'user_summary_prompt': user_summary_prompt,
            'admin_default_summary_prompt': admin_default_summary_prompt,
            'transcription_model_options': _get_transcription_model_options(),
            'transcription_environment_option': _get_transcription_environment_option(),
            **chunking_info
        }
        # "What's new" after an update (src/config/version.py release_key)
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                from src.config.version import get_version, release_key
                from src.services import ambrose_chats, live_text, version_history
                from src.services.meeting_calendar import service as meeting_calendar
                payload['whats_new'] = {
                    'enabled': bool(SystemSetting.get_setting('show_whats_new', True)),
                    'release': release_key(),
                    'version': get_version(),
                    'seen': current_user.whats_new_seen,
                    # Notes about a feature are shown only to users who have it.
                    'features': {'meeting_calendar': meeting_calendar.available_for(current_user),
                                 'live_text': live_text.enabled(),
                                 'version_history': version_history.allowed(),
                                 'persistent_chats': ambrose_chats.can_use(current_user)},
                }
        except Exception as e:
            current_app.logger.warning(f"Could not read the What's new state: {e}")
        return jsonify(payload)
    except Exception as e:
        current_app.logger.error(f"Error fetching configuration: {e}")
        return internal_error(e)




@system_bp.route('/api/csrf-token', methods=['GET'])
def get_csrf_token():
    """Get a fresh CSRF token for the frontend."""
    try:
        from flask_wtf.csrf import generate_csrf
        token = generate_csrf()
        current_app.logger.info("Fresh CSRF token generated successfully")
        return jsonify({'csrf_token': token})
    except Exception as e:
        current_app.logger.error(f"Error generating CSRF token: {e}")
        return internal_error(e)

# --- Flask Routes ---


@system_bp.route('/api/permissions/can-delete', methods=['GET'])
@login_required
def check_deletion_permission():
    """Check if the current user can delete recordings."""
    try:
        from src.services.recording_deletion import may_delete_recordings
        return jsonify({
            'can_delete': may_delete_recordings(current_user),
            'is_admin': current_user.is_admin,
            'users_can_delete_enabled': users_can_delete()
        })
    except Exception as e:
        current_app.logger.error(f"Error checking deletion permissions: {e}")
        return internal_error(e)


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils import system_settings
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'ENABLE_AUTO_DELETION', 'DELETION_MODE')
