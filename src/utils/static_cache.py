"""Cache headers for versioned static assets.

Templates link scripts, stylesheets and other assets as ``?v=<app version>``
(src/utils/js_bundle.py, src/utils/i18n.py). The version changes on every
release, so the browser can safely keep those URLs for a year without
revalidating. Hashed bundle files under static/dist are handled by
js_bundle.immutable_bundle_headers with the same policy.

Unversioned static files keep the default revalidation policy
(SEND_FILE_MAX_AGE_DEFAULT=0). In a debug or development run the version does
not change between edits, so versioned URLs are not marked immutable there.
"""

import os

from flask import current_app, request

IMMUTABLE = 'public, max-age=31536000, immutable'


def _development():
    env = os.environ.get('FLASK_ENV', '').strip().lower()
    return bool(current_app.debug) or env in ('development', 'dev')


def versioned_asset_headers(response):
    if request.endpoint != 'static' or response.status_code not in (200, 304):
        return response
    if _development():
        return response
    version = request.args.get('v')
    current = current_app.extensions.get('speakr_js_version')
    if version is None or not current or version != current:
        return response
    response.headers['Cache-Control'] = IMMUTABLE
    response.headers.pop('Expires', None)
    return response


def init_app(app, version):
    app.extensions['speakr_js_version'] = version
    app.after_request(versioned_asset_headers)
