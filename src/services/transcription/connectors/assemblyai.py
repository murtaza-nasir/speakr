"""
AssemblyAI transcription connector.

AssemblyAI is not OpenAI-compatible: it uses an async upload-then-poll REST API
(`/v2/upload` -> `/v2/transcript` -> poll `/v2/transcript/{id}`) with its own
diarization output (an `utterances` array, times in milliseconds). It handles
long multi-speaker files in a single job (up to 10 hours), so no app-side
chunking is needed.

Config (from env via the registry):
- api_key:  TRANSCRIPTION_API_KEY            (required; sent as the `authorization` header, no Bearer)
- base_url: TRANSCRIPTION_BASE_URL           (default https://api.assemblyai.com)
- model:    ASSEMBLYAI_SPEECH_MODEL          (optional; one or comma-separated AssemblyAI models
            -> `speech_models`; foreign/blank values fall back to the account default)
- remove_disfluencies: ASSEMBLYAI_REMOVE_DISFLUENCIES (default on; sends `disfluencies: false`)
- upload_timeout: ASSEMBLYAI_UPLOAD_TIMEOUT  (seconds allowed to send the audio file; default 1800)
"""

import io
import math
import time
import logging
from typing import Dict, Any, Set, Optional, List

import httpx

from ..base import (
    BaseTranscriptionConnector,
    TranscriptionCapability,
    TranscriptionRequest,
    TranscriptionResponse,
    TranscriptionSegment,
    ConnectorSpecifications,
    PROBE_TIMEOUT_SECONDS,
    UPLOAD_WRITE_TIMEOUT_SECONDS,
    ProbeResult,
    probe_failure,
    upload_timeout,
)
from ..exceptions import TranscriptionError, ConfigurationError, ProviderError
from src.utils.error_body import summarize_error_body
from src.utils.system_settings import parse_bool

from src.utils.error_text import log_failure
logger = logging.getLogger(__name__)


