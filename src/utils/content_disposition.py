"""Content-Disposition values for file downloads (RFC 6266 / RFC 5987)."""

import os
import re
from urllib.parse import quote

# Characters that are illegal in a filename on Windows, plus control
# characters: the same set the transcript download drops (recordings.py).
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_AUDIO_EXTENSION = re.compile(r'\.[0-9A-Za-z]{1,10}')


def clean_download_name(name):
    """Drop what is illegal in a filename and keep the rest, non-ASCII included.

    Path-safety only, not a header encoder: ``secure_filename`` would also drop
    every non-ASCII character, which is how an uploaded ``Запись-стерео.mp3``
    became ``-.mp3`` in an API v1 download (#755).
    """
    cleaned = _ILLEGAL_FILENAME_CHARS.sub('', name or '')
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned.strip('. ')


def download_names(original_filename, recording_id, default_extension='.mp3'):
    """The name a recording's audio downloads under, and its ASCII fallback.

    The name is the original one, minus the characters illegal in a filename.
    A name with nothing left, or no extension at all (``secure_filename`` used
    to return a bare ``mp3`` for ``Запись.mp3`` #755), is replaced by
    ``recording-<id><extension>``, which is also the fallback for clients that
    ignore ``filename*``.
    """
    original = original_filename or ''
    extension = os.path.splitext(original)[1]
    if not _AUDIO_EXTENSION.fullmatch(extension):
        extension = default_extension
    fallback = f'recording-{recording_id}{extension}'
    name = clean_download_name(original)
    if not name or not os.path.splitext(name)[1]:
        name = fallback
    return name, fallback


def _escape_quoted(value):
    return value.replace('\\', '\\\\').replace('"', '\\"')


def content_disposition(filename, fallback_filename):
    """An attachment header that carries `filename`, with an ASCII fallback.

    `fallback_filename` is always sent as a plain ``filename=`` parameter. When
    `filename` is not ASCII it also rides in an RFC 5987 ``filename*``
    parameter, percent-encoded UTF-8, so the original name survives to clients
    that understand it (#755). The same construction as the transcript and
    notes downloads.
    """
    try:
        filename.encode('ascii')
    except UnicodeEncodeError:
        return (f'attachment; filename="{_escape_quoted(fallback_filename)}"; '
                + "filename*=UTF-8''" + quote(filename, safe=''))
    return f'attachment; filename="{_escape_quoted(filename)}"'
