"""
User-friendly error formatting utility.

Transforms technical error messages into user-friendly explanations with
actionable guidance. Works for both known error patterns and unknown errors.
"""

import re
import json
from typing import Dict, Optional

# Prefixes of stored transcription text that is a failure, not content. Shared
# by the SQL "needs transcription" predicate and is_transcription_error, so the
# database path and the in-process path cannot disagree about what an error
# transcript is. ERROR_JSON: is the structured form written by
# format_error_for_storage; the rest are the legacy plain-text forms.
TRANSCRIPTION_ERROR_PREFIXES = (
    'ERROR_JSON:',
    'Transcription failed:',
    'Processing failed:',
    'ASR processing failed:',
    'Audio extraction failed:',
    'Upload/Processing failed:',
)


# Maximum length for user-visible error_message text. The Recording.error_message
# column is TEXT (unbounded) but the UI shows the value verbatim; capping avoids
# scrolling-banner text from a runaway ffmpeg traceback or pathological provider
# message. The full error continues to be logged at error level.
ERROR_MESSAGE_MAX_CHARS = 500


def sanitize_error_message(text):
    """Trim and redact a raw exception string before persisting on a
    Recording so it stays useful but doesn't leak deployment paths or
    fill the UI with a giant traceback.

    - Replaces absolute paths under common storage roots with ``<path>``
      so the operator's directory layout doesn't reach end-users.
    - Collapses runs of whitespace to keep the message single-paragraph.
    - Hard-caps the length at ERROR_MESSAGE_MAX_CHARS.
    """
    if not text:
        return text
    s = str(text)
    # Redact paths under common upload / temp roots.
    s = re.sub(r'(/data/uploads|/data/exports|/data/instance|/tmp|/var/tmp)/\S+', r'\1/<path>', s)
    # Collapse all whitespace runs.
    s = re.sub(r'\s+', ' ', s).strip()
    if len(s) > ERROR_MESSAGE_MAX_CHARS:
        s = s[: ERROR_MESSAGE_MAX_CHARS - 1].rstrip() + '…'
    return s


def _code(status):
    """A status code as a separate token ("status 401", "(429)"), never inside
    an id or a longer number: "401" in a Ray actor id labelled a WhisperX
    out-of-memory traceback as an authentication error."""
    return rf'(?<![\w.-]){status}(?![\w-]|\.\w)'


