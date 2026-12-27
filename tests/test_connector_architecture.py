#!/usr/bin/env python3
"""
Test script for the transcription connector architecture.

This script tests:
1. Connector auto-detection from environment variables
2. Backwards compatibility with legacy config
3. Connector specifications and capabilities
4. Chunking logic (connector-aware)
5. Codec handling per connector
6. Request/Response data types
7. gpt-transcribe request parameters, pricing and auto-detection

Run with: docker exec speakr-dev python /app/tests/test_connector_architecture.py
"""

import os
import sys
import io
import json
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest as _pytest


@_pytest.fixture(autouse=True)
def _restore_environment():
    """The tests here clear transcription settings from os.environ and
    rebuild the connector registry. Both are put back afterwards, so later
    tests in the same process keep the settings conftest.py made."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)
    from src.services.transcription import registry
    registry._registry = None
    registry.ConnectorRegistry._instance = None
    registry.ConnectorRegistry._initialized = False
    registry.ConnectorRegistry._active_connector = None


def clear_env():
    """Clear all transcription-related environment variables."""
    keys_to_clear = [
        'TRANSCRIPTION_CONNECTOR', 'TRANSCRIPTION_API_KEY', 'TRANSCRIPTION_BASE_URL',
        'TRANSCRIPTION_MODEL', 'WHISPER_MODEL', 'USE_ASR_ENDPOINT', 'ASR_BASE_URL',
        'ASR_DIARIZE', 'ASR_RETURN_SPEAKER_EMBEDDINGS', 'ASR_TIMEOUT',
        'ASR_MIN_SPEAKERS', 'ASR_MAX_SPEAKERS', 'ENABLE_CHUNKING', 'CHUNK_LIMIT',
        'CHUNK_OVERLAP_SECONDS', 'AUDIO_UNSUPPORTED_CODECS',
    ]
    for key in keys_to_clear:
        os.environ.pop(key, None)


from tests.support import reset_registry


# =============================================================================
# TEST SECTION 1: Base Classes and Data Types
# =============================================================================

def test_base_classes():
    """Test base classes and data types."""

    from src.services.transcription.base import (
        TranscriptionCapability, ConnectorSpecifications, TranscriptionRequest,
        TranscriptionResponse, TranscriptionSegment,
    )

    assert TranscriptionCapability.DIARIZATION is not None
    assert TranscriptionCapability.TIMESTAMPS is not None
    assert TranscriptionCapability.SPEAKER_COUNT_CONTROL is not None

    specs = ConnectorSpecifications()
    assert specs.max_file_size_bytes is None
    assert specs.handles_chunking_internally is False
    assert specs.recommended_chunk_seconds == 600

    specs = ConnectorSpecifications(
        max_file_size_bytes=25 * 1024 * 1024,
        handles_chunking_internally=True,
        unsupported_codecs=frozenset({'opus'})
    )
    assert specs.max_file_size_bytes == 25 * 1024 * 1024
    assert 'opus' in specs.unsupported_codecs

    audio = io.BytesIO(b"fake audio data")
    request = TranscriptionRequest(audio_file=audio, filename="test.wav", diarize=True)
    assert request.filename == "test.wav"
    assert request.diarize is True

    segments = [
        TranscriptionSegment(text="Hello", speaker="SPEAKER_00", start_time=0.0, end_time=1.0),
        TranscriptionSegment(text="World", speaker="SPEAKER_01", start_time=1.0, end_time=2.0),
    ]
    response = TranscriptionResponse(text="Hello World", segments=segments, provider="test")
    storage = response.to_storage_format()
    data = json.loads(storage)
    assert len(data) == 2
    assert data[0]['speaker'] == "SPEAKER_00"

    segments = [TranscriptionSegment(text="Hello", speaker="SPEAKER_00")]
    response = TranscriptionResponse(text="Hello", segments=segments)
    assert response.has_diarization() is True

    response2 = TranscriptionResponse(text="Hello", segments=None)
    assert response2.has_diarization() is False


# =============================================================================
# TEST SECTION 2: Connector Auto-Detection
# =============================================================================

def test_auto_detection():
    """Test connector auto-detection from environment variables."""

    from src.services.transcription.registry import get_registry

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_CONNECTOR'] = 'openai_whisper'
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['ASR_BASE_URL'] = 'http://should-be-ignored:9000'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_whisper'

    clear_env()
    reset_registry()
    os.environ['ASR_BASE_URL'] = 'http://whisperx:9000'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'asr_endpoint'

    clear_env()
    reset_registry()
    os.environ['USE_ASR_ENDPOINT'] = 'true'
    os.environ['ASR_BASE_URL'] = 'http://whisperx:9000'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'asr_endpoint'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['TRANSCRIPTION_MODEL'] = 'gpt-4o-transcribe-diarize'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_transcribe'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['TRANSCRIPTION_MODEL'] = 'whisper-1'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_whisper'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['WHISPER_MODEL'] = 'whisper-1'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_whisper'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_whisper'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['TRANSCRIPTION_MODEL'] = 'gpt-transcribe'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_transcribe'


# =============================================================================
# TEST SECTION 3: Connector Specifications
# =============================================================================

def test_connector_specifications():
    """Test connector specifications are correctly defined."""

    from src.services.transcription.connectors.openai_whisper import OpenAIWhisperConnector
    from src.services.transcription.connectors.openai_transcribe import OpenAITranscribeConnector
    from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
    from src.services.transcription.base import TranscriptionCapability

    specs = OpenAIWhisperConnector.SPECIFICATIONS
    assert specs.max_file_size_bytes == 25 * 1024 * 1024
    assert specs.handles_chunking_internally is False

    specs = OpenAIWhisperConnector.SPECIFICATIONS
    assert specs.unsupported_codecs is not None
    assert 'opus' in specs.unsupported_codecs

    specs = OpenAITranscribeConnector.SPECIFICATIONS
    assert specs.handles_chunking_internally is False  # App must chunk for OpenAI Transcribe
    assert specs.requires_chunking_param is True  # Must send chunking_strategy param for >30s

    specs = ASREndpointConnector.SPECIFICATIONS
    assert specs.max_file_size_bytes is None
    assert specs.handles_chunking_internally is True

    assert TranscriptionCapability.DIARIZATION not in OpenAIWhisperConnector.CAPABILITIES

    # Diarization is added dynamically based on model at instance level
    connector = OpenAITranscribeConnector({'api_key': 'test', 'model': 'gpt-4o-transcribe-diarize'})
    assert TranscriptionCapability.DIARIZATION in connector.CAPABILITIES
    assert connector.supports_diarization is True

    assert TranscriptionCapability.DIARIZATION in ASREndpointConnector.CAPABILITIES
    assert TranscriptionCapability.SPEAKER_COUNT_CONTROL in ASREndpointConnector.CAPABILITIES

    assert TranscriptionCapability.SPEAKER_COUNT_CONTROL not in OpenAIWhisperConnector.CAPABILITIES
    assert TranscriptionCapability.SPEAKER_COUNT_CONTROL not in OpenAITranscribeConnector.CAPABILITIES


# =============================================================================
# TEST SECTION 4: Chunking Logic
# =============================================================================

def test_chunking_logic():
    """Test connector-aware chunking logic."""

    from src.audio_chunking import get_effective_chunking_config
    from src.services.transcription.base import ConnectorSpecifications

    clear_env()
    os.environ['ENABLE_CHUNKING'] = 'true'
    os.environ['CHUNK_LIMIT'] = '20MB'
    specs = ConnectorSpecifications(handles_chunking_internally=True)
    config = get_effective_chunking_config(specs)
    assert config.enabled is False
    assert config.source == 'connector_internal'

    clear_env()
    os.environ['ENABLE_CHUNKING'] = 'true'
    os.environ['CHUNK_LIMIT'] = '15MB'
    os.environ['CHUNK_OVERLAP_SECONDS'] = '5'
    specs = ConnectorSpecifications(handles_chunking_internally=False)
    config = get_effective_chunking_config(specs)
    assert config.enabled is True
    assert config.source == 'env'
    assert config.mode == 'size'
    assert config.limit_value == 15.0

    clear_env()
    os.environ['ENABLE_CHUNKING'] = 'false'
    specs = ConnectorSpecifications(handles_chunking_internally=False)
    config = get_effective_chunking_config(specs)
    assert config.enabled is False
    assert config.source == 'disabled'

    clear_env()
    os.environ['ENABLE_CHUNKING'] = 'true'
    os.environ['CHUNK_LIMIT'] = '10m'
    specs = ConnectorSpecifications(handles_chunking_internally=False)
    config = get_effective_chunking_config(specs)
    assert config.enabled is True
    assert config.mode == 'duration'
    assert config.limit_value == 600.0


# =============================================================================
# TEST SECTION 5: Codec Handling
# =============================================================================

_RELOADED_PREFIXES = ('src.utils', 'src.config')


def _restore_modules(saved):
    """Put back the modules a fresh import replaced, and their package attributes.

    Without this, every later test file sees two copies of src.utils.*: the app
    and its blueprints keep the classes they imported (FFmpegError, for one),
    while patch("src.utils....") and new imports reach the fresh copies, so an
    `except FFmpegError` in src/api/recordings.py no longer matches the
    exception a test raises.
    """
    for name in [n for n in sys.modules if n.startswith(_RELOADED_PREFIXES)]:
        del sys.modules[name]
    sys.modules.update(saved)
    for name, module in saved.items():
        parent, _, child = name.rpartition('.')
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)


def test_codec_handling():
    saved = {n: m for n, m in sys.modules.items() if n.startswith(_RELOADED_PREFIXES)}
    saved_codecs = os.environ.get('AUDIO_UNSUPPORTED_CODECS')
    try:
        _check_codec_handling()
    finally:
        if saved_codecs is None:
            os.environ.pop('AUDIO_UNSUPPORTED_CODECS', None)
        else:
            os.environ['AUDIO_UNSUPPORTED_CODECS'] = saved_codecs
        _restore_modules(saved)


def _check_codec_handling():
    """Test codec handling with connector specifications."""

    from src.services.transcription.base import ConnectorSpecifications

    def reload_audio_module():
        """Properly reload audio_conversion module with fresh env vars."""
        import sys
        # Remove relevant modules from cache to force fresh import
        # app_config reads AUDIO_UNSUPPORTED_CODECS at import time
        for mod_name in list(sys.modules.keys()):
            if mod_name.startswith('src.utils') or mod_name.startswith('src.config'):
                del sys.modules[mod_name]
        from src.utils import audio_conversion
        return audio_conversion

    clear_env()
    mod = reload_audio_module()
    codecs = mod.get_supported_codecs()
    assert 'mp3' in codecs
    assert 'flac' in codecs

    clear_env()
    mod = reload_audio_module()
    specs = ConnectorSpecifications(unsupported_codecs=frozenset({'opus', 'vorbis'}))
    codecs = mod.get_supported_codecs(connector_specs=specs)
    assert 'opus' not in codecs
    assert 'vorbis' not in codecs
    assert 'mp3' in codecs

    clear_env()
    os.environ['AUDIO_UNSUPPORTED_CODECS'] = 'aac,opus'
    mod = reload_audio_module()
    codecs = mod.get_supported_codecs()
    assert 'aac' not in codecs, f"aac should not be in {codecs}"
    assert 'opus' not in codecs, f"opus should not be in {codecs}"

    clear_env()
    os.environ['AUDIO_UNSUPPORTED_CODECS'] = 'aac'
    mod = reload_audio_module()
    specs = ConnectorSpecifications(unsupported_codecs=frozenset({'opus'}))
    codecs = mod.get_supported_codecs(connector_specs=specs)
    assert 'aac' not in codecs, f"aac should not be in {codecs}"
    assert 'opus' not in codecs, f"opus should not be in {codecs}"
    assert 'mp3' in codecs


# =============================================================================
# TEST SECTION 6: Connector Capabilities
# =============================================================================

def test_connector_capabilities():
    """Test connector capabilities are exposed correctly."""

    from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
    from src.services.transcription.connectors.openai_transcribe import OpenAITranscribeConnector
    from src.services.transcription.base import TranscriptionCapability

    connector = ASREndpointConnector({'base_url': 'http://test:9000'})
    assert connector.supports_diarization is True

    connector = ASREndpointConnector({'base_url': 'http://test:9000'})
    assert connector.supports_speaker_count_control is True

    connector = OpenAITranscribeConnector({'api_key': 'test-key', 'model': 'gpt-4o-transcribe-diarize'})
    assert connector.supports_diarization is True
    assert connector.supports_speaker_count_control is False

    connector = ASREndpointConnector({'base_url': 'http://test:9000'})
    assert connector.supports(TranscriptionCapability.DIARIZATION) is True
    assert connector.supports(TranscriptionCapability.STREAMING) is False


# =============================================================================
# TEST SECTION 7: Registry Operations
# =============================================================================

def test_registry_operations():
    """Test registry listing and connector info."""

    from src.services.transcription.registry import get_registry

    clear_env()
    reset_registry()
    registry = get_registry()
    connectors = registry.list_connectors()
    names = [c['name'] for c in connectors]
    assert 'openai_whisper' in names
    assert 'openai_transcribe' in names
    assert 'asr_endpoint' in names

    clear_env()
    reset_registry()
    registry = get_registry()
    connectors = registry.list_connectors()
    asr = next(c for c in connectors if c['name'] == 'asr_endpoint')
    assert 'DIARIZATION' in asr['capabilities']
    assert 'SPEAKER_COUNT_CONTROL' in asr['capabilities']

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_API_KEY'] = 'test-key'
    os.environ['TRANSCRIPTION_MODEL'] = 'whisper-1'
    registry = get_registry()
    registry.initialize_from_env()
    assert registry.get_active_connector_name() == 'openai_whisper'

    os.environ['TRANSCRIPTION_MODEL'] = 'gpt-4o-transcribe-diarize'
    registry.reinitialize()
    assert registry.get_active_connector_name() == 'openai_transcribe'


# =============================================================================
# TEST SECTION 8: Edge Cases
# =============================================================================

def test_edge_cases():
    """Test edge cases and error handling."""

    from src.services.transcription.registry import get_registry
    from src.services.transcription.exceptions import ConfigurationError
    from src.services.transcription.base import TranscriptionResponse, TranscriptionSegment

    # Empty segments list returns the text (empty string), not "[]"
    response = TranscriptionResponse(text="", segments=[], provider="test")
    assert response.to_storage_format() == ""
    assert response.has_diarization() is False

    segments = [TranscriptionSegment(text="Hello", speaker=None)]
    response = TranscriptionResponse(text="Hello", segments=segments)
    storage = response.to_storage_format()
    data = json.loads(storage)
    assert data[0]['speaker'] == 'Unknown Speaker'

    clear_env()
    reset_registry()
    os.environ['TRANSCRIPTION_CONNECTOR'] = 'nonexistent_connector'
    registry = get_registry()
    try:
        registry.initialize_from_env()
        assert False, "Should have raised ConfigurationError"
    except ConfigurationError as e:
        assert 'Unknown connector' in str(e)

    from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
    try:
        ASREndpointConnector({})
        assert False, "Should have raised ConfigurationError"
    except ConfigurationError as e:
        assert 'base_url' in str(e)

    clear_env()
    reset_registry()
    os.environ['ASR_BASE_URL'] = 'http://whisperx:9000  # This is a comment'
    registry = get_registry()
    connector = registry.initialize_from_env()
    assert connector.base_url == 'http://whisperx:9000'


# =============================================================================
# TEST SECTION 9: gpt-transcribe Request Parameters
# =============================================================================

def test_gpt_transcribe():
    """Test the request parameters and price of gpt-transcribe."""

    from unittest.mock import MagicMock
    from src.services.transcription.base import TranscriptionRequest
    from src.services.transcription.connectors.openai_transcribe import OpenAITranscribeConnector
    from src.services.transcription_tracking import get_transcription_cost_per_minute

    def create_params(model):
        connector = OpenAITranscribeConnector({'api_key': 'test', 'model': model})
        connector.client = MagicMock()
        connector.client.audio.transcriptions.create.return_value = MagicMock(spec=['text'], text='hello')
        connector.transcribe(TranscriptionRequest(
            audio_file=io.BytesIO(b'audio'), filename='a.mp3', language='cs',
            hotwords='A, B, <bad>, B', prompt='P'))
        return connector.client.audio.transcriptions.create.call_args.kwargs

    params = create_params('gpt-transcribe')
    assert params['languages'] == ['cs']
    assert params['keywords'] == ['A', 'B']
    assert params['prompt'] == 'P'
    assert 'language' not in params

    params = create_params('gpt-4o-transcribe')
    assert params['language'] == 'cs'
    assert params['prompt'] == 'P. A, B, <bad>, B'

    assert get_transcription_cost_per_minute('openai_transcribe', 'gpt-transcribe') == 0.0045
