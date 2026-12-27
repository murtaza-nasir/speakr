"""The pages load the JavaScript bundle when it is built, else the source modules (#725).

scripts/build_js.sh writes static/dist/ with esbuild's metafile as
static/dist/manifest.json; src/utils/js_bundle.py reads it for the
templates (js_module_url, js_module_preload). These tests render the pages
with a manifest of made-up file names, without one, and with
SPEAKR_JS_BUNDLE=false, and check the entry names of the templates against
the entries the build script bundles.

SHARED-DB: the test users, recording and share are removed afterwards.
"""

import json
import os
import re
import sys
import uuid
from unittest.mock import patch

import pytest
from flask import Response

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import _app_version, app, db
from src.models import Recording, Share, User
from src.utils import js_bundle

from tests.support import LoginClient as _Client

app.config["WTF_CSRF_ENABLED"] = False
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(ROOT, "templates")

# A metafile as esbuild writes it, reduced to the fields that are read.
META = {
    "inputs": {},
    "outputs": {
        "static/dist/app.modular-AAAA1111.js": {
            "entryPoint": "static/js/app.modular.js",
            "imports": [
                {"path": "static/dist/chunks/chunk-BBBB2222.js", "kind": "import-statement"},
                {"path": "static/dist/chunks/pane-CCCC3333.js", "kind": "dynamic-import"},
            ],
        },
        "static/dist/app.modular-AAAA1111.js.map": {"imports": []},
        "static/dist/chunks/chunk-BBBB2222.js": {
            "imports": [{"path": "static/dist/chunks/chunk-DDDD4444.js", "kind": "import-statement"}],
        },
        "static/dist/chunks/chunk-DDDD4444.js": {"imports": []},
        "static/dist/chunks/pane-CCCC3333.js": {
            "entryPoint": "static/js/modules/asr-editor/pane.js",
            "imports": [{"path": "static/dist/chunks/chunk-DDDD4444.js", "kind": "import-statement"}],
        },
        "static/dist/global-header-EEEE5555.js": {
            "entryPoint": "static/js/global-header.js",
            "imports": [{"path": "static/dist/chunks/chunk-DDDD4444.js", "kind": "import-statement"}],
        },
        "static/dist/inquire/main-FFFF6666.js": {
            "entryPoint": "static/js/inquire/main.js",
            "imports": [{"path": "static/dist/chunks/chunk-DDDD4444.js", "kind": "import-statement"}],
        },
        "static/dist/share-page-GGGG7777.js": {"entryPoint": "static/js/share-page.js", "imports": []},
        "static/dist/csrf-core-HHHH7777.js": {"entryPoint": "static/js/csrf-core.js", "imports": []},
        # The page scripts of /account and /admin import their modules
        # statically (the name rule of the meeting bot is in a shared chunk);
        # the Jobs and audit log tabs are entries of their own, imported
        # when the page starts.
        "static/dist/account/main-LLLL1111.js": {
            "entryPoint": "static/js/account/main.js",
            "imports": [{"path": "static/dist/chunks/chunk-DDDD4444.js", "kind": "import-statement"}],
        },
        "static/dist/admin/main-MMMM2222.js": {"entryPoint": "static/js/admin/main.js", "imports": []},
        "static/dist/modules/admin/jobs-JJJJ9999.js": {
            "entryPoint": "static/js/modules/admin/jobs.js", "imports": []},
        "static/dist/modules/admin/audit-log-KKKK8888.js": {
            "entryPoint": "static/js/modules/admin/audit-log.js", "imports": []},
    },
}

# The source module of each entry in a page, and its file in the bundle above.
PAGES = {
    "/": [("app.modular.js", "dist/app.modular-AAAA1111.js"),
          ("csrf-core.js", "dist/csrf-core-HHHH7777.js")],
    "/admin": [("global-header.js", "dist/global-header-EEEE5555.js"),
               ("admin/main.js", "dist/admin/main-MMMM2222.js"),
               ("modules/admin/jobs.js", "dist/modules/admin/jobs-JJJJ9999.js"),
               ("modules/admin/audit-log.js", "dist/modules/admin/audit-log-KKKK8888.js")],
    "/account": [("global-header.js", "dist/global-header-EEEE5555.js"),
                 ("account/main.js", "dist/account/main-LLLL1111.js"),
                 ("csrf-core.js", "dist/csrf-core-HHHH7777.js")],
    "/inquire": [("inquire/main.js", "dist/inquire/main-FFFF6666.js"),
                 ("csrf-core.js", "dist/csrf-core-HHHH7777.js")],
    "share": [("share-page.js", "dist/share-page-GGGG7777.js")],
}
SOURCE_MODULE_SCRIPT = re.compile(r'<script type="module" src="/static/js/')


