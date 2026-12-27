"""
Application configuration and initialization.
"""

import os
import sys

from src.audio_chunking import AudioChunkingService
from src.config import settings_spec
from src.config.version import get_version
from src.utils.secret_env import secret_file_errors, secret_from_env

transcription_base_url = os.environ.get("TRANSCRIPTION_BASE_URL", "")
if transcription_base_url:
    transcription_base_url = transcription_base_url.split('#')[0].strip()

# New transcription connector configuration
# TRANSCRIPTION_CONNECTOR: explicit connector name (openai_whisper, openai_transcribe, asr_endpoint)
# TRANSCRIPTION_MODEL: model to use (e.g., gpt-4o-transcribe-diarize for diarization)
TRANSCRIPTION_CONNECTOR = os.environ.get('TRANSCRIPTION_CONNECTOR', '').lower().strip()
TRANSCRIPTION_MODEL = os.environ.get('TRANSCRIPTION_MODEL', '')
if TRANSCRIPTION_MODEL:
    TRANSCRIPTION_MODEL = TRANSCRIPTION_MODEL.split('#')[0].strip()

# Optional comma-separated list of transcription models the user can pick from
# at upload/reprocess time, or set as a default on a tag/folder. When empty,
# the model dropdown is hidden and TRANSCRIPTION_MODEL above is the only model.
# Example: TRANSCRIPTION_MODELS_AVAILABLE=whisper-1,gpt-4o-transcribe,gpt-4o-transcribe-diarize
# Optional parallel labels: TRANSCRIPTION_MODEL_LABELS=Whisper,GPT-4o,GPT-4o Diarize
def _parse_models_csv(raw):
    return [m.strip() for m in raw.split(',') if m.strip()]

TRANSCRIPTION_MODELS_AVAILABLE = _parse_models_csv(os.environ.get('TRANSCRIPTION_MODELS_AVAILABLE', ''))
_labels_raw = os.environ.get('TRANSCRIPTION_MODEL_LABELS', '')
_labels = _parse_models_csv(_labels_raw)
# Pair each model with a label, falling back to the model id if no label given.
TRANSCRIPTION_MODEL_OPTIONS = [
    {'value': m, 'label': _labels[i] if i < len(_labels) else m}
    for i, m in enumerate(TRANSCRIPTION_MODELS_AVAILABLE)
]

# Feature flag for new transcription architecture (default: enabled)
USE_NEW_TRANSCRIPTION_ARCHITECTURE = os.environ.get(
    'USE_NEW_TRANSCRIPTION_ARCHITECTURE', 'true'
).lower() == 'true'

USE_ASR_ENDPOINT = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'


def legacy_asr_endpoint(use_asr_endpoint=None, use_new_transcription_architecture=None):
    """True when USE_ASR_ENDPOINT is on and the new transcription architecture is off.

    The callers pass their own flag values. A flag that is left out is read
    from this module at call time.
    """
    if use_asr_endpoint is None:
        use_asr_endpoint = USE_ASR_ENDPOINT
    if use_new_transcription_architecture is None:
        use_new_transcription_architecture = USE_NEW_TRANSCRIPTION_ARCHITECTURE
    return use_asr_endpoint and not use_new_transcription_architecture


ASR_BASE_URL = os.environ.get('ASR_BASE_URL')
if ASR_BASE_URL:
    ASR_BASE_URL = ASR_BASE_URL.split('#')[0].strip()

# The ASR connector is active with ASR_BASE_URL alone, or by name; the
# USE_ASR_ENDPOINT flag is deprecated. Reading these settings only behind the
# flag dropped ASR_MIN_SPEAKERS / ASR_MAX_SPEAKERS for every installation set
# up as documented (#415).
_ASR_CONNECTOR_ACTIVE = (
    USE_ASR_ENDPOINT
    or bool(ASR_BASE_URL)
    or os.environ.get('TRANSCRIPTION_CONNECTOR', '').strip().lower() == 'asr_endpoint'
)

