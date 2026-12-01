"""Length of stored file names (#430).

A file system allows 255 bytes in one name. Speakr adds a timestamp and an id
to an uploaded file's name when it stores the file, so a name of 208 or more
characters failed with a 500. The stored name is shortened; the original
name is kept in Recording.original_filename for display.
"""

import os
import re
from urllib.parse import quote

MAX_NAME_BYTES = 150

# Characters no file system or Content-Disposition header should get from a
# download name: path separators, the Windows reserved set, quotes and
# control characters (CR and LF among them).
_ILLEGAL_IN_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def shorten_filename(name, max_bytes=MAX_NAME_BYTES):
    """``name`` cut to ``max_bytes`` of UTF-8, keeping its extension."""
    if len(name.encode('utf-8')) <= max_bytes:
        return name
    stem, ext = os.path.splitext(name)
    if len(ext.encode('utf-8')) > 20:
        ext = ''
    budget = max_bytes - len(ext.encode('utf-8'))
    stem = stem.encode('utf-8')[:budget].decode('utf-8', 'ignore')
    return stem + ext


def clean_download_name(name):
    """``name`` with only what is illegal in a file name removed (#755).

    Unlike werkzeug's secure_filename, non-ASCII letters are kept, so a
    recording named in Cyrillic or Japanese keeps its name on download.
    """
    name = _ILLEGAL_IN_NAME.sub('', name or '')
    return re.sub(r'\s+', ' ', name).strip()


def download_fallback_name(stem, name):
    """An ASCII name for old clients: ``stem`` with the extension of ``name``."""
    ext = os.path.splitext(name or '')[1]
    if not ext.isascii() or _ILLEGAL_IN_NAME.search(ext):
        ext = ''
    return f'{stem}{ext}'


def content_disposition(filename, fallback):
    """An attachment Content-Disposition for ``filename`` (#755).

    An ASCII name is sent as filename="..."; any other name as the ASCII
    ``fallback`` plus the RFC 5987 filename* parameter with the real name.
    """
    name = clean_download_name(filename) or fallback
    if name.isascii():
        return f'attachment; filename="{name}"'
    return f'attachment; filename="{fallback}"; ' + "filename*=UTF-8''" + quote(name, safe='')
