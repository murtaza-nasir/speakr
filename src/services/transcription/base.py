"""
Base classes and data types for transcription connectors.
"""

import json
import re
from contextvars import ContextVar
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Optional, List, Dict, Any, BinaryIO, Callable, Set, FrozenSet

import httpx


class TranscriptionCapability(Enum):
    """Capabilities that connectors can declare support for."""
    DIARIZATION = auto()           # Speaker diarization
    CHUNKING = auto()              # Automatic file chunking for large files
    TIMESTAMPS = auto()            # Word/segment timestamps
    LANGUAGE_DETECTION = auto()    # Auto language detection
    KNOWN_SPEAKERS = auto()        # Support for known speaker references (future)
    SPEAKER_EMBEDDINGS = auto()    # Return speaker embeddings
    SPEAKER_COUNT_CONTROL = auto() # Support for min/max speaker count parameters
    EXACT_SPEAKER_COUNT = auto()   # Accepts exactly-N speakers only (no range); UI shows a single count field
    HOTWORDS = auto()              # Hotword/keyword biasing (or prompt-based equivalent)
    INITIAL_PROMPT = auto()        # Free-text initial prompt / context hint
    STREAMING = auto()             # Real-time streaming transcription
    LANGUAGE_SELECTION = auto()    # Accepts an explicit language parameter (request.language)


@dataclass
class ConnectorSpecifications:
    """
    Provider-specific constraints and requirements.

    Each connector declares its constraints so the application can automatically
    handle chunking, format conversion, and other preprocessing as needed.
    """
    # Size constraints
    max_file_size_bytes: Optional[int] = None  # None = unlimited

    # Duration constraints
    max_duration_seconds: Optional[int] = None  # None = unlimited
    min_duration_for_chunking: Optional[int] = None  # Provider's internal chunking threshold

    # Chunking behavior
    handles_chunking_internally: bool = False  # Provider handles large files
    requires_chunking_param: bool = False  # Must send chunking_strategy param
    recommended_chunk_seconds: int = 600  # 10 minutes default

    # Audio format support - connector-specific codec restrictions
    # None = use system defaults from get_supported_codecs()
    # Set = only allow these codecs (overrides defaults)
    supported_codecs: Optional[FrozenSet[str]] = None
    # Codecs this connector doesn't support (removed from defaults)
    # Merged with AUDIO_UNSUPPORTED_CODECS env var
    unsupported_codecs: Optional[FrozenSet[str]] = None
    # Provider accepts original audio; do not transcode or repair its container.
    preserve_original_audio: bool = False


# Default specifications for connectors that don't define their own
DEFAULT_SPECIFICATIONS = ConnectorSpecifications()


class ProbeUnsupportedError(Exception):
    """The connector has no cheap authenticated request that proves its config."""


@dataclass
class ProbeResult:
    """Outcome of a real, cheap request against the provider.

    ``ok`` is True only when the provider authenticated the request. ``models``
    is the unfiltered model list when the provider reports one. A provider
    error keeps ``status``; a timeout or a refused connection leaves it None
    and explains the failure in ``message``. ``code`` names a failure that the
    admin page words in the language of the interface.
    """

    ok: bool = False
    models: List[Dict[str, Any]] = field(default_factory=list)
    status: Optional[int] = None
    message: str = ''
    code: str = ''


# A probe must be cheap; the provider gets ten seconds to answer.
PROBE_TIMEOUT_SECONDS = 10.0

# Time allowed to send a request body that holds a whole audio file (#795).
UPLOAD_WRITE_TIMEOUT_SECONDS = 1800.0


# The most seconds an answer is waited for, while a piece of live text is
# transcribed (src/services/live_text.py). None: no such limit.
answer_limit: ContextVar[Optional[float]] = ContextVar('answer_limit', default=None)


def limited_timeout() -> Dict[str, Any]:
    """The timeout argument of a request through a shared httpx client, or
    nothing when the timeout of the client applies."""
    limit = answer_limit.get()
    return {} if limit is None else {'timeout': httpx.Timeout(limit)}