if _ASR_CONNECTOR_ACTIVE:
    ASR_DIARIZE = os.environ.get('ASR_DIARIZE', 'true').lower() == 'true'
    ASR_MIN_SPEAKERS = os.environ.get('ASR_MIN_SPEAKERS')
    ASR_MAX_SPEAKERS = os.environ.get('ASR_MAX_SPEAKERS')
    # Speaker embeddings are only supported by WhisperX ASR service, not the basic whisper-asr-webservice
    ASR_RETURN_SPEAKER_EMBEDDINGS = os.environ.get('ASR_RETURN_SPEAKER_EMBEDDINGS', 'false').lower() == 'true'
else:
    ASR_DIARIZE = False
    ASR_MIN_SPEAKERS = None
    ASR_MAX_SPEAKERS = None
    ASR_RETURN_SPEAKER_EMBEDDINGS = False

# ASR chunking configuration - enables app-level chunking for self-hosted ASR services
# that may crash on long files due to GPU memory exhaustion
ASR_ENABLE_CHUNKING = os.environ.get('ASR_ENABLE_CHUNKING', 'false').lower() == 'true'
ASR_MAX_DURATION_SECONDS = int(os.environ.get('ASR_MAX_DURATION_SECONDS', '7200'))  # 2 hours default

ENABLE_CHUNKING = settings_spec.ENABLE_CHUNKING.read()
CHUNK_SIZE_MB = int(os.environ.get('CHUNK_SIZE_MB', '20'))
CHUNK_OVERLAP_SECONDS = int(os.environ.get('CHUNK_OVERLAP_SECONDS', '3'))

# Audio compression settings - compress lossless uploads (WAV, AIFF) to save storage
AUDIO_COMPRESS_UPLOADS = os.environ.get('AUDIO_COMPRESS_UPLOADS', 'true').lower() == 'true'
AUDIO_CODEC = os.environ.get('AUDIO_CODEC', 'mp3').lower()  # mp3, flac, opus
AUDIO_BITRATE = os.environ.get('AUDIO_BITRATE', '128k')  # For lossy codecs

# Video passthrough - send original video files directly to ASR without extracting audio
# Useful for custom ASR backends that handle video/multi-track audio internally

# File storage backend configuration (dual local / S3-compatible)
UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', '/data/uploads')
FILE_STORAGE_BACKEND = os.environ.get('FILE_STORAGE_BACKEND', 'local').lower().strip()  # local | s3
FILE_STORAGE_KEY_PREFIX = (os.environ.get('FILE_STORAGE_KEY_PREFIX', 'recordings') or 'recordings').strip().strip('/')
FILE_STORAGE_STAGING_DIR = os.environ.get('FILE_STORAGE_STAGING_DIR', '').strip() or os.path.join(UPLOAD_FOLDER, '_staging')
S3_BUCKET_NAME = os.environ.get('S3_BUCKET_NAME', '').strip() or None
S3_REGION = os.environ.get('S3_REGION', '').strip() or None
S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL', '').strip() or None
if S3_ENDPOINT_URL and not S3_ENDPOINT_URL.startswith(('http://', 'https://')):
    S3_ENDPOINT_URL = f'https://{S3_ENDPOINT_URL}'
S3_INTRANET_ENDPOINT_URL = os.environ.get('S3_INTRANET_ENDPOINT_URL', '').strip() or None
if S3_INTRANET_ENDPOINT_URL and not S3_INTRANET_ENDPOINT_URL.startswith(('http://', 'https://')):
    S3_INTRANET_ENDPOINT_URL = f'https://{S3_INTRANET_ENDPOINT_URL}'
