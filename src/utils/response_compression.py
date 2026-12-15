"""Gzip compression for text responses (HTML, CSS, JavaScript, JSON, SVG).

The response is compressed in an after_request hook so the app-level output is
compressed even without a reverse proxy. Media, fonts and already encoded
responses are left alone. Streaming responses (server-sent events) are never
buffered.
"""

import gzip

from flask import request

# The MIME types whose bodies are worth compressing. ``text/javascript`` is
# what Werkzeug serves .js files as; both spellings are accepted.
COMPRESSIBLE_MIMETYPES = frozenset({
    'text/html',
    'text/css',
    'text/javascript',
    'application/javascript',
    'application/x-javascript',
    'application/json',
    'image/svg+xml',
})

COMPRESS_LEVEL = 6
COMPRESS_MIN_BYTES = 500
VARY_HEADER = 'Accept-Encoding'


def accepts_gzip(header):
    """Whether an Accept-Encoding header allows gzip (q > 0)."""
    if not header:
        return False
    gzip_q = None
    wildcard_q = None
    for part in header.split(','):
        pieces = [piece.strip() for piece in part.split(';')]
        coding = pieces[0].lower() if pieces else ''
        if coding not in ('gzip', 'x-gzip', '*'):
            continue
        quality = 1.0
        for param in pieces[1:]:
            if param.lower().startswith('q='):
                try:
                    quality = float(param[2:])
                except ValueError:
                    quality = 0.0
        if coding == '*':
            wildcard_q = quality if wildcard_q is None else max(wildcard_q, quality)
        else:
            gzip_q = quality if gzip_q is None else max(gzip_q, quality)
    if gzip_q is not None:
        return gzip_q > 0
    return wildcard_q is not None and wildcard_q > 0


def _add_vary(response):
    existing = response.headers.get('Vary')
    if not existing:
        response.headers['Vary'] = VARY_HEADER
        return
    tokens = {token.strip().lower() for token in existing.split(',')}
    if VARY_HEADER.lower() not in tokens:
        response.headers['Vary'] = f'{existing}, {VARY_HEADER}'


def _weak_etag(response):
    etag = response.headers.get('ETag')
    if etag and not etag.startswith('W/'):
        response.headers['ETag'] = f'W/{etag}'


def compress_response(response):
    """Compress a finished response when the client accepts gzip."""
    if response.mimetype not in COMPRESSIBLE_MIMETYPES:
        return response
    _add_vary(response)

    code = response.status_code
    gzip_ok = accepts_gzip(request.headers.get('Accept-Encoding'))
    if code == 304:
        # A 304 must carry the same weak ETag as the gzip representation it
        # validates (send_file would otherwise return its strong file ETag).
        if gzip_ok:
            _weak_etag(response)
        return response
    if (code < 200 or code >= 300 or code in (204, 206)
            or response.headers.get('Content-Encoding')
            or not gzip_ok
            or (response.is_streamed and not response.direct_passthrough)):
        return response

    if response.direct_passthrough:
        # A send_file response: reading it into memory is safe for these
        # text MIME types and closes the wrapped file.
        response.direct_passthrough = False
    body = response.get_data()
    if len(body) < COMPRESS_MIN_BYTES:
        return response

    compressed = gzip.compress(body, compresslevel=COMPRESS_LEVEL, mtime=0)
    response.set_data(compressed)
    response.headers['Content-Encoding'] = 'gzip'
    response.headers.pop('Accept-Ranges', None)
    _weak_etag(response)
    return response


def init_app(app):
    app.after_request(compress_response)