def effective_asr_timeout(config_timeout):
    """Return the saved/env ``asr_timeout_seconds`` override, else *config_timeout*, within ``answer_limit``."""
    from src.utils import system_settings
    value = system_settings.explicit('asr_timeout_seconds')
    value = config_timeout if value is None else value
    limit = answer_limit.get()
    return value if limit is None else min(float(value), limit)


def upload_timeout(write: float = UPLOAD_WRITE_TIMEOUT_SECONDS, *, default: float = 60.0,
                   **limits: Optional[float]) -> httpx.Timeout:
    """The httpx timeout of a client that sends a whole audio file.

    httpcore writes a request body over TLS in one ``send()`` call, and the
    socket timeout applies to that whole call. The write timeout therefore
    limits the total upload time, not a stall between chunks, and a short
    one fails every file that takes longer to send (#795). The write timeout
    is ``write``; connect, read and pool are ``default`` unless ``limits``
    names them.
    """
    return httpx.Timeout(default, write=write, **limits)


def probe_result_from_response(response: httpx.Response) -> ProbeResult:
    """Turn an OpenAI-style ``/models`` response into a ProbeResult."""
    status = response.status_code
    if status != 200:
        return ProbeResult(
            ok=False,
            status=status,
            message=_probe_error_detail(response),
        )
    models = []
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    data = payload.get('data') if isinstance(payload, dict) else None
    for item in data or []:
        if not isinstance(item, dict):
            continue
        model_id = item.get('id') or item.get('name')
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        entry = {'id': model_id.strip(), 'label': model_id.strip()}
        if item.get('owned_by'):
            entry['owned_by'] = item['owned_by']
        models.append(entry)
    return ProbeResult(ok=True, models=models, status=status, message='Connected.')


def probe_failure(error: Exception) -> ProbeResult:
    """Turn a transport error into a failed ProbeResult."""
    if isinstance(error, httpx.TimeoutException):
        return ProbeResult(ok=False, message='The provider request timed out.')
    return ProbeResult(ok=False, message=f'Could not reach the provider: {error}')


def filter_probe_models(models: List[Dict[str, Any]], filters) -> List[Dict[str, Any]]:
    """Keep the models whose id contains one of ``filters`` (case-insensitive)."""
    terms = tuple(term.lower() for term in (filters or ()) if term)
    if not terms:
        return list(models)
    return [
        model for model in models
        if any(term in str(model.get('id', '')).lower() for term in terms)
    ]


def _probe_error_detail(response: httpx.Response) -> str:
    detail = ''
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error = payload.get('error')
            if isinstance(error, dict):
                detail = error.get('message') or error.get('code') or ''
            elif isinstance(error, str):
                detail = error
            detail = detail or payload.get('message') or payload.get('detail') or ''
    except ValueError:
        pass
    if not detail:
        try:
            detail = (response.text or '').strip()
        except Exception:  # noqa: BLE001
            detail = ''
    detail = ' '.join(str(detail).split())
    return detail[:300] or f'HTTP {response.status_code}'


