"""Shared MIME-type helpers.

Single source of truth for the MIME type of a stored media file. The pipeline
already probes every file with ffprobe (``get_codec_info``), so we derive the
MIME from the ACTUAL container + stream contents instead of guessing from the
filename extension. Guessing is wrong for ambiguous containers — most visibly
``.webm``, which src/app.py registers as ``audio/webm`` for in-app audio
recordings, so ``mimetypes.guess_type`` reports audio/webm for EVERY ``.webm``
even one carrying a video stream (which then hides the video player in the UI).

Order of preference:
  1. ffprobe ``format_name`` + ``has_video`` (content truth).
  2. extension-based fallback, only when the probe is unavailable.
"""

import mimetypes
import os


# Types Speakr registers on top of Python's built-in table. src/app.py also
# registers them in the process-wide table, which Flask uses to serve files.
SPEAKR_MEDIA_TYPES = (
    ('audio/mp4', '.m4a'),
    ('audio/aac', '.aac'),
    ('audio/x-m4a', '.m4a'),
    ('audio/webm', '.webm'),
    # WebM audio, as browsers save an audio-only WebM
    ('audio/webm', '.weba'),
    ('audio/flac', '.flac'),
    ('audio/ogg', '.ogg'),
)

# ``mimetypes.guess_type`` also reads the host's /etc/mime.types, so the same
# file name gave different types on different hosts: ``.mkv`` is
# video/x-matroska on one system, video/matroska on another and unknown in the
# Docker image, and ``.ts`` is a Qt translation file wherever the media-types
# package is installed. A ``MimeTypes`` instance built without file names holds
# only Python's built-in table, which is what the Docker image uses, so every
# host gets the image's answer.
_HOST_INDEPENDENT_TYPES = mimetypes.MimeTypes()
for _type, _ext in SPEAKR_MEDIA_TYPES:
    _HOST_INDEPENDENT_TYPES.add_type(_type, _ext)


def guess_media_type(path):
    """The MIME type for ``path``'s extension, the same on every host, or None."""
    return _HOST_INDEPENDENT_TYPES.guess_type(path)[0]


# Extension fallback for files known to carry video, used only when a probe is
# unavailable. Notably '.webm' (registered as audio/webm in src/app.py).
_VIDEO_MIME_BY_EXT = {
    '.webm': 'video/webm',
    '.ogg': 'video/ogg',
    '.ogv': 'video/ogg',
    '.mkv': 'video/x-matroska',
    '.mov': 'video/quicktime',
    '.m4v': 'video/x-m4v',
    '.ts': 'video/mp2t',
    '.mts': 'video/mp2t',
}