@pytest.fixture
def world():
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"jb_{s}", email=f"jb_{s}@local.test", password="x", is_admin=True,
                    can_share_publicly=True)
        db.session.add(user)
        db.session.commit()
        rec = Recording(user_id=user.id, title="t", status="COMPLETED", original_filename="s.wav",
                        transcription="Speaker 1: hello")
        db.session.add(rec)
        db.session.commit()
        share = Share(recording_id=rec.id, user_id=user.id, share_summary=True, share_notes=True)
        db.session.add(share)
        db.session.commit()
        ids = {"user": user.id, "rec": rec.id, "share": share.public_id}
        client = _Client(app, app.response_class)
        with client.session_transaction() as sess:
            sess["_user_id"] = str(ids["user"])
            sess["_fresh"] = True
        yield client, ids
        db.session.rollback()
        Share.query.filter_by(recording_id=ids["rec"]).delete()
        db.session.delete(db.session.get(Recording, ids["rec"]))
        db.session.delete(db.session.get(User, ids["user"]))
        db.session.commit()


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(META), encoding="utf-8")
    with patch.dict(app.config, {"JS_BUNDLE_MANIFEST": str(path)}):
        yield path


@pytest.fixture
def no_manifest(tmp_path):
    with patch.dict(app.config, {"JS_BUNDLE_MANIFEST": str(tmp_path / "missing.json")}):
        yield


def _page(world, path):
    client, ids = world
    with patch("src.app.ENABLE_INQUIRE_MODE", True), patch("src.api.inquire.ENABLE_INQUIRE_MODE", True):
        if path == "share":
            response = app.test_client().get(f"/share/{ids['share']}")
        else:
            response = client.get(path)
    assert response.status_code == 200, path
    return response.get_data(as_text=True)


def _version():
    from urllib.parse import quote
    return quote(_app_version, safe="")


def test_the_metafile_gives_each_entry_its_file_and_its_static_chunks():
    entries = js_bundle.parse_metafile(META)
    assert entries["app.modular.js"] == ("dist/app.modular-AAAA1111.js",
                                         ("dist/chunks/chunk-BBBB2222.js", "dist/chunks/chunk-DDDD4444.js"))
    # A dynamic import is not preloaded; it loads when the feature is used.
    assert "dist/chunks/pane-CCCC3333.js" not in entries["app.modular.js"][1]
    assert entries["modules/admin/jobs.js"] == ("dist/modules/admin/jobs-JJJJ9999.js", ())
    assert not any(name.endswith(".map") for name, _ in entries.values())


@pytest.mark.parametrize("path", list(PAGES))
def test_a_page_loads_the_bundle_when_it_is_built(world, manifest, path):
    html = _page(world, path)
    for source, built in PAGES[path]:
        assert f'/static/{built}"' in html, (path, built)
        assert f"/static/js/{source}?v=" not in html, (path, source)
    assert not SOURCE_MODULE_SCRIPT.search(html), path
    assert "/static/js/modules/" not in html, path
    if path == "/":
        body = html.split("</head>", 1)[1]
        preloads = re.findall(r'<link rel="modulepreload" href="([^"]+)">', body)
        assert preloads == ["/static/dist/app.modular-AAAA1111.js", "/static/dist/chunks/chunk-BBBB2222.js",
                            "/static/dist/chunks/chunk-DDDD4444.js"]
        assert body.index("modulepreload") < body.index('src="/static/dist/app.modular-AAAA1111.js"')
    # The page scripts of /account and /admin are preloaded with their chunks.
    for page, entry, chunks in (("/account", "/static/dist/account/main-LLLL1111.js",
                                 ["/static/dist/chunks/chunk-DDDD4444.js"]),
                                ("/admin", "/static/dist/admin/main-MMMM2222.js", [])):
        if path == page:
            body = html.split("</head>", 1)[1]
            preloads = re.findall(r'<link rel="modulepreload" href="([^"]+)">', body)
            assert preloads[:1 + len(chunks)] == [entry] + chunks, (path, preloads)
            assert body.index(f'<link rel="modulepreload" href="{entry}">') < body.index(f'src="{entry}"')
    # No preload in <head>: the compiled stylesheet stays its last <link> (test_page_assets.py).
    assert "modulepreload" not in html.split("</head>", 1)[0], path


@pytest.mark.parametrize("path", list(PAGES))
def test_a_page_loads_the_source_modules_without_a_build(world, no_manifest, path):
    html = _page(world, path)
    for source, built in PAGES[path]:
        assert f'/static/js/{source}?v={_version()}"' in html, (path, source)
    assert "/static/dist/" not in html and "modulepreload" not in html, path


