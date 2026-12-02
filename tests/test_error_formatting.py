"""sanitize_error_message: the error text stored on a failed recording (#606).

And the size-limit card of a 413 from the transcription service (#753).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.error_formatting import (  # noqa: E402
    ERROR_MESSAGE_MAX_CHARS,
    format_error_for_user,
    sanitize_error_message,
)


def test_sanitize_error_message_redacts_and_caps():
    msg = sanitize_error_message("failed at /tmp/secret/file.mp3   with   spaces")
    assert msg == "failed at /tmp/<path> with spaces"
    long = sanitize_error_message("x" * 1000)
    assert len(long) == ERROR_MESSAGE_MAX_CHARS and long.endswith('…')


def test_sanitize_error_message_empty_and_max_length():
    assert sanitize_error_message("") == ""
    assert sanitize_error_message(None) is None
    exact = "y" * ERROR_MESSAGE_MAX_CHARS
    assert sanitize_error_message(exact) == exact


def test_sanitize_error_message_keeps_other_paths():
    assert sanitize_error_message("see /data/uploads/a/b.wav and /home/x") == "see /data/uploads/<path> and /home/x"


# The guidance of the size-limit card (#753). A file Speakr stores as it
# arrived is not something the user can compress, and the chunking toggle is an
# environment variable, not a switch on the settings page, so the card names the
# service's size limit rather than telling the user to compress and enable it.

def test_size_limit_guidance_does_not_suggest_compressing_an_already_compressed_file():
    result = format_error_for_user(
        "ASR request failed with status 413: File too large (109.9MB). Maximum allowed: 100MB."
    )
    assert result['type'] == 'size_limit'
    assert 'compress' not in result['guidance'].lower()
    assert 'limit' in result['guidance'].lower()


def test_size_limit_card_matches_a_413_without_a_limit_number():
    # The connector stores exactly this when the service's 413 body is empty
    # (src/services/transcription/connectors/asr_endpoint.py).
    result = format_error_for_user("ASR request failed with status 413")
    assert result['type'] == 'size_limit'
    assert 'compress' not in result['guidance'].lower()
    assert 'limit' in result['guidance'].lower()


def test_size_limit_guidance_says_what_chunking_costs():
    guidance = format_error_for_user("File too large (50MB). Maximum allowed: 20MB.")['guidance']
    lower = guidance.lower()
    assert 'chunk' in lower
    # Chunking is several requests in one job, with its own retry budget.
    assert 'retry' in lower
    assert 'speaker' in lower


def test_unsupported_format_keeps_its_own_card():
    result = format_error_for_user("Unsupported format: the audio could not be decoded")
    assert result['type'] == 'format'
