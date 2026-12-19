"""sanitize_error_message: the error text stored on a failed recording (#606)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.error_formatting import ERROR_MESSAGE_MAX_CHARS, format_error_for_user, sanitize_error_message  # noqa: E402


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


# #753: a 413 names the service limit and the real chunking settings, and does
# not ask the user to compress a file that is already compressed.
@pytest.mark.parametrize("text", [
    "ASR request failed with status 413: File too large (109.9MB). Maximum allowed: 100MB.",
    "ASR request failed with status 413",
])
def test_size_limit_guidance_names_the_service_limit_and_the_chunking_settings(text):
    result = format_error_for_user(text)
    assert result["type"] == "size_limit"
    guidance = result["guidance"]
    assert "compress" not in guidance.lower()
    assert "limit" in guidance.lower()
    assert "lower bitrate" in guidance.lower()
    assert "sequential" in guidance.lower() and "retry budget" in guidance.lower()
    assert "ASR_ENABLE_CHUNKING" in guidance and "ASR_MAX_DURATION_SECONDS" in guidance


def test_unsupported_format_keeps_its_own_card():
    assert format_error_for_user("Unsupported format: the audio could not be decoded")["type"] == "format"
