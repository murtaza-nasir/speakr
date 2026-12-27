"""
OpenAI Whisper API connector (whisper-1 model), also used for every other
endpoint with an OpenAI-style `POST {base_url}/audio/transcriptions`, such as
OpenRouter, TrustedRouter, Groq or a LiteLLM proxy.

Without options the request and the result are those of the Whisper API:
`file`, `model` and the optional `language`, `prompt` and `temperature`, and
plain text without speaker labels.

Four optional settings of a model, all off by default, cover what such
endpoints add to that API (#717):

- `diarize`: for a request that asks for speaker labels, `diarize=true` and
  `response_format=verbose_json` are sent, and the speakers of the answer are
  read from its segments or, when only the words have one, from its words.
- `hotwords_as_keyterms`: hotwords are sent as repeated `keyterms[]` form
  parts and stay out of the prompt.
- `max_file_size_mb`: the largest file of one request (default 25).
- `timeout`: the request timeout in seconds (default: that of the OpenAI SDK).

This is the one connector for OpenAI-compatible endpoints. A second generic
connector is not added (tests/test_openai_whisper_openrouter.py guards that).
"""

import dataclasses
import json
import logging
import httpx
from openai import APIStatusError, OpenAI
from typing import Dict, Any, List, Optional, Set

from ..base import (
    BaseTranscriptionConnector,
    TranscriptionCapability,
    TranscriptionRequest,
    TranscriptionResponse,
    TranscriptionSegment,
    ConnectorSpecifications,
    PROBE_TIMEOUT_SECONDS,
    ProbeResult,
    probe_failure,
    probe_result_from_response,
)
from ..exceptions import TranscriptionError, ConfigurationError

from src.utils.error_text import log_failure
from src.utils.gateways import has_domain, is_trustedrouter
logger = logging.getLogger(__name__)

DEFAULT_MAX_FILE_SIZE_MB = 25

# (base URL, model) pairs that refused a request with `diarize`. Kept for the
# life of the process, so one recording pays for the refused request and the
# later ones are sent without the field.
_DIARIZE_REFUSED: Set[tuple] = set()


def _refuses_diarize(error: Exception) -> bool:
    """True for the 400 or 422 of an endpoint whose model does not accept `diarize`.

    OpenRouter answers 400 with "The selected model does not support diarize".
    Any other error status, and a 400 that does not name the field, is not
    repeated.
    """
    if getattr(error, 'status_code', None) not in (400, 422):
        return False
    return 'diariz' in str(error).lower()

# OpenRouter and TrustedRouter list chat and audio models together; this query
# of their models listing returns the transcription models only.
OPENROUTER_DOMAIN = 'openrouter.ai'
TRANSCRIPTION_MODELS_QUERY = {'output_modalities': 'transcription'}

# TrustedRouter takes MP3 and 16-bit PCM WAV files of up to 7 MiB and ten
# minutes, and an MP3 of up to 24 MB once it is decoded to mono: 250 seconds
# at 48 kHz.
TRUSTEDROUTER_MAX_FILE_SIZE_MB = 7
TRUSTEDROUTER_LIMITS = {
    'max_duration_seconds': 600,
    'recommended_chunk_seconds': 240,
    'unsupported_codecs': frozenset({'opus', 'vorbis', 'aac', 'flac', 'pcm_s24le', 'pcm_f32le'}),
}


def _is_openrouter(base_url: Optional[str]) -> bool:
    """True when the host of `base_url` is openrouter.ai or a subdomain of it."""
    return has_domain(base_url, OPENROUTER_DOMAIN)


def _flag(value: Any) -> bool:
    """A boolean setting; the text 'true' counts as on, any other text as off."""
    if isinstance(value, str):
        return value.strip().lower() == 'true'
    return bool(value)


