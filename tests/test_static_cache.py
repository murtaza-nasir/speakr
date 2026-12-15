"""Cache headers for versioned static assets.

A static file requested as ``?v=<running version>`` is kept by the browser
for 30 days (static_cache.VERSIONED), but only in a built release: with the
JavaScript bundle manifest in use, a known version, no debug mode and
STATIC_IMMUTABLE_CACHE not off. Every other static response keeps the
revalidation of SEND_FILE_MAX_AGE_DEFAULT=0 (#357). The content-hashed
bundle files keep the one-year header that js_bundle owns.
"""

import json
import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import _app_version, app
from src.utils import js_bundle, static_cache
from src.utils.static_cache import VERSIONED

ASSET = "/static/js/i18n.js"


@pytest.fixture
def release(monkeypatch, tmp_path):
    """A built release: a bundle manifest that is present and in use."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"outputs": {}}), encoding="utf-8")
    monkeypatch.setitem(app.config, "JS_BUNDLE_MANIFEST", str(manifest))
    monkeypatch.delenv("SPEAKR_JS_BUNDLE", raising=False)
    monkeypatch.setattr(app, "debug", False)
    assert js_bundle.bundle_entries(app) is not None
    return manifest


@pytest.fixture
def static_tree(monkeypatch, tmp_path, release):
    """A static folder of the test's own, with a dist directory."""
    root = tmp_path / "static"
    (root / "dist").mkdir(parents=True)
    (root / "css").mkdir()
    (root / "dist" / "app-AAAA1111.js").write_text("export {};", encoding="utf-8")
    (root / "dist" / "app-AAAA1111.js.map").write_text("{}", encoding="utf-8")
    (root / "dist" / "manifest.json").write_text('{"outputs": {}}', encoding="utf-8")
    (root / "dist" / "plain.js").write_text("export {};", encoding="utf-8")
    (root / "css" / "styles.css").write_text("body { color: red; }", encoding="utf-8")
    for name in sorted(static_cache.UNVERSIONED):
        (root / name).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(app, "static_folder", str(root))
    return root


def _cache_control(path, **kwargs):
    response = app.test_client().get(path, **kwargs)
    assert response.status_code in (200, 304), (path, response.status_code)
    return response.headers.get("Cache-Control", "")


def test_the_lifetime_is_thirty_days_and_the_bundle_keeps_its_own_year():
    assert static_cache.VERSIONED_MAX_AGE == 2592000
    assert VERSIONED == "public, max-age=2592000, immutable"
    assert js_bundle.IMMUTABLE == "public, max-age=31536000, immutable"
    # One module owns each value: the year is not repeated here.
    assert not hasattr(static_cache, "IMMUTABLE")
    with open(static_cache.__file__, encoding="utf-8") as f:
        source = f.read()
    assert "31536000" not in source and "FLASK_ENV" not in source


def test_the_current_version_of_a_built_release_is_kept_for_thirty_days(release):
    response = app.test_client().get(f"{ASSET}?v={_app_version}")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == VERSIONED
    assert "Expires" not in response.headers