@dataclass
class TranscriptionRequest:
    """Standardized transcription request."""
    audio_file: BinaryIO
    filename: str
    mime_type: Optional[str] = None
    language: Optional[str] = None

    # Diarization options
    diarize: bool = False
    min_speakers: Optional[int] = None
    max_speakers: Optional[int] = None
    known_speaker_names: Optional[List[str]] = None
    # known_speaker_references: Dict mapping speaker label to either BinaryIO or data URL string
    known_speaker_references: Optional[Dict[str, Any]] = None

    # Advanced options
    prompt: Optional[str] = None
    hotwords: Optional[str] = None  # Comma-separated words to bias recognition
    temperature: Optional[float] = None

    # Per-request model override. When set, the connector uses this model name
    # instead of its configured default. Only honoured if the connector supports
    # multiple models (asr_endpoint, openai_*, mistral). Issue #266.
    model: Optional[str] = None

    # Provider-specific options (passthrough)
    extra_options: Dict[str, Any] = field(default_factory=dict)

    # Saved provider task, for connectors with SUPPORTS_TASK_RESUME. A
    # connector calls save_provider_task(task) as soon as the service accepts
    # a job (and with None to forget it); a retry of the same processing job
    # receives that task back in provider_task and polls it instead of
    # submitting the audio again. Both are None outside a processing job.
    provider_task: Optional[Dict[str, Any]] = None
    save_provider_task: Optional[Callable[[Optional[Dict[str, Any]]], None]] = None
    # A stable name for what is transcribed, the same on every retry of it,
    # for services that accept an idempotency key. In a processing job it
    # names the job and the audio bytes (provider_task_context); a request
    # without a saved task (a chunk, incognito mode, the voice check) gets
    # one from provider_tasks.audio_task_key.
    task_key: Optional[str] = None
    # A few seconds of a running recording (src/services/live_text.py): the
    # text is needed at once.
    live: bool = False
    # The times of the words are needed, also without speaker labels.
    word_times: bool = False
    # Stores (done, total) as the progress of the running processing job.
    # None outside a processing job.
    report_progress: Optional[Callable[[int, int], None]] = None
    # Stores what the service says it is doing (a Speakr stage word, or None)
    # on the running processing job. None outside a processing job.
    report_stage: Optional[Callable[[Optional[str]], None]] = None
    # True once the owner canceled the processing job. A connector that polls
    # asks at each poll and raises JobCanceled (src/services/job_control.py)
    # after removing its remote job. None outside a processing job.
    should_cancel: Optional[Callable[[], bool]] = None


def provider_speaker_name(name):
    """A speaker name returned by a transcription service, in the form that is
    stored, or None when the value is not a name.

    The rules of the other automatic names apply: whitespace and line breaks
    are collapsed to one space, the name is cut to the column width
    (clip_speaker_name), and a diarization label such as SPEAKER_01 or
    "Unknown Speaker" is refused (is_real_speaker_name).
    """
    from src.utils.speaker_labels import clip_speaker_name, is_real_speaker_name
    if not isinstance(name, str):
        return None
    name = clip_speaker_name(' '.join(name.split()))
    return name if is_real_speaker_name(name) else None


@dataclass
class TranscriptionSegment:
    """Single segment of transcription with optional metadata."""
    text: str
    speaker: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    confidence: Optional[float] = None
    words: Optional[List[Dict[str, Any]]] = None
    # Enrolled identity, independent of the anonymous label local to a chunk.
    identified_speaker: Optional[str] = None


