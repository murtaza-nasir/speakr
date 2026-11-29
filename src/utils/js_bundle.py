"""The JavaScript bundle of the pages (#725).

scripts/build_js.sh (and the js-stage of the Dockerfile) bundles the module
entries of the pages with esbuild into static/dist/: content-hashed entry
files and shared chunks, with source maps, and esbuild's metafile as
static/dist/manifest.json. The templates name an entry by its path under
static/js (``js_module_url('app.modular.js')``) and are given the file of
the bundle for it, or the source module when there is no bundle:

- static/dist/manifest.json is missing (a checkout without a build, as
  spdev), or
- SPEAKR_JS_BUNDLE is false, 0, no or off.

The source modules are then served as before, as <name>?v=<app version>.
The manifest is read again when its modification time changes, so
``scripts/build_js.sh --watch`` needs no restart of the app.

Bundle files have their content hash in the name, so a page of one build
never loads a file of another build, and they are served with a one-year
immutable Cache-Control (immutable_bundle_headers below).
"""

import json
import logging
import os
import re
import threading

from flask import current_app, request, url_for
from markupsafe import Markup, escape

logger = logging.getLogger(__name__)

DIST = 'dist'
MANIFEST = os.path.join(DIST, 'manifest.json')
SOURCE_PREFIX = 'static/js/'
OUTPUT_PREFIX = 'static/'
# esbuild's [hash]: 8 characters of A-Z and 0-9, before .js or .js.map
HASHED_FILE = re.compile(r'^dist/.+-[A-Z0-9]{8}\.js(\.map)?$')
IMMUTABLE = 'public, max-age=31536000, immutable'
OFF = {'0', 'false', 'no', 'off'}

_lock = threading.Lock()
_cache = {}


def bundle_enabled():
    return os.environ.get('SPEAKR_JS_BUNDLE', '').strip().lower() not in OFF


def manifest_path(app=None):
    app = app or current_app
    return app.config.get('JS_BUNDLE_MANIFEST') or os.path.join(app.static_folder, MANIFEST)


def parse_metafile(meta):
    """The entries of an esbuild metafile: {source name: (file, preloads)}.

    The source name is the entry's path under static/js; file and preloads
    are paths under static/. The preloads are the chunks the entry imports
    statically, directly or through another chunk, in import order.
    """
    outputs = meta.get('outputs') or {}
    entries = {}

    def static_imports(path, seen):
        for item in (outputs.get(path) or {}).get('imports') or []:
            target = item.get('path', '')
            if item.get('kind') != 'import-statement' or target in seen or target not in outputs:
                continue
            seen.append(target)
            static_imports(target, seen)
        return seen

    for path, output in outputs.items():
        entry = output.get('entryPoint')
        if not entry or not entry.startswith(SOURCE_PREFIX) or not path.startswith(OUTPUT_PREFIX):
            continue
        preloads = [p[len(OUTPUT_PREFIX):] for p in static_imports(path, []) if p.startswith(OUTPUT_PREFIX)]
        entries[entry[len(SOURCE_PREFIX):]] = (path[len(OUTPUT_PREFIX):], tuple(preloads))
    return entries


def bundle_entries(app=None):
    """The entries of the built bundle, or None when the pages use the source modules."""
    if not bundle_enabled():
        return None
    path = manifest_path(app)
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _cache.get(path)
        if cached and cached[0] == key:
            return cached[1]
    try:
        with open(path, encoding='utf-8') as f:
            entries = parse_metafile(json.load(f))
    except (OSError, ValueError) as e:
        # A build in progress (--watch) can leave a partly written file; the
        # entries read before stay in use until the next change.
        logger.warning('JavaScript bundle manifest %s could not be read: %s', path, e)
        previous = cached[1] if cached else None
        with _lock:
            _cache[path] = (key, previous)
        return previous
    with _lock:
        _cache[path] = (key, entries)
    return entries


def _bundle_entry(name):
    entries = bundle_entries()
    if entries is None:
        return None
    entry = entries.get(name)
    if entry is None:
        logger.warning('JavaScript bundle has no entry %s; the source module is served', name)
    return entry


def js_module_url(name):
    """The URL of a page's module entry (a path under static/js)."""
    entry = _bundle_entry(name)
    if entry is None:
        return url_for('static', filename=f'js/{name}', v=current_app.extensions.get('speakr_js_version', ''))
    return url_for('static', filename=entry[0])


def js_module_preload(name):
    """<link rel="modulepreload"> for an entry and the chunks it imports, so
    they all load at once, before the page's script asks for them; empty for
    the source modules."""
    entry = _bundle_entry(name)
    if entry is None:
        return Markup('')
    links = [f'<link rel="modulepreload" href="{escape(url_for("static", filename=p))}">'
             for p in (entry[0],) + entry[1]]
    return Markup('\n'.join(links))


def immutable_bundle_headers(response):
    """One year, immutable, for the content-hashed files of the bundle."""
    if request.endpoint != 'static' or response.status_code not in (200, 304):
        return response
    filename = (request.view_args or {}).get('filename', '')
    if HASHED_FILE.match(filename):
        response.headers['Cache-Control'] = IMMUTABLE
    return response


def init_app(app, version):
    """Register the template helpers; version is the ?v= of the source modules."""
    app.extensions['speakr_js_version'] = version
    app.add_template_global(js_module_url)
    app.add_template_global(js_module_preload)
    app.after_request(immutable_bundle_headers)