# Known error patterns with user-friendly messages
ERROR_PATTERNS = [
    # Explicit no-speech responses from transcription services. The code is
    # anchored so that Whisper's no_speech_prob field does not match. Keep this
    # list in step with parseUnformattedError in static/js/app.modular.js.
    {
        'patterns': [
            r'\bno_speech\b',
            r'no (?:recognized |recognised |usable )?speech (?:was )?detected',
            r'asr_response_have_no_words',
        ],
        'title': 'No speech detected',
        'message': 'No recognizable speech was found in this recording.',
        'guidance': 'Check that the microphone is not muted, the correct input device was selected, and the audio volume is adequate, then record or upload the audio again.',
        'icon': 'fa-microphone-slash',
        'type': 'no_speech'
    },
    # File size errors. A bare 413 is included because the connector stores
    # "ASR request failed with status 413" when the service's body is empty
    # (src/services/transcription/connectors/asr_endpoint.py), and the client
    # already matches a bare 413 in parseUnformattedError. Keep this list in
    # step with that list (tests/test_error_status_codes.py).
    {
        'patterns': [
            r'maximum content size limit.*exceeded',
            r'file.*too large',
            _code(413) + r'.*exceeded',
            _code(413),
            r'payload too large',
        ],
        'title': 'File Too Large',
        'message': 'The audio file exceeds the maximum size allowed by the transcription service.',
        # Speakr stores a supported MP3 as it arrived and does not re-encode it,
        # so a file that is already lossy at a low bitrate cannot usefully be
        # "compressed". The levers that exist are the service's own cap and, where
        # the deployment supports it, chunking, which is not a free toggle: it
        # turns one upload into several sequential requests in the same job.
        'guidance': (
            "Raise the transcription service's size limit, or re-encode the audio at a "
            "lower bitrate and accept the quality loss. Enabling chunking helps where the "
            "deployment supports it: it splits the file into several sequential "
            "transcription requests inside the same job, each with its own retry budget, "
            "then merges the speakers of every chunk into one list."
        ),
        'icon': 'fa-file-audio',
        'type': 'size_limit'
    },
    # Timeout errors
    {
        'patterns': [
            r'timed?\s*out',
            r'timeout',
            r'deadline exceeded',
            r'request took too long',
        ],
        'title': 'Processing Timeout',
        'message': 'The transcription took too long to complete.',
        'guidance': 'This can happen with very long recordings. Try splitting the audio into smaller parts, or increase the timeout setting if available.',
        'icon': 'fa-clock',
        'type': 'timeout'
    },
    # Authentication errors
    {
        'patterns': [
            _code(401) + r'.*unauthorized',
            r'invalid.*api.*key',
            r'authentication.*failed',
            r'api key.*invalid',
            r'incorrect api key',
        ],
        'title': 'Authentication Error',
        'message': 'The transcription service rejected the API credentials.',
        'guidance': 'Please check that your API key is correct and has not expired. Contact your administrator if the problem persists.',
        'icon': 'fa-key',
        'type': 'auth'
    },
    # Rate limit errors
    {
        'patterns': [
            r'rate.*limit',
            r'too many requests',
            _code(429),
            r'quota.*exceeded',
        ],
        'title': 'Rate Limit Exceeded',
        'message': 'Too many requests were sent to the transcription service.',
        'guidance': 'Please wait a few minutes before trying again. The system will automatically retry failed jobs.',
        'icon': 'fa-hourglass-half',
        'type': 'rate_limit'
    },
    # Connection errors
    {
        'patterns': [
            r'connection.*refused',
            r'connection.*reset',
            r'could not connect',
            r'network.*unreachable',
            r'name.*resolution.*failed',
            r'dns.*failed',
        ],
        'title': 'Connection Error',
        'message': 'Could not connect to the transcription service.',
        'guidance': 'Please check your internet connection and ensure the transcription service is available. If using a self-hosted service, verify it is running.',
        'icon': 'fa-wifi',
        'type': 'connection'
    },
    # Service unavailable
    {
        'patterns': [
            _code(503) + r'.*service unavailable',
            _code(502) + r'.*bad gateway',
            _code(500) + r'.*internal server error',
            r'service.*unavailable',
            r'server.*error',
        ],
        'title': 'Service Unavailable',
        'message': 'The transcription service is temporarily unavailable.',
        'guidance': 'This is usually temporary. Please try again in a few minutes.',
        'icon': 'fa-server',
        'type': 'service_error'
    },
    # Invalid audio format
    {
        'patterns': [
            r'invalid.*file.*format',
            r'unsupported.*format',
            r'could not.*decode',
            r'audio.*corrupt',
            r'not.*valid.*audio',
            # FFmpeg's wording for a file it cannot open
            r'invalid data found when processing input',
        ],
        'title': 'Invalid Audio Format',
        'message': 'The audio file format is not supported or the file may be corrupted.',
        'guidance': 'Try converting the audio to MP3 or WAV format before uploading. If the file plays correctly on your device, try re-exporting it.',
        'icon': 'fa-file-audio',
        'type': 'format'
    },
    # Insufficient funds/billing
    {
        'patterns': [
            r'insufficient.*funds',
            r'billing.*issue',
            r'payment.*required',
            r'account.*suspended',
        ],
        'title': 'Billing Issue',
        'message': 'There is a billing issue with the transcription service account.',
        'guidance': 'Please check your account status and payment information with the transcription service provider.',
        'icon': 'fa-credit-card',
        'type': 'billing'
    },
    # Model not found
    {
        'patterns': [
            r'model.*not.*found',
            r'invalid.*model',
            r'model.*does not exist',
        ],
        'title': 'Model Not Available',
        'message': 'The requested transcription model is not available.',
        'guidance': 'Please check the model name in your settings. The model may have been deprecated or renamed.',
        'icon': 'fa-microchip',
        'type': 'model'
    },
    # Audio extraction failed
    {
        'patterns': [
            r'audio.*extraction.*failed',
            r'could not.*extract.*audio',
            r'ffmpeg.*failed',
            r'no audio.*stream',
        ],
        'title': 'Audio Extraction Failed',
        'message': 'Could not extract audio from the uploaded file.',
        'guidance': 'The file may be corrupted or in an unsupported format. Try converting it to a standard audio format (MP3, WAV) before uploading.',
        'icon': 'fa-file-video',
        'type': 'extraction'
    },
]