S3_ACCESS_KEY_ID = secret_from_env('S3_ACCESS_KEY_ID').strip() or None
S3_SECRET_ACCESS_KEY = secret_from_env('S3_SECRET_ACCESS_KEY').strip() or None
S3_SESSION_TOKEN = secret_from_env('S3_SESSION_TOKEN').strip() or None
S3_USE_PATH_STYLE = os.environ.get('S3_USE_PATH_STYLE', 'false').lower() == 'true'
S3_VERIFY_SSL = os.environ.get('S3_VERIFY_SSL', 'true').lower() == 'true'
S3_PRESIGN_TTL_SECONDS = int(os.environ.get('S3_PRESIGN_TTL_SECONDS', '900'))
S3_PRESIGN_PUBLIC_TTL_SECONDS = int(os.environ.get('S3_PRESIGN_PUBLIC_TTL_SECONDS', '300'))

# Unsupported codecs - comma-separated list of codecs to exclude from the default supported list
# Useful when your transcription service doesn't support certain codecs (e.g., vllm doesn't support opus)
# Example: AUDIO_UNSUPPORTED_CODECS=opus,vorbis
_unsupported_codecs_str = os.environ.get('AUDIO_UNSUPPORTED_CODECS', '')
AUDIO_UNSUPPORTED_CODECS = {c.strip().lower() for c in _unsupported_codecs_str.split(',') if c.strip()}

# Email verification configuration
SMTP_HOST = os.environ.get('SMTP_HOST', '')
SMTP_PORT = int(os.environ.get('SMTP_PORT', '587'))
SMTP_USERNAME = os.environ.get('SMTP_USERNAME', '')
SMTP_PASSWORD = secret_from_env('SMTP_PASSWORD')
SMTP_USE_TLS = os.environ.get('SMTP_USE_TLS', 'true').lower() == 'true'
SMTP_USE_SSL = os.environ.get('SMTP_USE_SSL', 'false').lower() == 'true'
SMTP_FROM_ADDRESS = os.environ.get('SMTP_FROM_ADDRESS', 'noreply@yourdomain.com')
SMTP_FROM_NAME = os.environ.get('SMTP_FROM_NAME', 'Speakr')

# Create chunking service at module level so it can be imported by processing.py
# Always initialize the service - the needs_chunking() method will check ENABLE_CHUNKING
# and return False when appropriate. This allows connectors with hard limits (e.g.,
# max_duration_seconds) to still enforce chunking even when ENABLE_CHUNKING=false.
chunking_service = AudioChunkingService(CHUNK_SIZE_MB, CHUNK_OVERLAP_SECONDS)


def initialize_config(app):
    """Initialize application configuration."""
    # A NAME_FILE variable that is in use and gives no secret (file missing,
    # unreadable, not UTF-8, or without a value) stops the start here, like
    # the other configuration errors below. The message names the variable
    # only: the path and the file content can hold part of a credential.
    secret_errors = secret_file_errors()
    if secret_errors:
        for message in secret_errors:
            app.logger.error(f"ERROR: {message}")
        sys.exit(1)

    try:
        from src.services import llm_config
        # This runs at import time, outside a Flask app context, so the
        # saved configuration can only be read inside one.
        with app.app_context():
            config = llm_config.resolve_config('text', reveal_key=True)
            if not config['configured']:
                raise RuntimeError("no text model configured (set TEXT_MODEL_BASE_URL, and TEXT_MODEL_API_KEY for a hosted service)")
            app.logger.info(f"LLM configured: {config['base_url']} / {config['model_name']}")
    except Exception as e:
        app.logger.error(f"Failed to read the LLM configuration: {e}")

    # Use module-level chunking_service (already created above)
    version = get_version()

    app.logger.info(f"=== Speakr {version} Starting Up ===")

    # Initialize transcription connector
    if USE_NEW_TRANSCRIPTION_ARCHITECTURE:
        try:
            from src.services.transcription import get_registry
            registry = get_registry()
            connector = registry.initialize_from_env(log_failure=False)
            connector_name = registry.get_active_connector_name()
            capabilities = [c.name for c in connector.get_capabilities()]
            app.logger.info(f"Transcription connector initialized: {connector_name}")
            app.logger.info(f"Connector capabilities: {capabilities}")

            # Log diarization support prominently
            diarize_default = getattr(connector, 'default_diarize', connector.supports_diarization)
            if not connector.supports_diarization:
                app.logger.info("Speaker diarization: NOT AVAILABLE (connector does not support it)")
            elif not diarize_default:
                app.logger.info("Speaker diarization: DISABLED (ASR_DIARIZE=false)")
            else:
                app.logger.info("Speaker diarization: ENABLED")

        except Exception as e:
            _report_environment_without_connector(app, str(e))
    else:
        # Legacy configuration validation
        cause = _validate_legacy_transcription_config(app)
        if cause:
            _report_environment_without_connector(app, cause)

    return chunking_service, version