@dataclass
class TranscriptionResponse:
    """Standardized transcription response."""
    # Core content
    text: str                                    # Plain text transcription
    segments: Optional[List[TranscriptionSegment]] = None  # Detailed segments

    # Metadata
    language: Optional[str] = None               # Detected language
    duration: Optional[float] = None             # Audio duration in seconds

    # Speaker information
    speakers: Optional[List[str]] = None         # List of speakers found
    speaker_embeddings: Optional[Dict[str, List[float]]] = None

    # Provider info
    provider: str = ""
    model: str = ""

    # Raw response for debugging
    raw_response: Optional[Dict[str, Any]] = None

    # Set by the worker for local vectors. Connector vectors use the backend's space.
    speaker_embeddings_space_id: Optional[int] = None

    def normalize_speaker_labels(self) -> Dict[Any, str]:
        """
        Bring the speaker labels of this result to the form SPEAKER_NN.

        Services number voices in different ways ("A", "S01", "speaker_0").
        The mapping of src/utils/speaker_labels.diarization_label_map() is
        applied to everything in this result that is keyed by a label: the
        speaker of each segment, `speakers`, the keys of
        `speaker_embeddings` and the "[label]:" line prefixes of `text`.
        `raw_response` keeps what the service sent.

        Labels are read in the order segments, `speakers`, embedding keys.
        A result that is already normalized is not changed, so a second call
        does nothing. Returns the mapping that was applied ({} for none).
        """
        from src.utils.speaker_labels import diarization_label_map

        def usable(label):
            return isinstance(label, (str, int)) and not isinstance(label, bool)

        labels = [seg.speaker for seg in self.segments or []]
        labels += list(self.speakers or [])
        labels += list(self.speaker_embeddings or {})
        mapping = diarization_label_map([label for label in labels if usable(label)])
        if not mapping:
            return {}

        def new(label):
            return mapping.get(label, label) if usable(label) else label

        for seg in self.segments or []:
            seg.speaker = new(seg.speaker)
        if self.speakers:
            self.speakers = list(dict.fromkeys(new(label) for label in self.speakers))
        if self.speaker_embeddings:
            self.speaker_embeddings = {new(label): vector for label, vector in self.speaker_embeddings.items()}
        if isinstance(self.text, str) and self.text:
            by_text = {str(label): target for label, target in mapping.items()}
            prefix = re.compile(r'^\[(' + '|'.join(re.escape(label) for label in by_text) + r')\](?=:)',
                                re.MULTILINE)
            self.text = prefix.sub(lambda match: f'[{by_text[match.group(1)]}]', self.text)
        return mapping

    def to_storage_format(self) -> str:
        """
        Convert to the JSON format used for storage in database.

        The speaker labels are normalized first (normalize_speaker_labels),
        in place: every stored transcript passes through this method, so the
        segments, `speakers` and `speaker_embeddings` of this result carry
        the stored labels afterwards. A name of the service
        (`identified_speaker`) is stored in place of the label after
        provider_speaker_name(); a value that is not a name is removed from
        the segment, which keeps its label.

        Returns a JSON string in the format expected by the existing codebase:
        [
            {
                "speaker": "SPEAKER_00",
                "sentence": "Text here",
                "start_time": 0.0,
                "end_time": 5.5
            },
            ...
        ]
        """
        self.normalize_speaker_labels()
        for seg in self.segments or []:
            if seg.identified_speaker is not None:
                seg.identified_speaker = provider_speaker_name(seg.identified_speaker)
        if self.segments:
            return json.dumps([
                {
                    'speaker': seg.identified_speaker or seg.speaker or 'Unknown Speaker',
                    'sentence': seg.text,
                    'start_time': seg.start_time,
                    'end_time': seg.end_time
                }
                for seg in self.segments
            ], ensure_ascii=False)
        # If no segments, return plain text (for non-diarized transcriptions)
        return self.text

    def has_diarization(self) -> bool:
        """Check if this response contains diarization data."""
        if not self.segments:
            return False
        return any(seg.speaker or seg.identified_speaker for seg in self.segments)


