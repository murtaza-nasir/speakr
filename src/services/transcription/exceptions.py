"""
Custom exceptions for transcription services.
"""


class TranscriptionError(Exception):
    """Base exception for transcription errors."""
    pass


class ConfigurationError(TranscriptionError):
    """Configuration-related errors (missing or invalid config)."""
    pass


NOT_CONFIGURED_MESSAGE = (
    'No default transcription model is configured. An administrator can set one '
    'in Admin > System settings > Transcription models.'
)


class TranscriptionNotConfigured(ConfigurationError):
    """No connector exists for a transcription without a chosen model.

    No default model is saved in System settings, and the environment
    configures no transcription service.
    """

    def __init__(self, message: str = NOT_CONFIGURED_MESSAGE):
        super().__init__(message)


class ProviderError(TranscriptionError):
    """Provider/API errors."""

    def __init__(self, message: str, provider: str = None, status_code: int = None):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code


class AudioFormatError(TranscriptionError):
    """Unsupported audio format errors."""
    pass


class ChunkingError(TranscriptionError):
    """Errors during file chunking."""
    pass
