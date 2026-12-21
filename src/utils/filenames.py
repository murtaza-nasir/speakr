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


# The suffixes a download may end in for each stored type (#762). The first
# is the one given when the name has none of them. A type that one ffprobe
# demuxer reports for several containers accepts their suffixes too, so a
# .mov stored as video/mp4 or an audio .mka stored as audio/webm keeps its
# name.
EXTENSIONS_BY_MIME = {
    'audio/mpeg': ('.mp3', '.mpga'),
    'audio/mp3': ('.mp3', '.mpga'),
    'audio/mp4': ('.m4a', '.mp4', '.m4b'),
    'audio/x-m4a': ('.m4a', '.mp4', '.m4b'),
    'audio/m4a': ('.m4a', '.mp4', '.m4b'),
    'audio/aac': ('.aac',),
    'audio/x-aac': ('.aac',),
    'audio/ogg': ('.ogg', '.oga', '.opus'),
    'audio/opus': ('.opus', '.ogg', '.oga'),
    'audio/flac': ('.flac',),
    'audio/x-flac': ('.flac',),
    'audio/wav': ('.wav',),
    'audio/x-wav': ('.wav',),
    'audio/wave': ('.wav',),
    'audio/vnd.wave': ('.wav',),
    'audio/webm': ('.webm', '.weba', '.mka'),
    'audio/x-matroska': ('.mka', '.webm', '.weba'),
    'audio/x-ms-wma': ('.wma',),
    'audio/aiff': ('.aiff', '.aif', '.aifc'),
    'audio/x-aiff': ('.aiff', '.aif', '.aifc'),
    'audio/3gpp': ('.3gp',),
    'audio/amr': ('.amr',),
    'video/mp4': ('.mp4', '.m4v', '.mov'),
    'video/x-m4v': ('.m4v', '.mp4'),
    'video/quicktime': ('.mov', '.mp4'),
    'video/webm': ('.webm', '.mkv'),
    'video/x-matroska': ('.mkv', '.webm'),
    'video/matroska': ('.mkv', '.webm'),
    'video/ogg': ('.ogv', '.ogg'),
    'video/x-msvideo': ('.avi',),
    'video/x-flv': ('.flv',),
    'video/x-ms-wmv': ('.wmv',),
    'video/mp2t': ('.ts', '.mts'),
    'video/3gpp': ('.3gp',),
}

_MEDIA_EXTENSIONS = {ext for exts in EXTENSIONS_BY_MIME.values() for ext in exts}

# What os.path.splitext finds in "Meeting 3.5 hours" is not an extension.
_EXTENSION = re.compile(r'\.[A-Za-z0-9]{1,5}')


def _is_media_extension(ext):
    if not ext or not _EXTENSION.fullmatch(ext):
        return False
    if ext.lower() in _MEDIA_EXTENSIONS:
        return True
    from src.utils.mime import guess_media_type
    guessed = guess_media_type('x' + ext) or ''
    return guessed.startswith(('audio/', 'video/'))


def download_extension(mime_type, locator, original_filename):
    """The extension of a recording's download, from its stored type (#762).

    Conversion changes the stored file and its type but not
    original_filename, so a FLAC stored as MP3 downloaded as .flac. The
    original's extension is kept as written when the stored type accepts
    it, then the storage key's, then the type's first one. Without a known
    type, the storage key's media extension is used, and .mp3 last.
    """
    base = (mime_type or '').split(';')[0].strip().lower()
    accepted = EXTENSIONS_BY_MIME.get(base)
    original_ext = os.path.splitext(original_filename or '')[1]
    locator_ext = os.path.splitext(locator or '')[1]
    if accepted:
        for ext in (original_ext, locator_ext):
            if ext and ext.lower() in accepted:
                return ext
        return accepted[0]
    if _is_media_extension(locator_ext):
        return locator_ext.lower()
    return '.mp3'


def with_download_extension(name, ext):
    """``name`` ending in ``ext``: its own extension replaced, or ``ext``
    appended when it has none (#762)."""
    stem, old = os.path.splitext(name or '')
    if old == ext:
        return name
    if old and _EXTENSION.fullmatch(old):
        name = stem
    return f'{name}{ext}'


def sanitize_filename(name, *, max_length=None, strip_trailing_dots=False):
    """Remove characters illegal in a file name and collapse whitespace.

    Unlike werkzeug's secure_filename, non-ASCII letters are kept, so a
    recording named in Cyrillic or Japanese keeps its name. With
    ``strip_trailing_dots`` leading and trailing spaces and dots are trimmed;
    ``max_length`` caps the result and trims again after the cut.
    """
    name = _ILLEGAL_IN_NAME.sub('', name or '')
    name = re.sub(r'\s+', ' ', name)
    strip_chars = ' .' if strip_trailing_dots else None
    name = name.strip(strip_chars)
    if max_length is not None and len(name) > max_length:
        name = name[:max_length].strip(strip_chars)
    return name


def clean_download_name(name):
    """``name`` with only what is illegal in a file name removed (#755).

    Unlike werkzeug's secure_filename, non-ASCII letters are kept, so a
    recording named in Cyrillic or Japanese keeps its name on download.
    """
    return sanitize_filename(name)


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