class BaseTranscriptionConnector(ABC):
    """Abstract base class for transcription connectors."""

    # Class-level capability declarations - subclasses should override
    CAPABILITIES: Set[TranscriptionCapability] = set()
    PROVIDER_NAME: str = "unknown"
    # The speaker of every segment in an answer without speaker labels, for a
    # connector that returns segments then. None: such an answer is plain text.
    UNLABELED_SPEAKER: Optional[str] = None

    # Readable name and one-line description shown by the admin UI.
    DISPLAY_NAME: str = ""
    DESCRIPTION: str = ""

    # Substring filters applied by "Discover models" to the probe result.
    # Empty means every model the provider reports is offered.
    MODEL_FILTERS: tuple = ()

    # Provider-specific constraints - subclasses should override
    SPECIFICATIONS: ConnectorSpecifications = DEFAULT_SPECIFICATIONS

    # Submit-and-poll services that charge per job set this and use
    # TranscriptionRequest.provider_task / save_provider_task.
    SUPPORTS_TASK_RESUME: bool = False

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize connector with configuration.

        Args:
            config: Provider-specific configuration dict
        """
        self.config = config
        self._validate_config()

    @abstractmethod
    def _validate_config(self) -> None:
        """
        Validate required configuration is present.

        Raises:
            ConfigurationError: If required config is missing or invalid
        """
        pass

    @abstractmethod
    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResponse:
        """
        Perform transcription.

        Args:
            request: Standardized transcription request

        Returns:
            Standardized transcription response

        Raises:
            TranscriptionError: On transcription failure
            ConfigurationError: On configuration issues
        """
        pass

    def can_label_speakers(self) -> bool:
        """Whether label_speakers() works with this service as it is now."""
        return False

    def label_speakers(self, request: 'TranscriptionRequest') -> 'TranscriptionResponse':
        """The speaker turns of the audio without a transcript: segments with
        a speaker, times and no text, and the voice embeddings if there are any."""
        raise NotImplementedError

    def supports(self, capability: TranscriptionCapability) -> bool:
        """Check if connector supports a capability."""
        return capability in self.CAPABILITIES

    def _effective_model(self, request: 'TranscriptionRequest') -> str:
        """Resolve which model to use for a given request.

        Honours the per-request override (issue #266) if present, otherwise
        falls back to the connector's configured default model.
        """
        override = (request.model or '').strip() if request and request.model else ''
        return override or getattr(self, 'model', '') or ''

    def get_capabilities(self) -> Set[TranscriptionCapability]:
        """Get all supported capabilities."""
        return self.CAPABILITIES.copy()

    @property
    def supports_diarization(self) -> bool:
        """Check if connector supports speaker diarization."""
        return TranscriptionCapability.DIARIZATION in self.CAPABILITIES

    @property
    def supports_chunking(self) -> bool:
        """Check if connector supports automatic file chunking."""
        return TranscriptionCapability.CHUNKING in self.CAPABILITIES

    @property
    def supports_speaker_count_control(self) -> bool:
        """Check if connector supports min/max speaker count parameters."""
        return TranscriptionCapability.SPEAKER_COUNT_CONTROL in self.CAPABILITIES

    @property
    def supports_exact_speaker_count(self) -> bool:
        """Check if connector accepts an exact speaker count (no range)."""
        return TranscriptionCapability.EXACT_SPEAKER_COUNT in self.CAPABILITIES

    @property
    def supports_hotwords(self) -> bool:
        """Check if connector accepts hotword/keyword biasing input."""
        return TranscriptionCapability.HOTWORDS in self.CAPABILITIES

    @property
    def supports_initial_prompt(self) -> bool:
        """Check if connector accepts an initial prompt / context hint."""
        return TranscriptionCapability.INITIAL_PROMPT in self.CAPABILITIES

    @property
    def supports_language_selection(self) -> bool:
        """Check if connector accepts an explicit transcription language."""
        return TranscriptionCapability.LANGUAGE_SELECTION in self.CAPABILITIES

    @property
    def specifications(self) -> ConnectorSpecifications:
        """Get connector specifications."""
        return self.SPECIFICATIONS

    @classmethod
    def get_config_schema(cls) -> Dict[str, Any]:
        """
        Return JSON schema for this connector's configuration.
        Useful for admin UI and validation.

        Returns:
            JSON schema dict describing required and optional config
        """
        return {}

    def list_models(self) -> List[Dict[str, Any]]:
        """Discover models the upstream provider exposes.

        Connectors that talk to an OpenAI-compatible /v1/models endpoint
        should override this. Each item is a dict with at minimum 'id' and
        an optional 'label' or 'owned_by'. The default raises
        NotImplementedError so callers can detect unsupported providers.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not implement list_models()"
        )

    def probe(self) -> 'ProbeResult':
        """Perform one real, cheap request that proves the configuration.

        Returns a ProbeResult on success or provider error. Connectors without
        a cheap authenticated request raise ProbeUnsupportedError instead of
        pretending the configuration works.
        """
        raise ProbeUnsupportedError(
            f"{type(self).__name__} does not implement probe()"
        )

    def health_check(self) -> bool:
        """
        Check if the connector is properly configured and reachable.

        Returns:
            True if the connector is healthy, False otherwise
        """
        return True