def _positive_int(value: Any) -> Optional[int]:
    """`value` as a whole number above zero, or None."""
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _seconds(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _speaker_of(item: Dict[str, Any]) -> Optional[str]:
    """The speaker of a segment or word as text, or None when it has none.

    `speaker` is an index (0, 1) with most providers; some providers put a
    `speaker_label` on words instead.
    """
    for key in ('speaker', 'speaker_label'):
        value = item.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = str(value).strip()
        if text:
            return text
    return None


def _join_words(words: List[Any]) -> str:
    """Join word tokens; tokens that have their own spacing keep it."""
    tokens = [word for word in words if isinstance(word, str) and word]
    if any(token[:1].isspace() for token in tokens):
        return ''.join(tokens).strip()
    return ' '.join(token.strip() for token in tokens if token.strip())


def _segments_with_speakers(data: Dict[str, Any]) -> List[TranscriptionSegment]:
    """The segments of an answer, when at least one of them has a speaker."""
    items = [item for item in data.get('segments') or [] if isinstance(item, dict)]
    if not any(_speaker_of(item) for item in items):
        return []
    segments = []
    for item in items:
        text = item.get('text').strip() if isinstance(item.get('text'), str) else ''
        if not text:
            continue
        segments.append(TranscriptionSegment(
            text=text,
            speaker=_speaker_of(item),
            start_time=_seconds(item.get('start')),
            end_time=_seconds(item.get('end')),
        ))
    return segments


def _turns_from_words(data: Dict[str, Any]) -> List[TranscriptionSegment]:
    """Speaker turns built from the words of an answer whose segments have no speaker.

    Consecutive words of one speaker form one turn, from the start of its
    first word to the end of its last. A word without a speaker (some
    providers leave punctuation unlabeled) stays in the turn it stands in.
    """
    words = [word for word in data.get('words') or [] if isinstance(word, dict)]
    if not any(_speaker_of(word) for word in words):
        return []
    turns: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for word in words:
        speaker = _speaker_of(word)
        if current is None or (speaker and current['speaker'] and speaker != current['speaker']):
            current = {'speaker': speaker, 'words': [], 'start': None, 'end': None}
            turns.append(current)
        elif speaker and not current['speaker']:
            current['speaker'] = speaker
        token = word.get('word') if isinstance(word.get('word'), str) else word.get('text')
        current['words'].append(token)
        start, end = _seconds(word.get('start')), _seconds(word.get('end'))
        if current['start'] is None:
            current['start'] = start
        if end is not None:
            current['end'] = end
    segments = []
    for turn in turns:
        text = _join_words(turn['words'])
        if text:
            segments.append(TranscriptionSegment(
                text=text, speaker=turn['speaker'],
                start_time=turn['start'], end_time=turn['end']))
    return segments


class OpenAIWhisperConnector(BaseTranscriptionConnector):
    """Connector for OpenAI Whisper API (whisper-1 model)."""

    CAPABILITIES: Set[TranscriptionCapability] = {
        TranscriptionCapability.CHUNKING,
        TranscriptionCapability.TIMESTAMPS,
        TranscriptionCapability.LANGUAGE_DETECTION,
        TranscriptionCapability.LANGUAGE_SELECTION,
        TranscriptionCapability.HOTWORDS,
        TranscriptionCapability.INITIAL_PROMPT,
    }
    PROVIDER_NAME = "openai_whisper"
    DISPLAY_NAME = "OpenAI Whisper"
    DESCRIPTION = "OpenAI's audio transcription API, including OpenAI-compatible Whisper servers."
    MODEL_FILTERS = ('whisper',)

    # OpenAI Whisper has a 25MB file limit and doesn't handle chunking internally
    # Supported formats: mp3, mp4, mpeg, mpga, m4a, wav, webm, flac, ogg, oga
    # NOT supported: opus (used by WhatsApp voice notes, Discord)
    SPECIFICATIONS = ConnectorSpecifications(
        max_file_size_bytes=25 * 1024 * 1024,  # 25MB
        handles_chunking_internally=False,
        recommended_chunk_seconds=600,  # 10 minutes
        unsupported_codecs=frozenset({'opus'}),  # OpenAI API doesn't support opus
    )

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize the Whisper connector.

        Args:
            config: Configuration dict with keys:
                - api_key: OpenAI API key (required)
                - base_url: API base URL (optional)
                - model: Model name (default: whisper-1)
                - http_client: Optional httpx.Client instance
                - diarize: the model labels speakers (default: False)
                - hotwords_as_keyterms: send hotwords as keyterms[] (default: False)
                - max_file_size_mb: largest file of one request (default: 25)
                - timeout: request timeout in seconds (default: the SDK's)
        """
        super().__init__(config)

        # The options of an OpenAI-compatible endpoint (#717). Each instance
        # has its own capabilities and specifications; the class keeps those
        # of the Whisper API.
        self.diarize = _flag(config.get('diarize', False))
        # Speakr reads this attribute when no per-recording choice was made.
        self.default_diarize = self.diarize
        self.hotwords_as_keyterms = _flag(config.get('hotwords_as_keyterms', False))
        if self.diarize:
            self.CAPABILITIES = self.CAPABILITIES | {TranscriptionCapability.DIARIZATION}
        max_mb = _positive_int(config.get('max_file_size_mb')) or DEFAULT_MAX_FILE_SIZE_MB
        limits: Dict[str, Any] = {}
        trustedrouter = is_trustedrouter(config.get('base_url'))
        if trustedrouter:
            # A saved entry holds the default of 25, so the setting can only
            # lower the limit of the gateway.
            max_mb = min(max_mb, TRUSTEDROUTER_MAX_FILE_SIZE_MB)
            limits = TRUSTEDROUTER_LIMITS
        if max_mb != DEFAULT_MAX_FILE_SIZE_MB:
            self.SPECIFICATIONS = dataclasses.replace(
                type(self).SPECIFICATIONS, max_file_size_bytes=max_mb * 1024 * 1024, **limits)
        self._lists_transcription_models = trustedrouter or _is_openrouter(config.get('base_url'))
        if self._lists_transcription_models:
            # The listing is already limited to transcription models, and
            # their ids need not contain "whisper".
            self.MODEL_FILTERS = ()

        # Set up HTTP client with custom headers
        http_client = config.get('http_client')
        if not http_client:
            app_headers = {
                "HTTP-Referer": "https://github.com/murtaza-nasir/speakr",
                "X-Title": "Speakr - AI Audio Transcription",
                "User-Agent": "Speakr/1.0 (https://github.com/murtaza-nasir/speakr)"
            }
            http_client = httpx.Client(verify=True, headers=app_headers)

        client_options = {}
        self.timeout = _positive_int(config.get('timeout'))
        if self.timeout:
            # Without the setting the SDK keeps its own timeout, as before.
            client_options['timeout'] = httpx.Timeout(float(self.timeout), connect=5.0)

        self.client = OpenAI(
            api_key=config['api_key'],
            base_url=config.get('base_url') or None,
            http_client=http_client,
            **client_options
        )
        self.model = config.get('model', 'whisper-1')

    def _validate_config(self) -> None:
        """Validate required configuration."""
        if not self.config.get('api_key'):
            raise ConfigurationError("api_key is required for OpenAI Whisper connector")

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResponse:
        """
        Transcribe audio using OpenAI Whisper API.

        Args:
            request: Standardized transcription request

        Returns:
            TranscriptionResponse with plain text, or with speaker segments
            when `diarize` is on, the request asks for speaker labels and
            the answer has them
        """
        try:
            effective_model = self._effective_model(request)
            params = {
                "model": effective_model,
                "file": request.audio_file,
            }

            if request.language:
                params["language"] = request.language
                logger.info(f"Using transcription language: {request.language}")

            # Combine initial prompt and hotwords into a single prompt
            # OpenAI Whisper uses prompt for both steering and vocabulary hints
            prompt_parts = []
            # Form fields the Whisper API does not define. The SDK adds them
            # to the multipart body, a list as repeated `name[]` parts.
            extra_fields: Dict[str, Any] = {}
            if request.prompt:
                prompt_parts.append(request.prompt)
            if request.hotwords:
                if self.hotwords_as_keyterms:
                    keyterms = [term.strip() for term in request.hotwords.split(',') if term.strip()]
                    if keyterms:
                        extra_fields["keyterms"] = list(dict.fromkeys(keyterms))
                else:
                    prompt_parts.append(request.hotwords)
            if prompt_parts:
                params["prompt"] = ". ".join(prompt_parts)

            if request.temperature is not None:
                params["temperature"] = request.temperature

            diarize = bool(self.diarize and request.diarize)
            refused_key = (self.config.get('base_url') or '', effective_model)
            if diarize and refused_key in _DIARIZE_REFUSED:
                # This model refused the field before (see below).
                diarize = False
            plain_params = dict(params)
            if extra_fields:
                plain_params["extra_body"] = dict(extra_fields)

            logger.info(f"Sending request to Whisper API with model: {effective_model}")
            if diarize:
                # Speakers are returned in the verbose format only.
                params["response_format"] = "verbose_json"
                params["extra_body"] = {**extra_fields, "diarize": True}
                try:
                    # The body is read as it was sent: the SDK's response
                    # model does not define the speaker fields.
                    raw = self.client.audio.transcriptions.with_raw_response.create(**params)
                    return self._parse_verbose(raw.text, effective_model)
                except APIStatusError as error:
                    if not _refuses_diarize(error):
                        raise
                    # The model cannot label speakers. The recording is
                    # transcribed without speaker labels, and later requests
                    # for this model are sent without the field from the
                    # start, until the next restart.
                    _DIARIZE_REFUSED.add(refused_key)
                    logger.warning(
                        f"The model {effective_model} does not accept diarize; the request is "
                        "repeated without speaker labels. Turn off the speaker label option of "
                        "this transcription model, or choose a model that labels speakers.")
                    if hasattr(request.audio_file, 'seek'):
                        request.audio_file.seek(0)
            transcript = self.client.audio.transcriptions.create(**plain_params)

            return TranscriptionResponse(
                text=transcript.text,
                provider=self.PROVIDER_NAME,
                model=effective_model
            )

        except Exception as e:
            error_msg = str(e)
            log_failure(logger, logging.ERROR, "Whisper transcription failed", e)
            raise TranscriptionError(f"Whisper transcription failed: {error_msg}") from e

    def _parse_verbose(self, body: str, model: str) -> TranscriptionResponse:
        """Turn a verbose_json answer to a diarized request into a response.

        Providers differ: the speaker is on the segments, only on the words,
        or absent. Without any speaker the result is plain text, as for a
        request without diarization.
        """
        try:
            data = json.loads(body)
        except ValueError as error:
            raise ValueError("the endpoint did not return JSON for a verbose_json request") from error
        if not isinstance(data, dict):
            raise ValueError("the endpoint returned JSON that is not an object")

        segments = _segments_with_speakers(data) or _turns_from_words(data)
        text = data.get('text') if isinstance(data.get('text'), str) else ''
        if not text.strip() and segments:
            text = ' '.join(segment.text for segment in segments)
        language = data.get('language') if isinstance(data.get('language'), str) else None
        if not segments:
            return TranscriptionResponse(
                text=text,
                language=language,
                provider=self.PROVIDER_NAME,
                model=model,
            )

        response = TranscriptionResponse(
            text=text,
            segments=segments,
            language=language,
            duration=_seconds(data.get('duration')),
            speakers=list(dict.fromkeys(s.speaker for s in segments if s.speaker)) or None,
            provider=self.PROVIDER_NAME,
            model=model,
            raw_response=data,
        )
        # Indexes 0, 1 become SPEAKER_00, SPEAKER_01, the labels the speaker
        # dialog and the merge of chunks work with.
        response.normalize_speaker_labels()
        return response

    def list_models(self):
        """Return audio-relevant models from OpenAI's /v1/models.

        Filters the full catalog to entries whose id contains 'whisper'.
        OpenRouter and TrustedRouter are asked for their transcription models
        instead, and every model of that answer is kept.
        """
        try:
            if self._lists_transcription_models:
                resp = self.client.models.list(extra_query=dict(TRANSCRIPTION_MODELS_QUERY))
            else:
                resp = self.client.models.list()
            audio = []
            for m in resp.data:
                mid = getattr(m, 'id', '')
                if mid and (self._lists_transcription_models or 'whisper' in mid.lower()):
                    audio.append({
                        'id': mid,
                        'label': mid,
                        'owned_by': getattr(m, 'owned_by', 'openai'),
                    })
            return audio
        except Exception as e:
            logger.warning(f"openai_whisper /v1/models probe failed: {e}")
            return []

    def health_check(self) -> bool:
        """Check if the connector is properly configured."""
        return bool(self.config.get('api_key'))

    def probe(self) -> ProbeResult:
        base_url = (self.config.get('base_url') or 'https://api.openai.com/v1').rstrip('/')
        headers = {'Authorization': f"Bearer {self.config.get('api_key', '')}"}
        options = ({'params': dict(TRANSCRIPTION_MODELS_QUERY)}
                   if self._lists_transcription_models else {})
        try:
            response = httpx.get(
                f'{base_url}/models',
                headers=headers,
                timeout=PROBE_TIMEOUT_SECONDS,
                **options,
            )
        except httpx.HTTPError as error:
            return probe_failure(error)
        return probe_result_from_response(response)

    @classmethod
    def get_config_schema(cls) -> Dict[str, Any]:
        """Return JSON schema for configuration."""
        return {
            "type": "object",
            "required": ["api_key"],
            "properties": {
                "api_key": {
                    "type": "string",
                    "writeOnly": True,
                    "description": "OpenAI API key"
                },
                "base_url": {
                    "type": "string",
                    "default": None,
                    "description": "API base URL (optional, for OpenAI-compatible endpoints)"
                },
                "model": {
                    "type": "string",
                    "default": "whisper-1",
                    "description": "Whisper model to use"
                },
                "diarize": {
                    "type": "boolean",
                    "default": False,
                    "description": ("Turn on when the model can label speakers (for example through "
                                    "OpenRouter). Speaker labels are then requested with diarize=true "
                                    "and response_format=verbose_json. The endpoint may reject the "
                                    "request when the model cannot.")
                },
                "hotwords_as_keyterms": {
                    "type": "boolean",
                    "default": False,
                    "description": ("Send hotwords as a keyterms list. When off, they are added to the "
                                    "prompt. Turn on only when the endpoint accepts keyterms.")
                },
                "max_file_size_mb": {
                    "type": "integer",
                    "default": DEFAULT_MAX_FILE_SIZE_MB,
                    "description": "Largest audio file per request in MB; larger recordings are split"
                },
                "timeout": {
                    "type": "integer",
                    "description": ("Request timeout in seconds. When empty, the timeout of the "
                                    "OpenAI SDK applies (600).")
                }
            }
        }
