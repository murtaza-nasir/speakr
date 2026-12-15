"""Cache headers for versioned static assets.

Templates link scripts, stylesheets and other assets as ``?v=<app version>``
(src/utils/js_bundle.py, src/utils/i18n.py). In a built release such a URL
names one content for as long as the release runs, so the browser may keep
it without revalidating. The header is ``VERSIONED`` below: 30 days, since
the key is a version and not a content hash. The content-hashed files of
static/dist/ have their own one-year header, which js_bundle owns
(js_bundle.immutable_bundle_headers).

Every other static response keeps the revalidation of
SEND_FILE_MAX_AGE_DEFAULT=0 (src/app.py, issue #357). The header is set only
when all of this holds:

- STATIC_IMMUTABLE_CACHE is not off (read once at startup; when off, the
  hook is not registered at all);
- the app does not run in debug mode;
- the running version is known: without a VERSION file and without a git tag
  the version is the literal "unknown", which says nothing about the content;
- the tree is a built release: the JavaScript bundle manifest is present and
  in use (js_bundle.bundle_entries). A source checkout has no bundle. Its
  files change between releases while the version stays the same (a checkout
  under gunicorn, a pull without a restart), so there the version is no key
  for the content and the files keep revalidating;
- the request has ``?v=`` equal to the running version;
- the file is one that the pages request with a version (see UNVERSIONED).
"""

import os

from flask import current_app, request

from src.utils import js_bundle, system_settings

ENV_SWITCH = 'STATIC_IMMUTABLE_CACHE'
UNKNOWN_VERSION = 'unknown'  # the last fallback of src/config/version.py

# 30 days. Shorter than the year of the hashed bundle files: a patched or
# mounted file under the same version is replaced in the browser after this
# time at the latest.
VERSIONED_MAX_AGE = 30 * 24 * 60 * 60
VERSIONED = f'public, max-age={VERSIONED_MAX_AGE}, immutable'

# Files under /static/ that are fetched without a version. A request that
# adds ?v= to one of them must not pin it in the HTTP cache:
# - sw.js: the browser's update check must always see the current worker
#   (also served as /sw.js with no-cache; static/sw.js never caches it);
# - manifest.json: linked without a version (templates/index.html), read
#   again by the browser for share targets and shortcuts, and requested with
#   cache: 'no-store' as the connectivity probe of the offline recorder;
# - offline-recorder.html: a page, answered by the service worker from its
#   own cache; the copy the worker fetches at install must be the current one;
# - robots.txt: served as /robots.txt, never with a version.
UNVERSIONED = frozenset({'sw.js', 'manifest.json', 'offline-recorder.html', 'robots.txt'})
# static/dist/: the hashed files have the header of js_bundle, and the build
# manifest and anything else there is not requested by version.
BUNDLE_DIRECTORY = js_bundle.DIST + '/'


def enabled_from_env():
    """STATIC_IMMUTABLE_CACHE: on unless it is set to something other than true, 1 or yes."""
    raw = os.environ.get(ENV_SWITCH)
    return True if raw is None else system_settings.parse_bool(raw)


def versioned_asset_headers(response):
    if request.endpoint != 'static' or response.status_code not in (200, 304):
        return response
    if current_app.debug:
        return response
    filename = (request.view_args or {}).get('filename', '')
    if filename in UNVERSIONED or filename.startswith(BUNDLE_DIRECTORY):
        return response
    current = (current_app.extensions.get('speakr_js_version') or '').strip()
    if not current or current == UNKNOWN_VERSION:
        return response
    if request.args.get('v') != current:
        return response
    if js_bundle.bundle_entries() is None:
        # A source checkout: the version is not a key for the content.
        return response
    response.headers['Cache-Control'] = VERSIONED
    response.headers.pop('Expires', None)
    return response


def init_app(app):
    """Register the hook unless STATIC_IMMUTABLE_CACHE is off. The version is
    the one js_bundle.init_app stored (app.extensions['speakr_js_version'])."""
    enabled = enabled_from_env()
    if enabled:
        app.after_request(versioned_asset_headers)
    return enabled