def extract_error_details(error_text: str) -> Dict:
    """
    Extract structured error details from raw error text.
    Attempts to parse JSON error responses from APIs.
    """
    details = {
        'raw': error_text,
        'code': None,
        'message': None,
        'type': None,
    }

    # Try to extract error code
    code_match = re.search(r'(?:error\s*code|status)[:\s]*(\d{3})', error_text, re.IGNORECASE)
    if code_match:
        details['code'] = code_match.group(1)

    # Try to parse JSON error structure
    json_match = re.search(r'\{[^{}]*["\']error["\'][^{}]*\}', error_text)
    if json_match:
        try:
            # Clean up the JSON-like string
            json_str = json_match.group(0).replace("'", '"')
            error_obj = json.loads(json_str)
            if 'error' in error_obj:
                err = error_obj['error']
                if isinstance(err, dict):
                    details['message'] = err.get('message')
                    details['type'] = err.get('type')
                    details['code'] = details['code'] or err.get('code')
        except (json.JSONDecodeError, KeyError):
            pass

    # Try to extract message from common patterns
    if not details['message']:
        msg_match = re.search(r"['\"]message['\"]\s*:\s*['\"]([^'\"]+)['\"]", error_text)
        if msg_match:
            details['message'] = msg_match.group(1)

    return details


# ANSI terminal colour codes some ASR runtimes (e.g. Ray/faster-whisper) inject
# into error bodies. Matches both real ESC sequences and the literal ``[..m``
# form that survives JSON encoding and would otherwise render as garbage in the UI.
_ANSI_RE = re.compile(r'(?:\x1b|\\x1b|\\u001b)\[[0-9;]*m')


def _strip_ansi(text: str) -> str:
    """Remove ANSI colour codes from an error string (see _ANSI_RE)."""
    if not text:
        return text
    return _ANSI_RE.sub('', text)


def format_error_for_user(error_text: str) -> Dict:
    """
    Transform a technical error message into a user-friendly format.

    Returns:
        Dict with keys:
        - title: Short, user-friendly title
        - message: Plain language explanation
        - guidance: Actionable suggestion
        - icon: FontAwesome icon class
        - type: Error category
        - technical: Original error (for advanced users/debugging)
        - is_known: Whether this matched a known pattern
    """
    if not error_text:
        return {
            'title': 'Unknown Error',
            'message': 'An unexpected error occurred.',
            'guidance': 'Please try again. If the problem persists, contact support.',
            'icon': 'fa-exclamation-triangle',
            'type': 'unknown',
            'technical': '',
            'is_known': False
        }

    # Strip terminal colour codes before anything else so pattern matching, the
    # user-facing message, and the technical detail are all free of ANSI noise.
    error_text = _strip_ansi(error_text)
    error_lower = error_text.lower()

    # Check against known patterns
    for pattern_info in ERROR_PATTERNS:
        for pattern in pattern_info['patterns']:
            if re.search(pattern, error_lower):
                return {
                    'title': pattern_info['title'],
                    'message': pattern_info['message'],
                    'guidance': pattern_info['guidance'],
                    'icon': pattern_info['icon'],
                    'type': pattern_info['type'],
                    'technical': error_text,
                    'is_known': True
                }

    # Unknown error - try to make it more readable
    details = extract_error_details(error_text)

    # Clean up the error message for display
    clean_message = details['message'] or error_text

    # Remove common prefixes
    for prefix in ['Transcription failed:', 'Processing failed:', 'Error:', 'Exception:']:
        if clean_message.startswith(prefix):
            clean_message = clean_message[len(prefix):].strip()

    # Truncate very long messages
    if len(clean_message) > 200:
        clean_message = clean_message[:200] + '...'

    # Generate a reasonable title/message based on error code
    title = 'Processing Error'
    message = clean_message
    guidance = 'If this error persists, try reprocessing the recording or contact support for assistance.'
    icon = 'fa-exclamation-circle'
    error_type = 'unknown'
    if details['code']:
        code = details['code']
        if code.startswith('4'):
            title = 'Request Error'
        elif code.startswith('5'):
            # A 5xx from the transcription service usually carries an internal
            # traceback that means nothing to a user. Replace it with a plain
            # explanation; the raw text stays available under "technical".
            title = 'Transcription Service Error'
            message = 'The transcription service could not process this recording.'
            guidance = (
                'This is often temporary — try reprocessing. If it keeps failing, the '
                'recording may contain little or no speech, or the transcription service '
                'may need attention.'
            )
            icon = 'fa-server'
            error_type = 'service_error'

    return {
        'title': title,
        'message': message,
        'guidance': guidance,
        'icon': icon,
        'type': error_type,
        'technical': error_text,
        'is_known': False
    }


