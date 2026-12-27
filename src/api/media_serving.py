"""HTTP serving of a recording's stored audio (#707, #720).

The stale-revision decision is pure domain data in
src/utils/mime.py:stale_media_request; this adapter reads the request
values it needs and builds the media responses (410, redirect guard,
send_file with its 416s, sandbox header) for the web, public share and
API v1 audio routes.
"""

from flask import jsonify, request, send_file

from src.utils.mime import stale_media_request


def _stale(recording):
    return stale_media_request(recording, version=request.args.get('v'),
                               has_range=request.range is not None,
                               if_range=request.headers.get('If-Range'))


def stale_media_response(recording):
    """The 410 for _stale(recording), with the current revision: the
    player reports an error, and the page loads it again (static/js/modules/
    utils/reload-players.js)."""
    response = jsonify({'audio_revision': recording.audio_revision})
    response.status_code = 410
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Audio-Revision'] = recording.audio_revision or ''
    return response


def stale_media_redirect_response(recording, download=False):
    """The 410 for _stale(recording), before a redirect to the object store.

    The object store compares If-Range with its own ETag, so the revision is
    checked before the redirect. None when the request may be redirected: a
    download is never refused for a revision, and a request that does not
    continue an earlier file is not stale. Every audio route with a redirect
    branch uses it (web, public share, API v1; #707, #720).
    """
    if not download and _stale(recording):
        return stale_media_response(recording)
    return None


def recording_media_response(recording, path, mimetype, download=False, download_name=None):
    """A recording's stored audio file from local storage (#707, #720).

    A download is served as an attachment and is never refused for a
    revision. Anything else passes through versioned_media_response: it has
    the X-Audio-Revision header, and _stale(recording) is the 410. A range
    past the end of the file stays the 416 that send_file raises (#703).
    """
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
    X-Audio-Revision. A 200 in answer to _stale(recording) (its If-Range
    named an earlier file) becomes the 410; a range of the current file, also
    under an earlier revision, is served."""
    if response.status_code == 200 and _stale(recording):
        response.close()
        return stale_media_response(recording)
    response.headers['X-Audio-Revision'] = recording.audio_revision or ''
    return sandbox_media_response(response)


def sandbox_media_response(response):
    """Mark a media response so that it can never run script (#438)."""
    response.headers['Content-Security-Policy'] = 'sandbox'
    return response