def test_a_not_modified_answer_has_the_header_too(release):
    client = app.test_client()
    first = client.get(f"{ASSET}?v={_app_version}")
    again = client.get(f"{ASSET}?v={_app_version}", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304 and again.get_data() == b""
    assert again.headers["Cache-Control"] == VERSIONED
    assert "Expires" not in again.headers


def test_another_version_or_no_version_keeps_the_revalidation(release):
    client = app.test_client()
    plain = client.get(ASSET).headers["Cache-Control"]
    assert "immutable" not in plain and "2592000" not in plain
    assert "no-store" not in plain and "private" not in plain
    for query in ("?v=not-this-release", "?v=", f"?v={_app_version}x", f"?version={_app_version}",
                  f"?v={_app_version.upper()}x"):
        assert _cache_control(ASSET + query) == plain, query
    # A 404 is never marked.
    missing = client.get(f"/static/js/no-such-file.js?v={_app_version}")
    assert missing.status_code == 404
    assert "immutable" not in missing.headers.get("Cache-Control", "")


@pytest.mark.parametrize("version", ["unknown", "", "  ", None])
def test_an_unknown_or_empty_version_is_never_a_cache_key(release, monkeypatch, version):
    plain = _cache_control(ASSET)
    monkeypatch.setitem(app.extensions, "speakr_js_version", version)
    for query in ("?v=unknown", "?v=", "?v=%20%20", f"?v={_app_version}"):
        assert _cache_control(ASSET + query) == plain, query
    assert static_cache.UNKNOWN_VERSION == "unknown"


def test_the_literal_unknown_is_what_the_version_module_falls_back_to(monkeypatch, tmp_path):
    import subprocess
    from src.config import version as version_module
    monkeypatch.chdir(tmp_path)

    def no_git(*args, **kwargs):
        raise OSError("no git")
    monkeypatch.setattr(subprocess, "check_output", no_git)
    assert version_module.get_version() == static_cache.UNKNOWN_VERSION


def test_a_source_checkout_without_the_bundle_keeps_the_revalidation(release, monkeypatch, tmp_path):
    plain = _cache_control(ASSET)
    assert _cache_control(f"{ASSET}?v={_app_version}") == VERSIONED
    # No manifest: a checkout without a build.
    monkeypatch.setitem(app.config, "JS_BUNDLE_MANIFEST", str(tmp_path / "absent" / "manifest.json"))
    assert js_bundle.bundle_entries(app) is None
    assert _cache_control(f"{ASSET}?v={_app_version}") == plain
    # A manifest that is present and not in use.
    monkeypatch.setitem(app.config, "JS_BUNDLE_MANIFEST", str(release))
    monkeypatch.setenv("SPEAKR_JS_BUNDLE", "false")
    assert _cache_control(f"{ASSET}?v={_app_version}") == plain
    monkeypatch.delenv("SPEAKR_JS_BUNDLE")
    assert _cache_control(f"{ASSET}?v={_app_version}") == VERSIONED


def test_a_debug_run_keeps_the_revalidation(release, monkeypatch):
    plain = _cache_control(ASSET)
    monkeypatch.setattr(app, "debug", True)
    assert _cache_control(f"{ASSET}?v={_app_version}") == plain


def test_flask_env_has_no_meaning(release, monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    assert _cache_control(f"{ASSET}?v={_app_version}") == VERSIONED


def test_files_fetched_without_a_version_are_never_marked(static_tree):
    assert static_cache.UNVERSIONED >= {"sw.js", "manifest.json", "offline-recorder.html"}
    plain = _cache_control("/static/manifest.json")
    assert "immutable" not in plain
    for name in sorted(static_cache.UNVERSIONED):
        assert _cache_control(f"/static/{name}?v={_app_version}") == plain, name
    # A versioned file of the same tree is marked.
    assert _cache_control(f"/static/css/styles.css?v={_app_version}") == VERSIONED


def test_the_real_files_fetched_without_a_version_exist(release):
    """The names of UNVERSIONED are files of static/, requested here with ?v=."""
    for name in sorted(static_cache.UNVERSIONED):
        response = app.test_client().get(f"/static/{name}?v={_app_version}")
        assert response.status_code == 200, name
        assert "immutable" not in response.headers.get("Cache-Control", ""), name
    # The worker at the root keeps its own header.
    worker = app.test_client().get(f"/sw.js?v={_app_version}")
    assert worker.headers["Cache-Control"] == "no-cache"


def test_a_hashed_bundle_file_keeps_the_one_year_header_of_js_bundle(static_tree):
    client = app.test_client()
    for query in ("", f"?v={_app_version}"):
        for name in ("app-AAAA1111.js", "app-AAAA1111.js.map"):
            response = client.get(f"/static/dist/{name}{query}")
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == js_bundle.IMMUTABLE, (name, query)
    # Other files of static/dist are not requested by version.
    plain = _cache_control("/static/dist/plain.js")
    assert "immutable" not in plain
    assert _cache_control(f"/static/dist/plain.js?v={_app_version}") == plain
    assert _cache_control(f"/static/dist/manifest.json?v={_app_version}") == plain


def test_only_the_static_endpoint_is_marked(release):
    response = app.test_client().get(f"/login?v={_app_version}")
    assert response.status_code == 200
    assert "immutable" not in response.headers.get("Cache-Control", "")


@pytest.mark.parametrize("value, enabled", [
    (None, True), ("true", True), ("1", True), ("Yes", True),
    ("false", False), ("0", False), ("no", False), ("off", False), ("", False),
])
def test_the_switch_decides_at_startup_whether_the_hook_is_registered(monkeypatch, value, enabled):
    if value is None:
        monkeypatch.delenv("STATIC_IMMUTABLE_CACHE", raising=False)
    else:
        monkeypatch.setenv("STATIC_IMMUTABLE_CACHE", value)
    assert static_cache.ENV_SWITCH == "STATIC_IMMUTABLE_CACHE"
    fresh = Flask(__name__)
    assert static_cache.init_app(fresh) is enabled
    hooks = fresh.after_request_funcs.get(None, [])
    assert (static_cache.versioned_asset_headers in hooks) is enabled
    # The version is stored by js_bundle.init_app alone.
    assert "speakr_js_version" not in fresh.extensions


def test_switched_off_a_versioned_file_keeps_the_revalidation(monkeypatch, tmp_path):
    """A small app with the hooks of the bundle and of this module, as src/app.py registers them."""
    root = tmp_path / "static"
    (root / "dist").mkdir(parents=True)
    (root / "dist" / "manifest.json").write_text('{"outputs": {}}', encoding="utf-8")
    (root / "dist" / "app-AAAA1111.js").write_text("export {};", encoding="utf-8")
    (root / "app.js").write_text("export {};", encoding="utf-8")

    def build(switch):
        monkeypatch.setenv("STATIC_IMMUTABLE_CACHE", switch)
        small = Flask(__name__, static_folder=str(root))
        small.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
        js_bundle.init_app(small, "v9.9.9")
        static_cache.init_app(small)
        return small.test_client()

    on, off = build("true"), build("false")
    assert on.get("/static/app.js?v=v9.9.9").headers["Cache-Control"] == VERSIONED
    plain = on.get("/static/app.js").headers["Cache-Control"]
    assert off.get("/static/app.js?v=v9.9.9").headers["Cache-Control"] == plain
    assert "immutable" not in plain
    # The hashed files do not depend on the switch.
    for client in (on, off):
        assert client.get("/static/dist/app-AAAA1111.js").headers["Cache-Control"] == js_bundle.IMMUTABLE


def test_the_real_app_registers_the_hook_and_one_version():
    hooks = app.after_request_funcs[None]
    assert static_cache.versioned_asset_headers in hooks
    assert app.extensions["speakr_js_version"] == _app_version
    # js_bundle's hook is registered first, so it runs last and its header stays.
    assert hooks.index(js_bundle.immutable_bundle_headers) < hooks.index(static_cache.versioned_asset_headers)