@pytest.mark.parametrize("value", ["false", "0", "off"])
def test_the_switch_serves_the_source_modules_with_a_build(world, manifest, monkeypatch, value):
    monkeypatch.setenv("SPEAKR_JS_BUNDLE", value)
    html = _page(world, "/")
    assert f'/static/js/app.modular.js?v={_version()}"' in html
    assert "/static/dist/" not in html


def test_an_unreadable_manifest_keeps_the_entries_read_before(world, manifest):
    assert '/static/dist/app.modular-AAAA1111.js"' in _page(world, "/")
    manifest.write_text('{"outputs": {', encoding="utf-8")
    os.utime(manifest, ns=(1, 1))
    assert '/static/dist/app.modular-AAAA1111.js"' in _page(world, "/")


def test_an_entry_missing_from_the_bundle_is_served_from_the_sources(world, tmp_path):
    meta = {"outputs": {k: v for k, v in META["outputs"].items() if "global-header" not in k}}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(meta), encoding="utf-8")
    with patch.dict(app.config, {"JS_BUNDLE_MANIFEST": str(path)}):
        html = _page(world, "/account")
    assert f'/static/js/global-header.js?v={_version()}"' in html


def test_every_entry_of_the_templates_is_bundled():
    """A template names an entry the build script bundles, so no page mixes
    the bundle with source modules of the same code."""
    used = set()
    for dirpath, _, files in os.walk(TEMPLATES):
        for name in files:
            if name.endswith(".html"):
                text = open(os.path.join(dirpath, name), encoding="utf-8").read()
                used |= set(re.findall(r"js_module_(?:url|preload)\('([^']+)'\)", text))
    script = open(os.path.join(ROOT, "scripts", "build_js.sh"), encoding="utf-8").read()
    entries = set(re.findall(r"^static/js/(\S+\.js)$", script, re.M))
    assert used == entries, (used, entries)
    for name in entries:
        assert os.path.isfile(os.path.join(ROOT, "static", "js", name)), name
    # The pages import no source module themselves.
    for page in ("index.html", "inquire.html", "share.html", "admin.html"):
        text = open(os.path.join(TEMPLATES, page), encoding="utf-8").read()
        assert "import('/static/js/" not in text and "filename='js/modules/" not in text, page


def test_the_build_pins_the_same_esbuild_as_the_image():
    script = open(os.path.join(ROOT, "scripts", "build_js.sh"), encoding="utf-8").read()
    docker = open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8").read()
    version = re.search(r"^ESBUILD_VERSION=(\S+)$", script, re.M).group(1)
    assert f"ARG ESBUILD_VERSION={version}\n" in docker
    for arch, docker_arch in (("x64", "amd64"), ("arm64", "arm64")):
        checksum = re.search(rf"^ESBUILD_SHA256_{arch}=([0-9a-f]{{64}})$", script, re.M).group(1)
        assert f"ARG ESBUILD_SHA256_{docker_arch}={checksum}\n" in docker
    assert "COPY --from=js-stage /build/static/dist /app/static/dist" in docker
    assert "ESBUILD_BIN=/usr/local/bin/esbuild scripts/build_js.sh" in docker


@pytest.mark.parametrize("path, status, immutable", [
    ("/static/dist/app.modular-AAAA1111.js", 200, True),
    ("/static/dist/chunks/chunk-BBBB2222.js", 304, True),
    ("/static/dist/chunks/chunk-BBBB2222.js.map", 200, True),
    ("/static/dist/chunks/chunk-BBBB2222.js", 404, False),
    ("/static/dist/manifest.json", 200, False),
    ("/static/js/app.modular.js", 200, False),
])
def test_hashed_bundle_files_are_cached_for_a_year(path, status, immutable):
    with app.test_request_context(path):
        response = js_bundle.immutable_bundle_headers(Response(status=status))
    cache_control = response.headers.get("Cache-Control", "")
    assert (cache_control == "public, max-age=31536000, immutable") is immutable, (path, cache_control)


def test_a_built_bundle_has_every_entry():
    """Runs where the bundle has been built (the browser jobs build it first)."""
    path = os.path.join(ROOT, "static", "dist", "manifest.json")
    if not os.path.exists(path):
        pytest.skip("static/dist is not built; run scripts/build_js.sh")
    entries = js_bundle.parse_metafile(json.load(open(path, encoding="utf-8")))
    script = open(os.path.join(ROOT, "scripts", "build_js.sh"), encoding="utf-8").read()
    for name in re.findall(r"^static/js/(\S+\.js)$", script, re.M):
        file, preloads = entries[name]
        for built in (file,) + preloads:
            assert os.path.isfile(os.path.join(ROOT, "static", built)), built
    # The segment editor is a chunk of its own, loaded when the editor opens.
    main = entries["app.modular.js"]
    assert "modules/asr-editor/pane.js" in entries and entries["modules/asr-editor/pane.js"][0] not in main[1]
