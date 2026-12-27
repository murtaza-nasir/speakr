"""
Connector registry for managing transcription connectors.

Provides factory pattern for creating and managing transcription connectors,
with auto-detection from environment variables for backwards compatibility.
"""

import os
import logging
from contextlib import contextmanager
from typing import Dict, Any, Optional, Type, List

from .base import BaseTranscriptionConnector, TranscriptionRequest, TranscriptionResponse
from .exceptions import ConfigurationError, TranscriptionNotConfigured
from src.utils.secret_env import SECRET_NAMES, SecretFileError, file_variable, secret_from_env

from src.utils.error_text import log_failure

logger = logging.getLogger(__name__)


def _secret_from_env(name: str) -> str:
    """A secret of the environment or of its NAME_FILE file (src/utils/secret_env.py).

    A file that gives no secret is a ConfigurationError whose text names the
    variable only.
    """
    try:
        return secret_from_env(name, strict=True)
    except SecretFileError as error:
        raise ConfigurationError(str(error)) from None


def transcription_api_key_from_env() -> str:
    """Read the shared transcription key when building a connector or an environment profile."""
    return _secret_from_env('TRANSCRIPTION_API_KEY')


class ConnectorRegistry:
    """
    Registry for managing transcription connectors.

    Singleton pattern - use get_registry() to get the shared instance.
    """

    _instance = None
    _connectors: Dict[str, Type[BaseTranscriptionConnector]] = {}
    _active_connector: Optional[BaseTranscriptionConnector] = None
    _connector_name: str = ""
    _initialized: bool = False
    # (environment signature, message) of the last failed initialize_from_env().
    _environment_failure: Optional[tuple] = None
    # True inside failures_reported_by_caller().
    _caller_reports: bool = False

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._register_builtin_connectors()
        self._initialized = True

    def _register_builtin_connectors(self):
        """Register all built-in connectors."""
        from .connectors.openai_whisper import OpenAIWhisperConnector
        from .connectors.openai_transcribe import OpenAITranscribeConnector
        from .connectors.asr_endpoint import ASREndpointConnector
        from .connectors.azure_openai_transcribe import AzureOpenAITranscribeConnector
        from .connectors.mistral import MistralTranscriptionConnector
        from .connectors.vibevoice import VibeVoiceTranscriptionConnector
        from .connectors.alibaba_funasr import AlibabaFunASRConnector
        from .connectors.mossland import MosslandTranscriptionConnector
        from .connectors.assemblyai import AssemblyAITranscriptionConnector
        from .connectors.tencent_asr import TencentASRConnector
        from .connectors.openasr import OpenASRTranscriptionConnector
        from .connectors.audiocpp import AudioCppTranscriptionConnector

        self.register('openai_whisper', OpenAIWhisperConnector)
        self.register('openai_transcribe', OpenAITranscribeConnector)
        self.register('asr_endpoint', ASREndpointConnector)
        self.register('azure_openai_transcribe', AzureOpenAITranscribeConnector)
        self.register('mistral', MistralTranscriptionConnector)
        self.register('vibevoice', VibeVoiceTranscriptionConnector)
        self.register('funasr', AlibabaFunASRConnector)
        self.register('mossland', MosslandTranscriptionConnector)
        self.register('assemblyai', AssemblyAITranscriptionConnector)
        self.register('tencent_asr', TencentASRConnector)
        self.register('openasr', OpenASRTranscriptionConnector)
        self.register('audiocpp', AudioCppTranscriptionConnector)

    def register(self, name: str, connector_class: Type[BaseTranscriptionConnector]):
        """
        Register a connector class.

        Args:
            name: Unique name for the connector
            connector_class: The connector class to register
        """
        self._connectors[name] = connector_class
        logger.debug(f"Registered transcription connector: {name}")

    def get_connector_class(self, name: str) -> Type[BaseTranscriptionConnector]:
        """
        Get a connector class by name.

        Args:
            name: The connector name

        Returns:
            The connector class

        Raises:
            ConfigurationError: If connector not found
        """
        if name not in self._connectors:
            raise ConfigurationError(
                f"Unknown connector: {name}. Available: {list(self._connectors.keys())}"
            )
        return self._connectors[name]

    def create_connector(self, name: str, config: Dict[str, Any]) -> BaseTranscriptionConnector:
        """
        Create a connector instance.

        Args:
            name: The connector name
            config: Configuration dict for the connector

        Returns:
            Configured connector instance
        """
        connector_class = self.get_connector_class(name)
        return connector_class(config)

    def list_connectors(self) -> List[Dict[str, Any]]:
        """
        List all registered connectors with their capabilities.

        Returns:
            List of connector info dicts
        """
        result = []
        for name, cls in self._connectors.items():
            result.append({
                'name': name,
                'display_name': cls.DISPLAY_NAME or name,
                'description': cls.DESCRIPTION,
                'provider_name': cls.PROVIDER_NAME,
                'capabilities': [c.name for c in cls.CAPABILITIES],
                'config_schema': cls.get_config_schema()
            })
        return result

    @contextmanager
    def failures_reported_by_caller(self):
        """Inside the block a failed initialize_from_env() is logged at debug
        level only, whoever asked: the caller of the block reports the state.

        The start uses this for the steps before its own transcription
        check, so that an instance without a transcription service has one
        error line and not a second one from the first step that asked.
        """
        previous = self._caller_reports
        self._caller_reports = True
        try:
            yield
        finally:
            self._caller_reports = previous

    @staticmethod
    def _environment_signature() -> int:
        """A value that changes when the environment or a secret file changes."""
        files = []
        for name in SECRET_NAMES:
            path = os.environ.get(file_variable(name))
            if not path:
                continue
            try:
                status = os.stat(path)
                files.append((path, status.st_mtime_ns, status.st_size))
            except OSError:
                files.append((path, None, None))
        return hash((frozenset(os.environ.items()), tuple(files)))

    def initialize_from_env(self, log_failure: bool = True) -> BaseTranscriptionConnector:
        """
        Initialize the active connector from environment variables.

        An environment that configures no usable connector is a
        ConfigurationError. The failure is kept with a signature of the
        environment. Every call makes a new attempt, and a failure that
        repeats in the same environment is logged at debug level only: the
        request paths that ask for the environment connector therefore do
        not fill the log on an instance that is configured in System settings
        only. ``log_failure=False`` leaves the report of a failure to the
        caller.

        Returns:
            The initialized connector
        """
        signature = self._environment_signature()
        failure = self._environment_failure
        repeated = failure is not None and failure[0] == signature
        try:
            connector = self._initialize_from_env(repeated)
        except Exception as e:
            message = str(e)
            if not isinstance(e, ConfigurationError):
                message = f"Failed to initialize the transcription connector: {message}"
            known = repeated and failure[1] == message
            self._environment_failure = (signature, message)
            if log_failure and not known and not self._caller_reports:
                logger.error(message)
            else:
                logger.debug(message)
            if isinstance(e, ConfigurationError):
                raise
            raise ConfigurationError(message) from e
        self._environment_failure = None
        return connector

    def _initialize_from_env(self, repeated: bool = False) -> BaseTranscriptionConnector:
        """
        Build the active connector from environment variables.

        Auto-detection priority:
        1. TRANSCRIPTION_CONNECTOR - explicit connector name
        2. ASR_BASE_URL contains dashscope - use FunASR connector
        3. ASR_BASE_URL is set - use ASR endpoint (smarter detection)
           - USE_ASR_ENDPOINT=true also works (backwards compat, with deprecation warning)
        4. TRANSCRIPTION_MODEL names a model of the OpenAI Transcribe connector - use OpenAI Transcribe
        5. TRANSCRIPTION_MODEL is set - use OpenAI Whisper with that model
        6. Default to OpenAI Whisper (whisper-1)

        ``repeated`` is True for a new attempt in an environment that gave no
        connector before: the detection lines are then written at debug level.

        Returns:
            The initialized connector
        """
        info = logger.debug if repeated else logger.info
        warning = logger.debug if repeated else logger.warning
        connector_name = os.environ.get('TRANSCRIPTION_CONNECTOR', '').lower().strip()

        if not connector_name:
            # Auto-detect based on existing config for backwards compatibility
            asr_base_url = os.environ.get('ASR_BASE_URL', '').strip()
            use_asr_flag = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'
            transcription_model = os.environ.get('TRANSCRIPTION_MODEL', '').lower()
            whisper_model = os.environ.get('WHISPER_MODEL', '').lower()

            # Deprecation warning for legacy USE_ASR_ENDPOINT flag
            if use_asr_flag:
                warning(
                    "USE_ASR_ENDPOINT=true is deprecated. "
                    "Set ASR_BASE_URL instead for auto-detection, or use TRANSCRIPTION_CONNECTOR=asr_endpoint"
                )

            # Priority 2: FunASR - auto-detect from ASR_BASE_URL containing dashscope
            if asr_base_url and 'dashscope.aliyuncs.com' in asr_base_url:
                connector_name = 'funasr'
                info("Auto-detected FunASR from ASR_BASE_URL")
            # Priority 3: Other ASR endpoint - check ASR_BASE_URL or legacy flag
            elif asr_base_url or use_asr_flag:
                connector_name = 'asr_endpoint'
                if asr_base_url:
                    info("Auto-detected ASR endpoint from ASR_BASE_URL")
            # Priority 3.5: Azure OpenAI - check for Azure endpoint URL
            elif self._is_azure_endpoint():
                connector_name = 'azure_openai_transcribe'
                info("Auto-detected Azure OpenAI from TRANSCRIPTION_BASE_URL")
            # Priority 4: Model-based detection
            # (only a model the connector knows: any other name would stop
            # the connector at startup, so it goes to the Whisper connector)
            elif transcription_model and self._is_openai_transcribe_model(transcription_model):
                connector_name = 'openai_transcribe'
                info(f"Auto-detected OpenAI Transcribe from TRANSCRIPTION_MODEL={transcription_model}")
            # Priority 5 & 6: OpenAI Whisper (with custom or default model)
            else:
                if transcription_model and any(m in transcription_model.lower() for m in ('gpt-4o', 'gpt-transcribe')):
                    from .connectors.openai_transcribe import OpenAITranscribeConnector
                    warning(
                        f"TRANSCRIPTION_MODEL={transcription_model} is not one of the OpenAI Transcribe "
                        f"models ({', '.join(m for m in OpenAITranscribeConnector.MODELS if not m.startswith('whisper'))}), so the OpenAI Whisper "
                        f"connector is used. Set the exact model name to use OpenAI Transcribe.")
                connector_name = 'openai_whisper'
                model = transcription_model or whisper_model or 'whisper-1'
                info(f"Using OpenAI Whisper connector with model: {model}")

        config = self._build_config_from_env(connector_name)

        try:
            self._active_connector = self.create_connector(connector_name, config)
            self._connector_name = connector_name

            logger.info(f"Initialized transcription connector: {connector_name}")
            logger.info(f"Capabilities: {[c.name for c in self._active_connector.get_capabilities()]}")

            return self._active_connector

        except Exception as e:
            raise ConfigurationError(f"Failed to initialize connector '{connector_name}': {e}") from e

    @staticmethod
    def _env_asr_timeout() -> int:
        """The connector's own timeout: ASR_TIMEOUT from .env, else 1800 s.
        A connector reads the asr_timeout_seconds System Setting on every
        request, and a saved value wins over this one."""
        from src.utils import system_settings
        return system_settings.env_value('asr_timeout_seconds')

    @staticmethod
    def _is_openai_transcribe_model(model: str) -> bool:
        """True for a GPT model name of the OpenAI Transcribe connector, in any
        case. whisper-1 is in its list too, but stays with the Whisper connector."""
        from .connectors.openai_transcribe import OpenAITranscribeConnector
        name = model.strip().lower()
        return name in OpenAITranscribeConnector.MODELS and not name.startswith('whisper')

    def _is_azure_endpoint(self) -> bool:
        """Check if the TRANSCRIPTION_BASE_URL points to an Azure OpenAI endpoint."""
        base_url = os.environ.get('TRANSCRIPTION_BASE_URL', '').lower()
        return '.openai.azure.com' in base_url or '.cognitiveservices.azure.com' in base_url

    def _build_config_from_env(self, connector_name: str) -> Dict[str, Any]:
        """
        Build connector config from environment variables.

        Args:
            connector_name: The connector to build config for

        Returns:
            Configuration dict
        """
        if connector_name == 'asr_endpoint':
            base_url = os.environ.get('ASR_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            return {
                'base_url': base_url,
                'api_key': _secret_from_env('ASR_API_KEY'),
                'timeout': self._env_asr_timeout(),
                'diarize': os.environ.get('ASR_DIARIZE', 'true').lower() == 'true',
                'return_speaker_embeddings': os.environ.get('ASR_RETURN_SPEAKER_EMBEDDINGS', 'false').lower() == 'true'
            }

        elif connector_name == 'openai_transcribe':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', 'https://api.openai.com/v1')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            return {
                'api_key': transcription_api_key_from_env(),
                'base_url': base_url,
                'model': os.environ.get('TRANSCRIPTION_MODEL', 'gpt-4o-transcribe')
            }

        elif connector_name == 'azure_openai_transcribe':
            # Azure OpenAI requires endpoint and deployment_name
            # TRANSCRIPTION_BASE_URL should be the Azure endpoint (e.g., https://your-resource.openai.azure.com)
            endpoint = os.environ.get('TRANSCRIPTION_BASE_URL', '')
            if endpoint:
                endpoint = endpoint.split('#')[0].strip()
                # Remove any trailing /openai or /v1 paths - we build the full URL ourselves
                endpoint = endpoint.rstrip('/')
                for suffix in ['/openai/v1', '/openai', '/v1']:
                    if endpoint.lower().endswith(suffix):
                        endpoint = endpoint[:-len(suffix)]

            return {
                'api_key': transcription_api_key_from_env(),
                'endpoint': endpoint,
                'deployment_name': os.environ.get('AZURE_DEPLOYMENT_NAME', os.environ.get('TRANSCRIPTION_MODEL', 'gpt-4o-transcribe')),
                'api_version': os.environ.get('AZURE_API_VERSION', '2025-04-01-preview'),
                'model': os.environ.get('TRANSCRIPTION_MODEL', '')  # For capability detection
            }

        elif connector_name == 'mistral':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            return {
                'api_key': transcription_api_key_from_env(),
                'base_url': base_url or 'https://api.mistral.ai',
                'model': os.environ.get('TRANSCRIPTION_MODEL', 'voxtral-mini-latest'),
            }

        elif connector_name == 'vibevoice':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            return {
                'base_url': base_url,
                'model': os.environ.get('TRANSCRIPTION_MODEL', 'microsoft/VibeVoice-ASR'),
                'api_key': transcription_api_key_from_env(),
            }

        elif connector_name == 'funasr':
            base_url = os.environ.get('ASR_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()
            api_key = _secret_from_env('ASR_API_KEY')
            model = os.environ.get('ASR_MODEL', 'fun-asr') or 'fun-asr'

            timeout = self._env_asr_timeout()
            diarize = (os.environ.get('ASR_DIARIZE') or 'false').lower() == 'true'
            lang_str = os.environ.get('ASR_LANGUAGE_HINTS') or 'zh,en'
            language_hints = [l.strip() for l in lang_str.split(',') if l.strip()]

            # FunASR-specific params (only FUNASR_* prefix)
            poll_interval = float(os.environ.get('FUNASR_POLL_INTERVAL', '10'))
            disfluency = os.environ.get('FUNASR_DISFLUENCY_REMOVAL', 'false').lower() == 'true'
            timestamp_align = os.environ.get('FUNASR_TIMESTAMP_ALIGNMENT', 'false').lower() == 'true'
            speaker_count = os.environ.get('FUNASR_SPEAKER_COUNT', '').strip() or None
            vocabulary_id = os.environ.get('FUNASR_VOCABULARY_ID', '').strip() or None

            # channel_id: comma-separated integers
            channel_str = os.environ.get('FUNASR_CHANNEL_ID', '')
            channel_id = [int(c.strip()) for c in channel_str.split(',') if c.strip()] or None

            return {
                'base_url': base_url,
                'api_key': api_key,
                'model': model,
                'timeout': timeout,
                'poll_interval': poll_interval,
                'diarize': diarize,
                'disfluency_removal_enabled': disfluency,
                'timestamp_alignment_enabled': timestamp_align,
                'speaker_count': int(speaker_count) if speaker_count else None,
                'vocabulary_id': vocabulary_id,
                'language_hints': language_hints,
                'channel_id': channel_id,
            }

        elif connector_name == 'mossland':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            return {
                'api_key': transcription_api_key_from_env(),
                'base_url': base_url or 'https://api.mosi.cn',
                'model': os.environ.get('TRANSCRIPTION_MODEL', 'moss-transcribe-diarize'),
            }

        elif connector_name == 'tencent_asr':
            return {
                'secret_id': os.environ.get('TENCENT_SECRET_ID', ''),
                'secret_key': _secret_from_env('TENCENT_SECRET_KEY'),
                'model': os.environ.get('TENCENT_ASR_MODEL', '16k_zh_en_meeting'),
                'timeout': os.environ.get('TENCENT_ASR_TIMEOUT', '1800'),
                'poll_interval': os.environ.get('TENCENT_ASR_POLL_INTERVAL', '5'),
                'hotword_id': os.environ.get('TENCENT_ASR_HOTWORD_ID', ''),
                'staging_prefix': os.environ.get('TENCENT_ASR_STAGING_PREFIX', 'tencent-asr'),
                'diarize': os.environ.get('ASR_DIARIZE', 'true').lower() == 'true',
            }

        elif connector_name == 'assemblyai':
            # AssemblyAI's endpoint is fixed (api.assemblyai.com), so we do NOT
            # read the shared TRANSCRIPTION_BASE_URL here: a stale value left
            # over from another connector would otherwise send uploads to the
            # wrong host. Use the dedicated ASSEMBLYAI_BASE_URL only for proxies.
            base_url = os.environ.get('ASSEMBLYAI_BASE_URL', '').split('#')[0].strip()

            return {
                'api_key': transcription_api_key_from_env(),
                'base_url': base_url or 'https://api.assemblyai.com',
                # Dedicated model var (NOT the shared TRANSCRIPTION_MODEL, which
                # is often a leftover model name from another connector that
                # AssemblyAI would reject). Account default when blank; a
                # comma-separated list becomes an ordered speech_models fallback.
                'model': os.environ.get('ASSEMBLYAI_SPEECH_MODEL', ''),
                # On by default: filler words stay out of the transcript, as
                # they did before assemblyai-stt-3-7 became the default (#794).
                'remove_disfluencies': os.environ.get('ASSEMBLYAI_REMOVE_DISFLUENCIES', 'true'),
                # Seconds allowed to send the audio file (#795). The connector
                # uses 1800 when this is blank or not a positive number.
                'upload_timeout': os.environ.get('ASSEMBLYAI_UPLOAD_TIMEOUT', ''),
            }

        elif connector_name == 'openasr':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', 'http://127.0.0.1:8080')
            if base_url:
                base_url = base_url.split('#')[0].strip()
            api_key = transcription_api_key_from_env()
            model = os.environ.get('TRANSCRIPTION_MODEL', '')
            diarize = (os.environ.get('ASR_DIARIZE') or 'false').lower() == 'true'
            timeout = self._env_asr_timeout()

            return {
                'base_url': base_url,
                'api_key': api_key,
                'model': model,
                'diarize': diarize,
                'timeout': timeout,
                # Same flag as the WhisperX connector: OpenASR >= openasr#379
                # returns per-speaker embeddings on request (#380).
                'return_speaker_embeddings': (os.environ.get('ASR_RETURN_SPEAKER_EMBEDDINGS') or 'false').lower() == 'true',
            }

        elif connector_name == 'audiocpp':
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', 'http://127.0.0.1:8080')
            if base_url:
                base_url = base_url.split('#')[0].strip()
            timeout = self._env_asr_timeout()
            try:
                max_duration = int(os.environ.get('AUDIOCPP_MAX_DURATION_SECONDS') or '0')
            except ValueError:
                max_duration = 0
            return {
                'base_url': base_url,
                # Optional: audio.cpp itself checks no key, a proxy in front
                # of it (LocalAI, llama-swap) may.
                'api_key': transcription_api_key_from_env(),
                # The id of a model in the audiocpp_server config.
                'model': os.environ.get('TRANSCRIPTION_MODEL', ''),
                # On when the model assigns speaker labels (VibeVoice ASR, Nemotron 3
                # Diarization); audio.cpp has no diarization option.
                'model_diarizes': (os.environ.get('ASR_DIARIZE') or 'false').lower() == 'true',
                'timeout': timeout,
                'max_duration_seconds': max_duration,
            }

        else:  # openai_whisper (default)
            base_url = os.environ.get('TRANSCRIPTION_BASE_URL', '')
            if base_url:
                base_url = base_url.split('#')[0].strip()

            # Support both TRANSCRIPTION_MODEL and legacy WHISPER_MODEL
            # TRANSCRIPTION_MODEL takes priority for custom Whisper variants
            model = os.environ.get('TRANSCRIPTION_MODEL', '') or os.environ.get('WHISPER_MODEL', 'whisper-1')

            return {
                'api_key': transcription_api_key_from_env(),
                'base_url': base_url or None,
                'model': model
            }

    def get_active_connector(self) -> BaseTranscriptionConnector:
        """
        Get the currently active connector.

        Initializes from environment if not already initialized.

        Returns:
            The active connector
        """
        if not self._active_connector:
            self.initialize_from_env()
        return self._active_connector

    def get_active_connector_name(self) -> str:
        """Get the name of the currently active connector."""
        if not self._active_connector:
            self.initialize_from_env()
        return self._connector_name

    def reinitialize(self) -> BaseTranscriptionConnector:
        """
        Force re-initialization of the connector.

        Useful when environment variables have changed.

        Returns:
            The newly initialized connector
        """
        self._active_connector = None
        self._connector_name = ""
        self._environment_failure = None
        return self.initialize_from_env()


# Global registry instance
_registry: Optional[ConnectorRegistry] = None


def get_registry() -> ConnectorRegistry:
    """Get the global connector registry."""
    global _registry
    if _registry is None:
        _registry = ConnectorRegistry()
    return _registry


def _asr_config():
    """asr_config, imported here: it imports this registry lazily itself."""
    from src.services import asr_config
    return asr_config


def asr_endpoint_in_use() -> bool:
    """Whether uploads go to an ASR endpoint (whisper-asr-webservice, WhisperX).

    The default connector decides: the default model saved in System
    settings, else the environment. An instance configured with ASR_BASE_URL
    or TRANSCRIPTION_CONNECTOR=asr_endpoint therefore counts, and so does a
    saved default on the ASR endpoint connector with no ASR variable in the
    environment. The deprecated USE_ASR_ENDPOINT flag still counts on its own
    (#754) while the environment is the default. With no connector at all the
    answer is False.
    """
    asr_config = _asr_config()
    try:
        from .connectors.asr_endpoint import ASREndpointConnector
        if (os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'
                and asr_config.default_profile_id() is None):
            return True
        return isinstance(asr_config.default_connector(), ASREndpointConnector)
    except Exception as e:
        logger.warning(f"Could not determine the default transcription connector: {e}")
        return False


def _default_connector() -> BaseTranscriptionConnector:
    """The connector of a transcription without a chosen model.

    The default model saved in System settings, else the environment
    (asr_config.resolve_default: the one selection entry outside
    asr_config). A saved default that cannot be built raises
    ASRProfileUnavailable. With no connector at all the error is
    TranscriptionNotConfigured, whose text names the cause for the user.
    A saved configuration that cannot even be read (a call outside an
    application context, for example) leaves the environment connector,
    and the fallback is logged: it changes which service transcribes.
    """
    asr_config = _asr_config()
    try:
        connector, _model = asr_config.resolve_default()
    except asr_config.ASRProfileUnavailable:
        raise
    except Exception as error:  # noqa: BLE001
        log_failure(logger, logging.WARNING,
                    'Could not read the saved transcription configuration; the environment connector is used', error)
        try:
            connector = get_registry().get_active_connector()
        except Exception:  # noqa: BLE001
            connector = None
    if connector is None:
        raise TranscriptionNotConfigured()
    return connector


# Convenience aliases
connector_registry = get_registry()


def _resolve_chosen_connector(value):
    """(connector, model) for a chosen value through asr_config, else (None, None).

    asr_config owns the precedence (chosen profile, saved default, else
    the environment). A chosen profile that cannot be built
    (ASRProfileUnavailable) and an instance without any connector
    (TranscriptionNotConfigured) keep raising: they are errors, never the
    default connector. Any other failure to resolve (the saved
    configuration cannot be read, for example) falls back to the default
    connector of the caller, and the fallback is logged.
    """
    asr_config = _asr_config()
    try:
        return asr_config.resolve_asr_connector(value)
    except (asr_config.ASRProfileUnavailable, TranscriptionNotConfigured):
        raise
    except Exception as error:  # noqa: BLE001
        log_failure(logger, logging.WARNING,
                    f'Could not resolve the transcription connector for {value!r}; the default connector is used', error)
        return None, None


def transcribe(request: TranscriptionRequest) -> TranscriptionResponse:
    """
    Transcribe audio using the resolved connector.

    When the request carries a model that names a configured ASR profile (or a
    legacy model name), the connector is resolved through ``asr_config``;
    otherwise the default connector is used: the default model saved in
    System settings, else the environment. With no connector at all the error
    is TranscriptionNotConfigured.
    """
    model = getattr(request, 'model', None)
    connector, resolved_model = _resolve_chosen_connector(model)
    if connector is not None and resolved_model and hasattr(request, 'model'):
        request.model = resolved_model
    if connector is None:
        connector = _default_connector()
    return connector.transcribe(request)


def get_connector(profile_id=None) -> BaseTranscriptionConnector:
    """Get a transcription connector.

    Without an argument (or with None) this returns the default connector:
    the default model saved in System settings, else the environment. With a
    profile id it resolves the configured profile through ``asr_config``.
    With no connector at all the error is TranscriptionNotConfigured.
    """
    if profile_id:
        connector, _model = _resolve_chosen_connector(profile_id)
        if connector is not None:
            return connector
    return _default_connector()


def supports_diarization() -> bool:
    """Whether the default connector supports diarization (False with no connector)."""
    try:
        return bool(_default_connector().supports_diarization)
    except Exception as e:
        logger.warning(f"Could not determine the default transcription connector: {e}")
        return False
