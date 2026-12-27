"""The ETag answers of the recording lists and details.

The tags are computed in src/services/recording_changes.py. The request
values are read here, and the headers or the empty 304 are set here, for the
web app and API v1 alike.
"""

from flask import make_response, request
from flask_login import current_user

from src.services.recording_changes import API_CACHE_CONTROL, detail_etag, list_etag


def _answer(response, etag, matched, cache_control):
    if matched:
        response = make_response('', 304)
    response.headers['ETag'] = etag
    response.headers['Cache-Control'] = cache_control
    return response


def list_etag_response(response, total, cache_control=API_CACHE_CONTROL):
    """A page of recordings with its ETag, or 304 for a tag the client has."""
    params = '&'.join(f'{key}={value}' for key, value in sorted(request.args.items(multi=True)))
    etag, matched = list_etag(getattr(current_user, 'id', None), params, total,
                              response.get_data(), request.headers.get('If-None-Match'))
    return _answer(response, etag, matched, cache_control)


def detail_etag_response(response, prefix, recording_id, recording, cache_control=API_CACHE_CONTROL):
    """The answer of a GET on one recording with its ETag, or 304."""
    etag, matched = detail_etag(prefix, recording_id, recording, response.get_data(),
                                request.headers.get('If-None-Match'))
    return _answer(response, etag, matched, cache_control)