def video_mime_for_path(path):
    """Extension-based ``video/*`` MIME for a file known to retain video.

    Fallback used when no probe is available. Prefer :func:`resolve_media_mime`,
    which derives the type from the actual file contents.

    Our explicit map is authoritative: ``mimetypes.guess_type`` reads the host's
    ``/etc/mime.types`` and is NOT consistent across platforms (e.g. ``.m4v``
    resolves to ``video/x-m4v`` on some systems and ``video/mp4`` on others), so
    consulting it first made the result host-dependent. Only fall through to it
    for extensions we don't explicitly know about.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in _VIDEO_MIME_BY_EXT:
        return _VIDEO_MIME_BY_EXT[ext]
    guessed = guess_media_type(path)
    if guessed and guessed.startswith('video/'):
        return guessed
    return 'video/mp4'


def _mime_from_format(format_name, has_video, path=''):
    """Map an ffprobe ``format_name`` (+ ``has_video``) to a MIME type.

    ``format_name`` is a comma-separated list of names the demuxer matched
    (e.g. ``'matroska,webm'``, ``'mov,mp4,m4a,3gp,3g2,mj2'``). Containers that
    can hold either audio or video (webm/matroska, mp4, ogg, asf) pick the
    video or audio MIME from ``has_video``. Returns ``None`` for an
    unrecognised container so the caller can fall back.
    """
    fmt = (format_name or '').lower()
    ext = os.path.splitext(path or '')[1].lower()

    def matches(*names):
        return any(n in fmt for n in names)

    if matches('webm', 'matroska'):
        # One demuxer covers both; the extension disambiguates webm vs mkv.
        if has_video:
            return 'video/x-matroska' if ext == '.mkv' else 'video/webm'
        return 'audio/x-matroska' if ext == '.mkv' else 'audio/webm'
    if matches('mp4', 'mov', 'm4a', '3gp', '3g2', 'mj2'):
        return 'video/mp4' if has_video else 'audio/mp4'
    if matches('ogg'):
        return 'video/ogg' if has_video else 'audio/ogg'
    if matches('asf'):  # Windows Media (wmv / wma)
        return 'video/x-ms-wmv' if has_video else 'audio/x-ms-wma'
    if matches('mp3'):
        return 'audio/mpeg'
    if matches('flac'):
        return 'audio/flac'
    if matches('wav', 'wave'):
        return 'audio/wav'
    if matches('aiff', 'aif'):
        return 'audio/aiff'
    if matches('aac', 'adts'):
        return 'audio/aac'
    if matches('avi'):
        return 'video/x-msvideo'
    if matches('flv'):
        return 'video/x-flv'
    if matches('mpegts', 'mpeg-ts', 'mp2t'):
        return 'video/mp2t'
    return None


def resolve_media_mime(path, codec_info=None, has_video=None, timeout=10):
    """Authoritative MIME for a stored media file, derived from its contents.

    Args:
        path: the stored media file.
        codec_info: a pre-fetched ``get_codec_info`` dict, if the caller has
            one (avoids a second probe).
        has_video: caller's authoritative video flag. Overrides the probe's
            own ``has_video`` when provided (e.g. a retention branch that has
            already decided the file is video). ``None`` = trust the probe.
        timeout: ffprobe timeout when this function does its own probe.

    Falls back to an extension-based guess only when no probe data is
    available (probe failed / ffprobe missing).
    """
    fmt = None
    hv = has_video
    if codec_info:
        fmt = codec_info.get('format_name')
        if hv is None:
            hv = bool(codec_info.get('has_video'))
    if fmt is None:
        try:
            from src.utils.ffprobe import get_codec_info
            info = get_codec_info(path, timeout=timeout)
            if info:
                fmt = info.get('format_name')
                if hv is None:
                    hv = bool(info.get('has_video'))
        except Exception:
            pass

    if fmt:
        m = _mime_from_format(fmt, bool(hv), path)
        if m:
            return m

    # No usable probe data — fall back to the filename.
    if hv:
        return video_mime_for_path(path)
    guessed = guess_media_type(path)
    return guessed or 'application/octet-stream'


def served_media_mime(mime, path=None):
    """Content type for serving a stored recording (#438).

    A stored type once came from the uploaded file's extension, so an audio
    file named ``.html`` was stored as ``text/html`` and opened as a page on
    the app's own origin; rows stored then keep that type. Anything other than
    ``audio/*`` or ``video/*`` is served as ``application/octet-stream``;
    media elements still play it, and a browser never renders it as a
    document. Without a stored type, the type is guessed from ``path`` under
    the same rule.
    """
    if not mime and path:
        mime = guess_media_type(path)
    base = (mime or '').split(';')[0].strip().lower()
    if base.startswith(('audio/', 'video/')):
        return mime
    return 'application/octet-stream'


# Other names of the types resolve_media_mime gives a container. An extension
# whose type is one of these names the same format as the contents.
_MIME_ALIASES = {
    'audio/x-wav': 'audio/wav',
    'audio/wave': 'audio/wav',
    'audio/vnd.wave': 'audio/wav',
    'audio/x-m4a': 'audio/mp4',
    'audio/m4a': 'audio/mp4',
    'audio/opus': 'audio/ogg',
    'audio/x-flac': 'audio/flac',
    'audio/mp3': 'audio/mpeg',
    'audio/x-aiff': 'audio/aiff',
}


def _canonical_mime(mime):
    base = (mime or '').split(';')[0].strip().lower()
    return _MIME_ALIASES.get(base, base)


def stored_media_mime(path, codec_info=None, has_video=None):
    """The type to store for a recording's media file (#759).

    The type of the contents from :func:`resolve_media_mime` (the extension
    only when the probe fails), under the :func:`served_media_mime` floor: an
    MP3 named ``.flac`` is ``audio/mpeg``, an audio-only MP4 ``audio/mp4``.
    When the extension names the same format as the contents, its type is
    kept, so a ``.wav`` stays ``audio/x-wav`` and a ``.m4a`` ``audio/x-m4a``.
    ``codec_info`` must describe ``path`` itself, not a file it was converted
    from; ``has_video=True`` keeps a retained video a video.
    """
    resolved = resolve_media_mime(path, codec_info=codec_info, has_video=has_video)
    if not has_video:
        guessed = guess_media_type(path)
        if guessed and _canonical_mime(guessed) == _canonical_mime(resolved):
            resolved = guessed
    return served_media_mime(resolved)


def stale_media_request(recording):
    """Whether a player continues a stored file that was replaced (#707).

    The players address the audio as <route>?v=<audio_revision>. A range
    request with If-Range under another revision than the current one comes
    from a player that loaded an earlier file. When its If-Range does not
    name the current file, HTTP answers with the whole current file (200, no
    Content-Range), and a media element waiting for bytes of the old file
    stalls on it.
    """
    from flask import request
    version = request.args.get('v')
    return (bool(version) and version != recording.audio_revision
            and request.range is not None and bool(request.headers.get('If-Range')))


def stale_media_response(recording):
    """The 410 for a stale_media_request, with the current revision: the
    player reports an error, and the page loads it again (static/js/modules/
    utils/reload-players.js)."""
    from flask import jsonify
    response = jsonify({'audio_revision': recording.audio_revision})
    response.status_code = 410
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Audio-Revision'] = recording.audio_revision or ''
    return response


def stale_media_redirect_response(recording, download=False):
    """The 410 for a stale_media_request, before a redirect to the object store.

    The object store compares If-Range with its own ETag, so the revision is
    checked before the redirect. None when the request may be redirected: a
    download is never refused for a revision, and a request that does not
    continue an earlier file is not stale. Every audio route with a redirect
    branch uses it (web, public share, API v1; #707, #720).
    """
    if not download and stale_media_request(recording):
        return stale_media_response(recording)
    return None


def recording_media_response(recording, path, mimetype, download=False, download_name=None):
    """A recording's stored audio file from local storage (#707, #720).

    A download is served as an attachment and is never refused for a
    revision. Anything else passes through versioned_media_response: it has
    the X-Audio-Revision header, and a stale_media_request is the 410. A range
    past the end of the file stays the 416 that send_file raises (#703).
    """
    from flask import send_file
    response = send_file(path, mimetype=mimetype, as_attachment=download,
                         download_name=download_name, conditional=True)
    if download:
        if download_name:
            # The header the object-storage redirect sends too: a non-ASCII
            # name as RFC 5987 filename* beside recording-<id><ext> (#755).
            from src.utils.filenames import content_disposition, download_fallback_name
            response.headers['Content-Disposition'] = content_disposition(
                download_name, download_fallback_name(f'recording-{recording.id}', download_name))
        return sandbox_media_response(response)
    return versioned_media_response(response, recording)


def versioned_media_response(response, recording):
    """A served file of a recording's audio, with its revision in
    X-Audio-Revision. A 200 in answer to a stale_media_request (its If-Range
    named an earlier file) becomes the 410; a range of the current file, also
    under an earlier revision, is served."""
    if response.status_code == 200 and stale_media_request(recording):
        response.close()
        return stale_media_response(recording)
    response.headers['X-Audio-Revision'] = recording.audio_revision or ''
    return sandbox_media_response(response)


def sandbox_media_response(response):
    """Mark a media response so that it can never run script (#438)."""
    response.headers['Content-Security-Policy'] = 'sandbox'
    return response
