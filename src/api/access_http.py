"""HTTP rendering of recording access refusals.

authorized() in src/services/recording_access.py answers with domain data
(an AccessRefusal: api_error key and status); this adapter turns it into
the (response, status) tuple every route already returns.
"""

from flask import jsonify

from src.services.recording_access import authorized
from src.utils.localization import api_error


def refusal_response(refusal):
    """The route answer for an AccessRefusal."""
    return jsonify(api_error(refusal.key)), refusal.status


def authorized_response(*args, **kwargs):
    """authorized() with the refusal rendered as the route answer."""
    recording, refusal = authorized(*args, **kwargs)
    if refusal is None:
        return recording, None
    return None, refusal_response(refusal)