# The one error line of a start without any transcription connector.
NO_DEFAULT_TRANSCRIPTION_MODEL = (
    "No default transcription model is configured. Add one in Admin > System settings > "
    "Transcription models and mark it as default, or set TRANSCRIPTION_API_KEY "
    "(ASR_BASE_URL for a self-hosted service) in .env. Recordings without a chosen "
    "model cannot be transcribed until then."
)


def _report_environment_without_connector(app, cause):
    """Log what recordings use when the environment configures no connector.

    The start continues in every case, so that an administrator can add or
    correct a transcription model in System settings:

    - a default model saved in System settings is used (one info line);
    - a saved default that cannot be built is one error line that names it;
    - with no saved default, one error line says that no transcription
      model is configured.

    ``cause`` is the reason the environment gave no connector. A NAME_FILE
    secret file that gives no secret is a different error and still stops
    the start.
    """
    secret_errors = secret_file_errors(('TRANSCRIPTION_API_KEY', 'ASR_API_KEY'))
    if secret_errors:
        for message in secret_errors:
            app.logger.error(f"ERROR: {message}")
        sys.exit(1)

    from src.services import asr_config
    try:
        with app.app_context():
            # Built exactly as a job builds it, without a request to the provider.
            connector = asr_config.default_connector()
    except asr_config.ASRProfileUnavailable as error:
        app.logger.error(f"{error} The environment configures no transcription service ({cause}).")
        return
    except Exception as error:
        app.logger.error(f"{NO_DEFAULT_TRANSCRIPTION_MODEL} The saved transcription models "
                         f"could not be read ({error}). Environment: {cause}")
        return
    if connector is not None:
        app.logger.info("The environment configures no transcription service "
                        f"({cause}). The default transcription model saved in System settings is used.")
        return
    app.logger.error(f"{NO_DEFAULT_TRANSCRIPTION_MODEL} Environment: {cause}")


def _validate_legacy_transcription_config(app):
    """Validate legacy transcription configuration (backwards compatibility).

    Returns None for a usable configuration, else the reason as text: the
    caller reports it and the start continues. Only a
    TRANSCRIPTION_API_KEY_FILE that gives no key stops the start.
    """
    if USE_ASR_ENDPOINT:
        if not ASR_BASE_URL:
            return "USE_ASR_ENDPOINT is true and ASR_BASE_URL is not set"
        app.logger.info(f"Using ASR endpoint: {ASR_BASE_URL}")
    else:
        from src.services.transcription.exceptions import ConfigurationError
        from src.services.transcription.registry import transcription_api_key_from_env
        try:
            api_key = transcription_api_key_from_env()
        except ConfigurationError as e:
            # TRANSCRIPTION_API_KEY_FILE gives no key: a configuration error
            # with the usual exit, not a traceback.
            app.logger.error(f"ERROR: {e}")
            sys.exit(1)
        if not transcription_base_url or not api_key:
            return "TRANSCRIPTION_BASE_URL or TRANSCRIPTION_API_KEY is not set"
        app.logger.info(f"Using Whisper API: {transcription_base_url}")
    return None


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_EMAIL_VERIFICATION',
    'REQUIRE_EMAIL_VERIFICATION',
)
