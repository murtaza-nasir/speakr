"""
OpenASR local server connector.

OpenASR is an open-source, local-first speech-to-text server
that provides an OpenAI-compatible HTTP API at /v1/audio/transcriptions.
https://openasr.org/docs/server/
"""

import logging
import re
import httpx
from typing import Dict, Any, Set

from ..base import effective_asr_timeout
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
from ..exceptions import TranscriptionError, ConfigurationError, ProviderError
from src.utils.error_body import summarize_error_body

from src.utils.error_text import describe_body, log_failure
logger = logging.getLogger(__name__)

# The first OpenASR version with the request field speaker_embedding_policy
EMBEDDING_POLICY_VERSION = (0, 2, 10)


class OpenASRTranscriptionConnector(BaseTranscriptionConnector):
    """Connector for local OpenASR server."""

    CAPABILITIES: Set[TranscriptionCapability] = {
        TranscriptionCapability.DIARIZATION,
        TranscriptionCapability.TIMESTAMPS,
        TranscriptionCapability.LANGUAGE_DETECTION,
        TranscriptionCapability.LANGUAGE_SELECTION,
        TranscriptionCapability.CHUNKING,
        TranscriptionCapability.HOTWORDS,
        TranscriptionCapability.INITIAL_PROMPT,
        # OpenASR's /audio/transcriptions takes an exact `speakers=N` count,
        # not a min/max range (#362).
        TranscriptionCapability.EXACT_SPEAKER_COUNT,
    }
    PROVIDER_NAME = "openasr"
    DISPLAY_NAME = "OpenASR"
    DESCRIPTION = "OpenASR's OpenAI-compatible transcription server, with an exact speaker count."

    SPECIFICATIONS = ConnectorSpecifications(
        max_file_size_bytes=None,
        max_duration_seconds=None,
        handles_chunking_internally=True,
    )

    def __init__(self, config: Dict[str, Any]):
        base_url = config.get('base_url', '').rstrip('/')
        if not base_url.endswith('/v1'):
            base_url = base_url + '/v1'
        self.base_url = base_url
        self.api_key = config.get('api_key', '')
        self.model = config.get('model', '')
        self.default_diarize = config.get('diarize', True)
        # Per-speaker voice embeddings (#380). OpenASR mirrors the WhisperX
        # contract: `return_speaker_embeddings=true` on the request, a
        # `speaker_embeddings` map keyed by speaker label in the verbose_json
        # response. Off by default so servers older than openasr#379, which
        # reject unknown fields, keep working.
        self.return_embeddings = bool(config.get('return_speaker_embeddings', False))
        self._config_timeout = config.get('timeout', 1800)
        super().__init__(config)
        if self.return_embeddings:
            self.CAPABILITIES = self.CAPABILITIES | {TranscriptionCapability.SPEAKER_EMBEDDINGS}

    @property
    def timeout(self):
        """The asr_timeout_seconds setting (saved, else ASR_TIMEOUT in .env),
        else the timeout of the connector's configuration. Read per request."""
        return effective_asr_timeout(self._config_timeout)

    def _validate_config(self) -> None:
        if not self.config.get('base_url'):
            raise ConfigurationError(
                "base_url is required for OpenASR connector. "
                "Set TRANSCRIPTION_BASE_URL environment variable."
            )

    def _headers(self) -> Dict[str, str]:
        return {'Authorization': f'Bearer {self.api_key}'} if self.api_key else {}

    def _health_url(self) -> str:
        root = self.base_url[:-3] if self.base_url.endswith('/v1') else self.base_url
        return f'{root}/health'

    def _takes_embedding_policy(self) -> bool:
        """Whether the field speaker_embedding_policy can be sent (#920).

        Before version 0.2.10 the answer to an unknown field is HTTP 400, so
        the field is sent only when the version in GET /health is 0.2.10 or
        later. The version is read for each recording, because the server can
        be updated in the meantime.
        """
        try:
            with httpx.Client() as client:
                health = client.get(self._health_url(), headers=self._headers(), timeout=PROBE_TIMEOUT_SECONDS)
            version = health.json().get('server_version')
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            log_failure(logger, logging.INFO, "OpenASR version unknown", error)
            return False
        numbers = re.match(r'v?(\d+)\.(\d+)\.(\d+)', str(version))
        return bool(numbers) and tuple(int(n) for n in numbers.groups()) >= EMBEDDING_POLICY_VERSION

    def transcribe(self, request: TranscriptionRequest) -> TranscriptionResponse:
        try:
            effective_model = self._effective_model(request) or self.model
            model = effective_model or 'qwen3-asr-0.6b'
            url = self.base_url + '/audio/transcriptions'

            files = {
                'file': (request.filename, request.audio_file, request.mime_type or 'application/octet-stream'),
                'model': (None, model),
                'response_format': (None, 'verbose_json'),
            }

            should_diarize = request.diarize if request.diarize is not None else self.default_diarize
            if should_diarize:
                files['diarize'] = (None, 'true')
                # Exact speaker count (#362): OpenASR takes `speakers=N`, not a
                # range. The app-wide convention stores a single count as
                # min == max; legacy range defaults resolve to the max, the
                # same rule the FunASR connector uses.
                exact_speakers = request.max_speakers or request.min_speakers
                if exact_speakers:
                    files['speakers'] = (None, str(int(exact_speakers)))
                if self.return_embeddings:
                    files['return_speaker_embeddings'] = (None, 'true')
                    if self._takes_embedding_policy():
                        # Without this field, the request fails when one
                        # speaker has too little clean speech for a voice
                        # embedding (#920).
                        files['speaker_embedding_policy'] = (None, 'best_effort')

            if request.language:
                files['language'] = (None, request.language)

            # Combine initial prompt and hotwords into the OpenAI-compatible
            # 'prompt' field, the same way the openai_whisper connector does —
            # the declared HOTWORDS / INITIAL_PROMPT capabilities are honored
            # through this single parameter.
            prompt_parts = []
            if request.prompt:
                prompt_parts.append(request.prompt)
            if request.hotwords:
                prompt_parts.append(request.hotwords)
            if prompt_parts:
                files['prompt'] = (None, '. '.join(prompt_parts))

            headers = self._headers()

            timeout = httpx.Timeout(
                None, connect=30.0, read=float(self.timeout), write=float(self.timeout)
            )

            logger.info(f"OpenASR transcription: model={model}, diarize={should_diarize}")
            with httpx.Client() as client:
                response = client.post(url, files=files, headers=headers, timeout=timeout)
                response.raise_for_status()
                data = response.json()

            return self._parse_response(data, model, should_diarize)

        except httpx.HTTPStatusError as e:
            try:
                body = e.response.text
            except Exception:
                body = ''
            # Summarised, not copied: the text reaches the log, the failure
            # webhook and email, and the technical details (#593)
            body_excerpt = summarize_error_body(body, 800)
            logger.error(f"OpenASR request failed: {describe_body(e.response.status_code, body)}")
            logger.debug(f"OpenASR request failed: {e.response.status_code} {body_excerpt}")
            raise ProviderError(
                f"OpenASR request failed (status {e.response.status_code}): {body_excerpt}",
                provider=self.PROVIDER_NAME,
                status_code=e.response.status_code,
            ) from e

        except httpx.TimeoutException as e:
            logger.error(f"OpenASR request timed out after {self.timeout}s")
            raise TranscriptionError(f"OpenASR request timed out after {self.timeout}s") from e

        except Exception as e:
            error_msg = str(e)
            log_failure(logger, logging.ERROR, "OpenASR transcription failed", e)
            raise TranscriptionError(f"OpenASR transcription failed: {error_msg}") from e

    def _parse_response(self, data: Dict[str, Any], model: str, diarize: bool) -> TranscriptionResponse:
        segments = []
        speakers = set()
        full_text = data.get('text', '')

        for seg in data.get('segments') or []:
            text = seg.get('text', '').strip()
            if diarize:
                speaker = seg.get('speaker')
                if speaker:
                    speakers.add(speaker)
            else:
                speaker = None
            segments.append(TranscriptionSegment(
                text=text,
                speaker=speaker,
                start_time=seg.get('start'),
                end_time=seg.get('end'),
            ))

        # Natural sort so SPEAKER_2 orders before SPEAKER_10.
        def _speaker_key(name):
            head, _, tail = name.rpartition('_')
            return (head, int(tail)) if tail.isdigit() else (name, -1)

        # Only meaningful alongside diarization; a server that did not
        # diarize has no speaker labels for the map to key on.
        speaker_embeddings = data.get('speaker_embeddings') if diarize else None
        if speaker_embeddings:
            logger.info(f"Received speaker embeddings for speakers: {sorted(speaker_embeddings)}")
        omitted = data.get('speaker_embeddings_omitted')
        if diarize and omitted:
            logger.info(f"No speaker embeddings for speakers: {sorted(omitted)}")

        return TranscriptionResponse(
            text=full_text,
            segments=segments or None,
            speakers=sorted(speakers, key=_speaker_key) if speakers else None,
            speaker_embeddings=speaker_embeddings or None,
            language=data.get('language'),
            provider=self.PROVIDER_NAME,
            model=model,
            raw_response=data,
        )

    def probe(self) -> ProbeResult:
        headers = self._headers()
        try:
            response = httpx.get(
                f'{self.base_url}/models',
                headers=headers,
                timeout=PROBE_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as error:
            return probe_failure(error)
        if response.status_code == 200:
            return probe_result_from_response(response)
        try:
            health = httpx.get(self._health_url(), headers=headers, timeout=PROBE_TIMEOUT_SECONDS)
        except httpx.HTTPError as error:
            return probe_failure(error)
        if health.status_code < 400:
            return ProbeResult(ok=True, models=[], status=health.status_code, message='Connected.')
        return ProbeResult(ok=False, status=health.status_code, message=f'HTTP {health.status_code}')

    @classmethod
    def get_config_schema(cls) -> Dict[str, Any]:
        return {
            "type": "object",
            "required": ["base_url"],
            "properties": {
                "base_url": {
                    "type": "string",
                    "description": "OpenASR server URL (e.g. http://127.0.0.1:8080)"
                },
                "api_key": {
                    "type": "string",
                    "writeOnly": True,
                    "default": "",
                    "description": "API key (optional for loopback)"
                },
                "model": {
                    "type": "string",
                    "default": "",
                    "description": "Model name (e.g. qwen3-asr-0.6b)"
                },
                "diarize": {
                    "type": "boolean",
                    "default": True,
                    "description": "Enable speaker diarization"
                },
                "timeout": {
                    "type": "integer",
                    "default": 1800,
                    "description": "Timeout in seconds"
                },
                "return_speaker_embeddings": {
                    "type": "boolean",
                    "default": False,
                    "description": "Request speaker embeddings (OpenASR >= #379)"
                },
            },
        }