def truncate_middle(text: str, limit: int, tail_share: float = 0.6) -> str:
    """Cut `text` to at most `limit` characters, keeping both ends.

    A traceback says why it failed on its last line, so a cut that keeps
    only the start loses the one line worth reading. Most of the budget
    goes to the end (`tail_share`); the rest keeps the first lines, which
    name the request that failed.
    """
    if len(text) <= limit:
        return text
    marker = ' … '
    budget = max(limit - len(marker), 0)
    tail = int(budget * tail_share)
    head = budget - tail
    return text[:head] + marker + text[len(text) - tail:]


def format_error_for_storage(error_text: str) -> str:
    """
    Format an error message for storage in the database.
    Returns a JSON string that can be parsed by the frontend for nice display.

    The format is: ERROR_JSON:{"title": "...", "message": "...", ...}

    This allows the frontend to detect formatted errors and display them nicely,
    while still being human-readable if viewed raw.
    """
    formatted = format_error_for_user(error_text)

    # Create a compact JSON representation
    error_data = {
        't': formatted['title'],
        'm': formatted['message'],
        'g': formatted['guidance'],
        'i': formatted['icon'],
        'y': formatted['type'],
        'k': formatted['is_known'],
    }

    # Always include the raw technical detail when present, so the UI's
    # "Technical details" panel has something to show even for unknown errors
    # where the user-facing message is the same as the raw text.
    if formatted['technical']:
        # Limit technical detail length, keeping the end: that is where a
        # traceback names the exception.
        error_data['d'] = truncate_middle(formatted['technical'], 500)

    try:
        json_str = json.dumps(error_data, ensure_ascii=False)
        return f"ERROR_JSON:{json_str}"
    except (TypeError, ValueError):
        # Fallback to plain text if JSON encoding fails
        return f"{formatted['title']}: {formatted['message']}"


def parse_stored_error(stored_text: str) -> Optional[Dict]:
    """
    Parse a stored error message. Returns the formatted error dict if it's
    a JSON-formatted error, or None if it's plain text.
    """
    if not stored_text or not stored_text.startswith('ERROR_JSON:'):
        return None

    try:
        json_str = stored_text[11:]  # Remove 'ERROR_JSON:' prefix
        data = json.loads(json_str)
        return {
            'title': data.get('t', 'Error'),
            'message': data.get('m', 'An error occurred'),
            'guidance': data.get('g', ''),
            'icon': data.get('i', 'fa-exclamation-circle'),
            'type': data.get('y', 'unknown'),
            'is_known': data.get('k', False),
            'technical': data.get('d', ''),
        }
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def is_transcription_error(transcription_text: str) -> bool:
    """
    Check if the transcription text is actually an error message.

    Returns True if the text is an error message (not valid transcription content).
    This should be used to prevent operations like summarization or chat on failed recordings.
    """
    if not transcription_text:
        return False
    return transcription_text.startswith(TRANSCRIPTION_ERROR_PREFIXES)