class AssemblyAITranscriptionConnector(BaseTranscriptionConnector):
    """Connector for AssemblyAI's async transcription API with diarization."""

    CAPABILITIES: Set[TranscriptionCapability] = {
        TranscriptionCapability.DIARIZATION,
        TranscriptionCapability.TIMESTAMPS,
        TranscriptionCapability.LANGUAGE_DETECTION,
        TranscriptionCapability.LANGUAGE_SELECTION,
        TranscriptionCapability.SPEAKER_COUNT_CONTROL,  # speaker_options min/max
        TranscriptionCapability.HOTWORDS,               # keyterms_prompt
    }
    PROVIDER_NAME = "assemblyai"
    DISPLAY_NAME = "AssemblyAI"
    DESCRIPTION = "AssemblyAI's asynchronous transcription API, with diarization and key term prompting."
    SUPPORTS_TASK_RESUME = True

    # AssemblyAI's own speech models. The transcription-model that reaches a
    # connector can be resolved from shared settings (env, admin default, tag /
    # folder defaults) that were meant for a DIFFERENT connector (e.g. WhisperX
    # 'large-v3' or OpenAI 'gpt-4o-transcribe-diarize'). Sending one of those to
    # AssemblyAI is a hard error, so we only forward models AssemblyAI knows and
    # otherwise fall back to the account default.
    KNOWN_MODELS = frozenset({
        'assemblyai-stt-3-7', 'universal-3-5-pro', 'universal-3-pro',
        'universal-2', 'universal', 'nano', 'best', 'slam-1',
    })

    # Hotwords go out as `keyterms_prompt` (#794). AssemblyAI takes up to 1,000
    # terms on its current models and 200 on Universal-2. The other known
    # models are older, so they get the lower limit. A request without a model
    # uses the account default, which is assemblyai-stt-3-7 from 8 Dec 2026.
    KEYTERMS_LIMITS = {
        'assemblyai-stt-3-7': 1000,
        'universal-3-5-pro': 1000,
        'universal-3-pro': 1000,
        'slam-1': 1000,
    }
    KEYTERMS_LIMIT_OTHER = 200
    KEYTERMS_LIMIT_DEFAULT = 1000

    # AssemblyAI ingests long files in a single async job (10h / up to 2.2GB on
    # upload), so the app must not chunk for this connector.
    SPECIFICATIONS = ConnectorSpecifications(
        max_file_size_bytes=None,
        max_duration_seconds=None,
        handles_chunking_internally=True,
    )

    def __init__(self, config: Dict[str, Any]):
        self.api_key = (config.get('api_key') or '').strip()
        base = (config.get('base_url') or 'https://api.assemblyai.com').strip()
        self.base_url = base.rstrip('/')
        self.model = (config.get('model') or '').strip()
        # Poll behaviour: AssemblyAI jobs for long meetings take minutes, so the
        # ceiling is generous. Both are overridable via config for tuning/tests.
        self.poll_interval = float(config.get('poll_interval', 3.0))
        self.poll_timeout = float(config.get('poll_timeout', 3600.0))  # 1 hour
        # On: send `disfluencies: false`, so filler words stay out of the
        # transcript on every model (assemblyai-stt-3-7 keeps them by default).
        self.remove_disfluencies = parse_bool(config.get('remove_disfluencies', True))
        # Seconds allowed to send the audio file in one request body (#795).
        self.upload_timeout = _positive_seconds(config.get('upload_timeout'), UPLOAD_WRITE_TIMEOUT_SECONDS)
        super().__init__(config)

    def _validate_config(self) -> None:
        if not self.api_key:
            raise ConfigurationError("api_key is required for the AssemblyAI connector (set TRANSCRIPTION_API_KEY)")

    # -- HTTP helpers -------------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        # AssemblyAI takes the raw key in `authorization`, with NO Bearer prefix.
        return {"authorization": self.api_key}

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, headers=self._headers(),
                            timeout=upload_timeout(self.upload_timeout))

    def _upload(self, client: httpx.Client, audio_bytes: bytes) -> str:
        resp = client.post("/v2/upload", content=audio_bytes,
                            headers={"content-type": "application/octet-stream"})
        if resp.status_code != 200:
            raise ProviderError(f"AssemblyAI upload failed ({resp.status_code}): {summarize_error_body(resp.text, 300)}",
                                provider=self.PROVIDER_NAME, status_code=resp.status_code)
        url = resp.json().get('upload_url')
        if not url:
            raise ProviderError("AssemblyAI upload returned no upload_url", provider=self.PROVIDER_NAME)
        return url

    def _build_payload(self, request: TranscriptionRequest, audio_url: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "audio_url": audio_url,
            "punctuate": True,
            "format_text": True,
        }

        # Language: an explicit code disables auto-detection; otherwise detect.
        lang = (request.language or '').strip().lower()
        if lang and lang not in ('auto', 'any', 'detect'):
            payload["language_code"] = request.language
        else:
            payload["language_detection"] = True

        # Diarization + speaker-count hinting.
        if request.diarize:
            payload["speaker_labels"] = True
            mn, mx = request.min_speakers, request.max_speakers
            if mn and mx and int(mn) == int(mx):
                payload["speakers_expected"] = int(mn)
            else:
                opts = {}
                if mn:
                    opts["min_speakers_expected"] = int(mn)
                if mx:
                    opts["max_speakers_expected"] = int(mx)
                if opts:
                    payload["speaker_options"] = opts

        if self.remove_disfluencies:
            payload["disfluencies"] = False

        # Optional model selection (account default when blank). AssemblyAI
        # deprecated the singular `speech_model` in favour of `speech_models`
        # (an ordered fallback array). Only forward models AssemblyAI recognises;
        # a foreign model name resolved from shared settings is dropped so we
        # fall back to the account default rather than erroring.
        model = self._effective_model(request)
        if model:
            candidates = [m.strip() for m in model.split(',') if m.strip()]
            valid = [m for m in candidates if m.lower() in self.KNOWN_MODELS]
            if valid:
                payload["speech_models"] = valid
            elif candidates:
                logger.info("AssemblyAI: ignoring non-AssemblyAI model(s) %s; using account default", candidates)

        # Hotwords -> keyterms_prompt (comma-separated string to list, in the
        # order they were resolved). assemblyai-stt-3-7 rejects word_boost.
        if request.hotwords:
            terms = [w.strip() for w in request.hotwords.split(',') if w.strip()]
            if terms:
                limit = self._keyterms_limit(payload.get("speech_models"))
                if len(terms) > limit:
                    logger.warning(
                        "AssemblyAI: %d hotwords exceed the limit of %d for this model; "
                        "sending the first %d", len(terms), limit, limit)
                    terms = terms[:limit]
                payload["keyterms_prompt"] = terms

        return payload

    def _keyterms_limit(self, models: Optional[List[str]]) -> int:
        """The most key terms every model in the fallback list accepts."""
        if not models:
            return self.KEYTERMS_LIMIT_DEFAULT
        return min(self.KEYTERMS_LIMITS.get(m.lower(), self.KEYTERMS_LIMIT_OTHER) for m in models)

    def _poll(self, client: httpx.Client, transcript_id: str) -> Dict[str, Any]:
        deadline = time.monotonic() + self.poll_timeout
        while True:
            resp = client.get(f"/v2/transcript/{transcript_id}")
            if resp.status_code != 200:
                raise ProviderError(
                    f"AssemblyAI poll failed ({resp.status_code}): {summarize_error_body(resp.text, 300)}",
                    provider=self.PROVIDER_NAME, status_code=resp.status_code)
            data = resp.json()
            status = data.get('status')
            if status == 'completed':
                return data
            if status == 'error':
                raise TranscriptionError(f"AssemblyAI transcription failed: {data.get('error', 'unknown error')}")
            if time.monotonic() > deadline:
                raise TranscriptionError(
                    f"AssemblyAI transcription timed out after {self.poll_timeout:.0f}s "
                    f"(transcript {transcript_id} still '{status}')")
            time.sleep(self.poll_interval)

    # -- Main entry ---------------------------------------------------------

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResponse:
        try:
            saved_id = (request.provider_task or {}).get('transcript_id')
            if saved_id:
                # A retry of the same job: poll the transcript AssemblyAI
                # already accepted instead of paying for another one.
                logger.info("AssemblyAI: resuming transcript %s", saved_id)
                with self._client() as client:
                    return self._parse_result(self._poll(client, saved_id), self.model)
            audio_bytes = self._read_audio(request)
            with self._client() as client:
                audio_url = self._upload(client, audio_bytes)
                payload = self._build_payload(request, audio_url)
                logger.info(
                    "AssemblyAI: submitting transcript (diarize=%s, lang=%s, models=%s)",
                    request.diarize, payload.get('language_code', 'auto'), payload.get('speech_models', 'default'))
                resp = client.post("/v2/transcript", json=payload,
                                   headers={"content-type": "application/json"})
                if resp.status_code not in (200, 201):
                    raise ProviderError(
                        f"AssemblyAI submit failed ({resp.status_code}): {summarize_error_body(resp.text, 300)}",
                        provider=self.PROVIDER_NAME, status_code=resp.status_code)
                transcript_id = resp.json().get('id')
                if not transcript_id:
                    raise ProviderError("AssemblyAI submit returned no transcript id", provider=self.PROVIDER_NAME)
                if request.save_provider_task:
                    request.save_provider_task({'transcript_id': transcript_id})
                result = self._poll(client, transcript_id)
            return self._parse_result(result, ','.join(payload.get('speech_models') or []))
        except (TranscriptionError, ConfigurationError):
            raise
        except Exception as e:
            log_failure(logger, logging.ERROR, "AssemblyAI transcription failed", e)
            raise TranscriptionError(f"AssemblyAI transcription failed: {e}") from e

    @staticmethod
    def _read_audio(request: TranscriptionRequest) -> bytes:
        f = request.audio_file
        try:
            if hasattr(f, 'seek'):
                f.seek(0)
        except (OSError, io.UnsupportedOperation):
            pass
        data = f.read()
        if not data:
            raise TranscriptionError("AssemblyAI: empty audio file")
        return data

    def _parse_result(self, result: Dict[str, Any], sent_model: str = '') -> TranscriptionResponse:
        text = result.get('text') or ''
        language = result.get('language_code')
        duration = result.get('audio_duration')  # seconds

        utterances = result.get('utterances')
        if utterances:
            segments: List[TranscriptionSegment] = []
            speakers = set()
            text_parts = []
            for u in utterances:
                spk = u.get('speaker') or 'Unknown'
                utext = (u.get('text') or '').strip()
                if not utext:
                    continue
                speakers.add(spk)
                text_parts.append(f"[{spk}]: {utext}")
                segments.append(TranscriptionSegment(
                    text=utext,
                    speaker=spk,
                    start_time=_ms_to_s(u.get('start')),
                    end_time=_ms_to_s(u.get('end')),
                    confidence=u.get('confidence'),
                ))
            logger.info("AssemblyAI: %d utterances, %d speakers", len(segments), len(speakers))
            return TranscriptionResponse(
                text='\n'.join(text_parts) if text_parts else text,
                segments=segments,
                speakers=sorted(speakers),
                language=language,
                duration=duration,
                provider=self.PROVIDER_NAME,
                model=sent_model or 'default',
                raw_response=result,
            )

        # No diarization: plain text.
        return TranscriptionResponse(
            text=text,
            language=language,
            duration=duration,
            provider=self.PROVIDER_NAME,
            model=sent_model or 'default',
            raw_response=result,
        )

    def health_check(self) -> bool:
        return bool(self.api_key)

    def probe(self) -> ProbeResult:
        # The account endpoint authenticates the raw key and returns no model
        # list, so a 200 proves the credentials without transcribing audio.
        try:
            response = httpx.get(
                f'{self.base_url}/v2/account',
                headers={'Authorization': self.api_key},
                timeout=PROBE_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as error:
            return probe_failure(error)
        if response.status_code != 200:
            return ProbeResult(ok=False, status=response.status_code,
                               message=f'HTTP {response.status_code}')
        return ProbeResult(ok=True, models=[], status=200, message='Connected.')

    @classmethod
    def get_config_schema(cls) -> Dict[str, Any]:
        return {
            "type": "object",
            "required": ["api_key"],
            "properties": {
                "api_key": {"type": "string", "writeOnly": True, "description": "AssemblyAI API key"},
                "base_url": {"type": "string", "default": "https://api.assemblyai.com",
                              "description": "API base URL"},
                "model": {"type": "string", "default": "",
                           "description": "Optional speech_model (account default when blank)"},
                "poll_interval": {"type": "number", "default": 3.0,
                                  "description": "Seconds between status polls"},
                "poll_timeout": {"type": "number", "default": 3600.0,
                                 "description": "Polling timeout in seconds"},
                "remove_disfluencies": {"type": "boolean", "default": True,
                                        "description": "Send disfluencies: false (filler words left out)"},
                "upload_timeout": {"type": "number", "default": UPLOAD_WRITE_TIMEOUT_SECONDS,
                                   "description": "Seconds allowed to upload the audio file"},
            },
        }


def _positive_seconds(value: Any, default: float) -> float:
    """A positive number of seconds, else the default."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return default
    return seconds if math.isfinite(seconds) and seconds > 0 else default


def _ms_to_s(ms: Optional[int]) -> Optional[float]:
    """AssemblyAI reports times in milliseconds; the app stores seconds."""
    if ms is None:
        return None
    try:
        return round(ms / 1000.0, 3)
    except (TypeError, ValueError):
        return None
