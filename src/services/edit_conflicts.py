"""An edit in the browser does not replace a newer text unnoticed.

An editor sends the whole text, so a page that was opened earlier can replace
a text that was edited, transcribed or summarized again since. A recording
sent to the page therefore has the version of each text (`text_versions`), and
an edit names the version it started from (`base_versions`). When another
version is stored, the edit is refused with a 409 and the user is asked.

A user who saves over the newer text sends its version as `over:<version>`.
The version history then keeps that text, also within one editing session.

A request without `base_versions` is saved as it always was.
"""

import hashlib

from flask import g, has_request_context, jsonify

from src.utils.localization import api_error

FIELDS = ('transcription', 'transcription_translation', 'summary', 'notes')


OVER = 'over:'


def saved_over(field):
    """Whether the user of this request chose to replace a newer text."""
    return has_request_context() and field in g.get('saved_over', ())


def version_of(text):
    """A short name of this exact text; no text and an empty text are the same."""
    return hashlib.sha256((text or '').encode('utf-8', 'surrogatepass')).hexdigest()[:16]


def versions_of(texts):
    """{field: version} for the page, from the texts it is sent."""
    return {field: version_of(texts.get(field)) for field in FIELDS}


def newer_text_refusal(base_versions, stored, new):
    """The 409 answer when a text in `new` would replace another version than
    the one its edit started from, or None.

    `stored` and `new` are {field: text}. A text that is stored already is no
    conflict: the same save can arrive twice.
    """
    if not isinstance(base_versions, dict):
        return None
    changed = {}
    for field, text in new.items():
        base = base_versions.get(field)
        if not isinstance(base, str) or text == (stored.get(field) or ''):
            continue
        version = version_of(stored.get(field))
        if version != base.removeprefix(OVER):
            changed[field] = version
        elif base.startswith(OVER):
            g.saved_over = {*g.get('saved_over', ()), field}
    if not changed:
        return None
    return jsonify({**api_error('text_changed'), 'versions': changed}), 409
