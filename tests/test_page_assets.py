"""Pages load the compiled Tailwind stylesheet and embed their translations.

Tailwind CSS used to be generated in the browser by the Play CDN script
(vendor/js/tailwind.min.js), so every page was painted unstyled first and
restyled once the script had run. The stylesheet is now compiled at build
time (scripts/build_css.sh, the Dockerfile css-stage) and linked in <head>.
Translations for i18n.js are embedded in the page
(templates/includes/i18n_bootstrap.html), so the first render shows text and
not translation keys.

SHARED-DB: the test users are removed afterwards.
"""

import contextlib
import os
import re
import sys
import uuid
from unittest.mock import patch

import pytest

from tests.support import LoginClient as _Client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.api.shares import SHARE_PAGE_I18N_NAMESPACES
from src.app import app, db
from src.models import Group, GroupMembership, User
from src.utils.i18n_bootstrap import i18n_bootstrap

app.config["WTF_CSRF_ENABLED"] = False

TEMPLATES = os.path.join(ROOT, "templates")
CSS_LINK = "filename='css/tailwind.css'"
I18N_SCRIPT = "filename='js/i18n.js'"
BOOTSTRAP_INCLUDE = "{% include 'includes/i18n_bootstrap.html' %}"


def _page_templates():
    """Full pages: templates with their own <head>."""
    pages = []
    for dirpath, _, files in os.walk(TEMPLATES):
        for name in files:
            if name.endswith(".html"):
                path = os.path.join(dirpath, name)
                if "</head>" in open(path, encoding="utf-8").read():
                    pages.append(os.path.relpath(path, TEMPLATES))
    return sorted(pages)


PAGES = _page_templates()


def _read(rel):
    return open(os.path.join(TEMPLATES, rel), encoding="utf-8").read()


def test_page_templates_are_found():
    assert {"index.html", "account.html", "admin.html", "inquire.html", "login.html", "share.html"} <= set(PAGES)


@pytest.mark.parametrize("rel", PAGES)
def test_each_page_links_the_compiled_stylesheet_last_in_head(rel):
    text = _read(rel)
    assert "tailwind.min.js" not in text and "tailwind.config" not in text, rel
    head = text.split("</head>", 1)[0]
    assert head.count(CSS_LINK) == 1, rel
    # Last stylesheet in <head>, as the runtime-generated styles were, so the
    # cascade order against the page's own styles is unchanged.
    after = head.split(CSS_LINK, 1)[1]
    assert "<link" not in after and "<style" not in after, rel


@pytest.mark.parametrize("rel", [p for p in PAGES if I18N_SCRIPT in _read(p)])
def test_pages_that_load_i18n_embed_the_translations_first(rel):
    text = _read(rel)
    assert text.count(BOOTSTRAP_INCLUDE) == 1, rel
    assert text.index(BOOTSTRAP_INCLUDE) < text.index(I18N_SCRIPT), rel


def test_no_code_references_the_play_cdn_build():
    for top in ("templates", os.path.join("static", "js"), os.path.join("static", "sw.js")):
        target = os.path.join(ROOT, top)
        paths = [target] if os.path.isfile(target) else [
            os.path.join(d, f) for d, _, fs in os.walk(target) for f in fs if f.endswith((".html", ".js"))]
        assert paths, top
        for path in paths:
            assert "tailwind.min.js" not in open(path, encoding="utf-8").read(), path


def test_compiled_stylesheet_has_the_template_classes():
    """Runs where the stylesheet has been built (CI builds it first)."""
    path = os.path.join(ROOT, "static", "css", "tailwind.css")
    if not os.path.exists(path):
        pytest.skip("static/css/tailwind.css is not built; run scripts/build_css.sh")
    css = open(path, encoding="utf-8").read()
    for cls in (r".text-\[var\(--text-primary\)\]", r".bg-\[var\(--bg-tertiary\)\]"):
        assert cls in css, cls


def test_pages_with_primitive_classes_link_primitives_css():
    """A page that uses the dialog, button or field primitives links primitives.css.

    group-admin.html did not, so its dialogs had no overlay and sat unstyled
    below the page footer (found by tests/e2e/test_group_permission_ui.py).
    """
    uses = re.compile(r'modal-overlay|btn--|class="field')
    checked = 0
    for name in sorted(os.listdir(os.path.join(ROOT, "templates"))):
        if not name.endswith(".html"):
            continue
        page = open(os.path.join(ROOT, "templates", name), encoding="utf-8").read()
        if "<html" in page and uses.search(page):
            checked += 1
            assert "css/primitives.css" in page, f"templates/{name} uses primitives without primitives.css"
    assert checked >= 3, checked


# --- i18n_bootstrap() --------------------------------------------------------

def test_bootstrap_for_another_language_has_that_language_only():
    """English is not embedded beside the viewer's language (discussion #611)."""
    data = i18n_bootstrap("de")
    assert data["locale"] == "de"
    assert list(data["translations"]) == ["de"]
    english = i18n_bootstrap("en")["translations"]["en"]
    assert data["translations"]["de"]["nav"]["account"] != english["nav"]["account"]
    # Every locale is complete (tests/test_localization.py), so no English
    # string has to be embedded for a missing key.
    assert data["fallback"] == {}


@pytest.mark.parametrize("locale", ["de", "es", "fr", "pt-BR", "ru", "zh"])
def test_bootstrap_of_each_language_is_smaller_than_english_beside_it(locale):
    import json
    data = i18n_bootstrap(locale)
    assert set(data) == {"locale", "translations", "fallback"} and list(data["translations"]) == [locale]
    english = len(json.dumps(i18n_bootstrap("en")["translations"]["en"]))
    assert len(json.dumps(data)) < len(json.dumps(data["translations"][locale])) + english // 100


def test_bootstrap_embeds_the_english_string_of_a_missing_key(tmp_path, monkeypatch):
    """A key the language lacks arrives as its English string, nested as in
    the locale file, so it never shows as a raw key and English stays out."""
    import json
    from src.utils import i18n_bootstrap as module
    (tmp_path / "en.json").write_text(json.dumps(
        {"nav": {"account": "Account", "admin": "Admin"}, "only": {"english": "English only"},
         "list": {"1": "One", "2": "Two"}, "empty": "Filled"}), encoding="utf-8")
    (tmp_path / "de.json").write_text(json.dumps(
        {"nav": {"account": "Konto", "admin": "Verwaltung"}, "list": {"1": "Eins"}, "empty": ""}), encoding="utf-8")
    monkeypatch.setattr(module, "_LOCALES_DIR", str(tmp_path))
    monkeypatch.setattr(module, "_cache", {})
    monkeypatch.setattr(module, "_gap_cache", {})
    data = module.i18n_bootstrap("de")
    assert list(data["translations"]) == ["de"]
    assert data["fallback"] == {"only": {"english": "English only"}, "list": {"2": "Two"}, "empty": "Filled"}
    # English itself has no fallback table.
    assert "fallback" not in module.i18n_bootstrap("en")
    # A changed locale file is read again.
    import os
    (tmp_path / "de.json").write_text(json.dumps(
        {"nav": {"account": "Konto", "admin": "Verwaltung"}, "only": {"english": "Nur Englisch"},
         "list": {"1": "Eins", "2": "Zwei"}, "empty": "Voll"}), encoding="utf-8")
    stat = os.stat(tmp_path / "de.json")
    os.utime(tmp_path / "de.json", (stat.st_atime, stat.st_mtime + 5))
    assert module.i18n_bootstrap("de")["fallback"] == {}


def test_bootstrap_for_english_has_one_table():
    data = i18n_bootstrap("en")
    assert data == {"locale": "en", "translations": {"en": data["translations"]["en"]}}
    assert data["translations"]["en"]["nav"]["account"] == "Account"


@pytest.mark.parametrize("locale", ["xx", "../en", "en/../de", "", None])
def test_bootstrap_for_an_unknown_or_invalid_locale_is_english_only(locale):
    with app.test_request_context():
        data = i18n_bootstrap(locale)
    assert data["locale"] == "en"
    assert list(data["translations"]) == ["en"]


def test_bootstrap_namespaces_keep_only_the_named_entries():
    """A view may embed a part of the catalogue; the nesting is unchanged."""
    full = i18n_bootstrap("en")["translations"]["en"]
    data = i18n_bootstrap("en", {"sharePage", "not_a_namespace"})
    assert data["locale"] == "en" and list(data["translations"]) == ["en"]
    assert set(data["translations"]["en"]) == {"sharePage"}
    assert data["translations"]["en"]["sharePage"] == full["sharePage"]
    assert "fallback" not in data


def test_bootstrap_namespaces_limit_the_english_fallback_table(tmp_path, monkeypatch):
    """A key the language lacks is filled in English only from the named namespaces."""
    import json
    from src.utils import i18n_bootstrap as module
    (tmp_path / "en.json").write_text(json.dumps(
        {"nav": {"account": "Account"}, "sharePage": {"subtitle": "Shared recording"}}), encoding="utf-8")
    (tmp_path / "de.json").write_text(json.dumps({"nav": {"account": "Konto"}}), encoding="utf-8")
    monkeypatch.setattr(module, "_LOCALES_DIR", str(tmp_path))
    monkeypatch.setattr(module, "_cache", {})
    monkeypatch.setattr(module, "_gap_cache", {})
    data = module.i18n_bootstrap("de", {"sharePage", "not_a_namespace"})
    assert data["translations"]["de"] == {}
    assert data["fallback"] == {"sharePage": {"subtitle": "Shared recording"}}


# --- Rendered pages -----------------------------------------------------------


@contextlib.contextmanager
def _signed_in_client(language, is_admin=True):
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"pa_{s}", email=f"pa_{s}@local.test", password="x", is_admin=is_admin,
                    ui_language=language)
        db.session.add(user)
        db.session.commit()
        client = _Client(app, app.response_class)
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True
        yield client
        db.session.delete(db.session.get(User, user.id))
        db.session.commit()


@pytest.fixture
def german_client():
    with _signed_in_client("de") as client:
        yield client


@pytest.fixture
def english_client():
    with _signed_in_client("en") as client:
        yield client


FORMAT_DETECTION = '<meta name="format-detection" content="telephone=no, date=no, address=no, email=no">'
THEME_ACCOUNT_INCLUDE = "{% include 'includes/theme_account.html' %}"


def test_format_detection_is_declared_once_in_the_include_of_every_page():
    """iPhone Safari must not rewrite digits into tel: links before Vue compiles the page (#840)."""
    include = _read("includes/theme_account.html")
    assert include.count(FORMAT_DETECTION) == 1
    # Before the first script: detection is off from the start of the page.
    assert include.index(FORMAT_DETECTION) < include.index("<script")
    declared = []
    for dirpath, _, files in os.walk(TEMPLATES):
        for name in files:
            if name.endswith(".html") and "format-detection" in open(os.path.join(dirpath, name), encoding="utf-8").read():
                declared.append(os.path.relpath(os.path.join(dirpath, name), TEMPLATES))
    assert declared == ["includes/theme_account.html"]


@pytest.mark.parametrize("rel", PAGES)
def test_each_page_template_has_the_format_detection_tag_in_head(rel):
    text = _read(rel)
    head = text.split("</head>", 1)[0]
    assert head.count(THEME_ACCOUNT_INCLUDE) == 1, rel
    assert THEME_ACCOUNT_INCLUDE not in text.split("</head>", 1)[1], rel


def _assert_format_detection(html, path):
    assert html.count(FORMAT_DETECTION) == 1, path
    assert 'format-detection' in html.split("</head>", 1)[0], path
    assert html.index(FORMAT_DETECTION) < html.index("<script"), path


@pytest.mark.parametrize("path", ["/", "/account", "/admin", "/inquire"])
def test_rendered_signed_in_pages_turn_format_detection_off(english_client, path):
    with patch("src.app.ENABLE_INQUIRE_MODE", True), patch("src.api.inquire.ENABLE_INQUIRE_MODE", True):
        response = english_client.get(path)
    assert response.status_code == 200, path
    _assert_format_detection(response.get_data(as_text=True), path)


@pytest.mark.parametrize("path", ["/login"])
def test_rendered_signed_out_pages_turn_format_detection_off(path):
    response = app.test_client().get(path)
    assert response.status_code == 200, path
    _assert_format_detection(response.get_data(as_text=True), path)


@pytest.mark.parametrize("path", ["/", "/account", "/admin", "/inquire"])
def test_rendered_pages_embed_the_users_language_before_i18n(german_client, path):
    with patch("src.app.ENABLE_INQUIRE_MODE", True), patch("src.api.inquire.ENABLE_INQUIRE_MODE", True):
        response = german_client.get(path)
    assert response.status_code == 200, path
    html = response.get_data(as_text=True)
    assert "/static/css/tailwind.css" in html.split("</head>", 1)[0], path
    import json
    assert html.index("window.__I18N_BOOTSTRAP") < html.index("/static/js/i18n.js"), path
    data, raw = _bootstrap_value(html)
    assert data["locale"] == "de" and list(data["translations"]) == ["de"], path
    assert data["fallback"] == {}, path
    # A locale file fetched later carries the app version.
    assert f"window.__I18N_ASSET_VERSION = {json.dumps(_app_version_value())};" in html, path
    # |tojson escapes markup characters, so no translation can end the script.
    assert "</" not in raw, path


# Scripts and stylesheets are linked as <path>?v=<app version>. The service
# worker (static/sw.js) caches the app shell by full URL, so a worker left over
# from the release before cannot answer the new page's requests with its own
# copies; without the version, new HTML ran once against the old
# app.modular.js after an upgrade.
STATIC_ASSET_URL = re.compile(r"url_for\('static',\s*filename='[^']+\.(?:js|css)'[^)]*\)")


def test_templates_version_every_script_and_stylesheet_url():
    offenders = []
    for dirpath, _, files in os.walk(TEMPLATES):
        for name in files:
            if not name.endswith(".html"):
                continue
            path = os.path.join(dirpath, name)
            text = open(path, encoding="utf-8").read()
            offenders += [f"{os.path.relpath(path, ROOT)}: {m.group(0)}"
                          for m in STATIC_ASSET_URL.finditer(text) if "v=app_version" not in m.group(0)]
    assert not offenders, "add v=app_version:\n" + "\n".join(offenders)


def _app_version_value():
    from src.app import _app_version
    return _app_version


def test_an_english_page_embeds_english_as_before(english_client):
    import json
    html = english_client.get("/").get_data(as_text=True)
    data = _bootstrap_payload(html)
    assert data == {"locale": "en", "translations": {"en": i18n_bootstrap("en")["translations"]["en"]}}


def test_the_page_in_another_language_is_smaller_by_the_english_table(german_client):
    """The German main page no longer carries the English table (about 190 KB)."""
    import json
    html = german_client.get("/").get_data(as_text=True)
    english = json.dumps(i18n_bootstrap("en")["translations"]["en"])
    german = json.dumps(i18n_bootstrap("de")["translations"]["de"])
    data = _bootstrap_value(html)[1]
    assert len(data) < len(german) * 1.2
    assert len(data) < len(german) + len(english) // 2


def _version_query():
    from urllib.parse import quote
    from src.app import _app_version
    assert _app_version
    return "?v=" + quote(_app_version, safe="")


def test_rendered_index_has_versioned_entry_asset_urls(german_client, monkeypatch):
    # The source modules; the bundle of static/dist is tested in test_js_bundle.py.
    monkeypatch.setenv("SPEAKR_JS_BUNDLE", "false")
    html = german_client.get("/").get_data(as_text=True)
    query = _version_query()
    for asset in ("js/app.modular.js", "css/styles.css", "css/tailwind.css", "js/i18n.js", "js/csrf-refresh.js",
                  "vendor/js/vue.global.js"):
        assert f'/static/{asset}{query}"' in html, asset
    assert '/static/js/app.modular.js"' not in html


@pytest.mark.parametrize("path", ["/account", "/admin"])
def test_other_pages_version_the_shared_assets(german_client, path):
    html = german_client.get(path).get_data(as_text=True)
    query = _version_query()
    for asset in ("css/styles.css", "css/tailwind.css", "js/i18n.js"):
        assert f'/static/{asset}{query}"' in html, (path, asset)


def test_admin_page_loads_chart_js_on_demand():
    text = _read("admin.html")
    assert "chart.umd.min.js" not in text
    assert '<meta name="app-version" content="{{ app_version }}">' in text


def test_admin_page_does_not_preload_chart_js(english_client):
    html = english_client.get("/admin").get_data(as_text=True)
    assert "chart.umd.min.js" not in html
    assert f'<meta name="app-version" content="{_app_version_value()}">' in html


SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S)


def test_account_and_admin_templates_carry_only_bootstrap_json_and_a_module():
    for rel, bootstrap_id, module in (
        ("account.html", "account-bootstrap", "account/main.js"),
        ("admin.html", "admin-bootstrap", "admin/main.js"),
    ):
        text = _read(rel)
        inline = []
        for match in SCRIPT_TAG.finditer(text):
            attrs, body = match.group(1), match.group(2)
            if re.search(r"\bsrc=", attrs):
                assert not body.strip(), (rel, match.group(0)[:120])
                continue
            assert 'type="application/json"' in attrs, (rel, attrs)
            assert f'id="{bootstrap_id}"' in attrs, (rel, attrs)
            assert "| tojson" in body, rel
            inline.append(body)
        assert len(inline) == 1, (rel, len(inline))
        assert f"js_module_url('{module}')" in text, (rel, module)


@pytest.mark.parametrize(
    "path,bootstrap_id,module,fields",
    [
        ("/account", "account-bootstrap", "account/main.js",
         ("userLanguage", "accountUrl", "urlRoot", "nowYear", "enableInternalSharing",
          "enableAutoDeletion", "userAdminGroups")),
        ("/admin", "admin-bootstrap", "admin/main.js",
         ("userLanguage", "nowYear", "isGroupAdminOnly", "inquireModeEnabled",
          "globalRetentionDays", "jobsModuleUrl")),
    ],
)
def test_rendered_account_and_admin_bootstrap_json_parses(english_client, path, bootstrap_id, module, fields):
    import json
    html = english_client.get(path).get_data(as_text=True)
    match = re.search(
        rf'<script type="application/json" id="{bootstrap_id}">(.*?)</script>', html, re.S)
    assert match, (path, bootstrap_id)
    payload = match.group(1)
    assert "</" not in payload
    data = json.loads(payload)
    for field in fields:
        assert field in data, (path, field)
    assert data["userLanguage"] == "en"
    assert isinstance(data["nowYear"], int)
    for field in fields:
        value = data[field]
        if isinstance(value, str):
            assert "{{" not in value and "{%" not in value, (path, field, value)
    module_urls = [data[k] for k in fields if k.endswith("ModuleUrl")]
    assert all(
        # Source modules carry ?v=<app version>; bundled entries are hashed
        # file names. Both end in .js once the query is dropped.
        url.startswith("/static/") and "/modules/" in url and url.split("?", 1)[0].endswith(".js")
        for url in module_urls
    ), (path, module_urls)
    assert f"js_module_url('{module}')" in _read("account.html" if path == "/account" else "admin.html")


@pytest.mark.parametrize("page, script, statement", [
    ("account.html", "account/main.js",
     "import { NAME_MAX_LENGTH, nameProblem, nameProblemKey } from '../modules/utils/meeting-bot.js';"),
    ("admin.html", "admin/main.js", "import * as AsrModels from '../modules/admin/asr-models.js';"),
    ("admin.html", "admin/main.js", "import * as AdminAuditLog from '../modules/admin/audit-log.js';"),
    ("inquire.html", "inquire/main.js",
     "import { useNotifications, showToast, responseWithQuestion, folderMarkColor, useAssistantChat, useSearchIn, installPageShortcuts } from '../inquire-modules.js';"),
])
def test_the_page_scripts_import_their_modules_statically(page, script, statement):
    """A module that cannot be fetched then fires "error" on the page's
    module script element, which the startup supervisor of
    includes/loading_overlay.html answers with a reload (#712). A dynamic
    import that fails rejects a promise only, and the supervisor sees nothing.
    The Jobs tab of /admin is the one dynamic import, as in the page before."""
    source = open(os.path.join(ROOT, "static", "js", script), encoding="utf-8").read()
    assert statement in source, script
    dynamic = re.findall(r"\bimport\(([^)]*)\)", source)
    assert dynamic == (["pageData.jobsModuleUrl"] if script == "admin/main.js" else []), (script, dynamic)
    # The relative path names a file, in the source tree and for esbuild alike.
    target = re.search(r"from '(\.\./[^']+)'", statement).group(1)
    assert os.path.isfile(os.path.normpath(os.path.join(ROOT, "static", "js", os.path.dirname(script), target)))
    # The page loads the supervisor before the script, and no module URL of
    # these two modules is left in the page data.
    text = _read(page)
    assert text.index("{% include 'includes/loading_overlay.html' %}") < text.index(f"js_module_url('{script}')")
    assert "asrModelsModuleUrl" not in text and "meetingBotModuleUrl" not in text
    assert "window.t =" not in source  # no script or handler of the pages reads a global t


def test_inquire_template_carries_only_bootstrap_json_and_its_module():
    text = _read("inquire.html")
    assert text.count("js_module_url('inquire/main.js')") == 1
    match = re.search(r'<script type="application/json" id="inquire-bootstrap">(.*?)</script>', text, re.S)
    assert match and "| tojson" in match.group(1)
    assert "const { createApp, ref, reactive" not in text
    assert "await import(" not in text


def test_rendered_inquire_bootstrap_json_parses(english_client, monkeypatch):
    import json
    from src.api import inquire as inquire_api
    monkeypatch.setattr(inquire_api, 'ENABLE_INQUIRE_MODE', True)
    html = english_client.get("/inquire").get_data(as_text=True)
    match = re.search(r'<script type="application/json" id="inquire-bootstrap">(.*?)</script>', html, re.S)
    assert match, "inquire bootstrap"
    data = json.loads(match.group(1))
    assert set(data) == {"userLanguage", "userId", "chatHistory"}
    assert data["userLanguage"] == "en"
    assert isinstance(data["userId"], int)
    assert data["chatHistory"] == {
        "adminEnabled": False,
        "userEnabled": True,
        "enabled": False,
        "days": 90,
        "userId": data["userId"],
    }


def test_group_admin_template_carries_only_bootstrap_json_and_its_module():
    text = _read("group-admin.html")
    assert text.count("js_module_url('group-admin/main.js')") == 1
    match = re.search(r'<script type="application/json" id="group-admin-bootstrap">(.*?)</script>', text, re.S)
    assert match and "| tojson" in match.group(1)
    assert "const globalRetentionDays = ref({{" not in text
    # The head script that defines t/initializeI18n stays in the template.
    assert "async function initializeI18n" in text
    assert text.index("{% include 'includes/loading_overlay.html' %}") < text.index("js_module_url('group-admin/main.js')")


def test_group_admin_script_has_no_dynamic_import():
    source = open(os.path.join(ROOT, "static", "js", "group-admin", "main.js"), encoding="utf-8").read()
    assert not re.findall(r"\bimport\(", source)
    assert "groupAdminBootstrap.globalRetentionDays" in source
    assert "window.t =" not in source


def test_rendered_group_admin_bootstrap_json_parses():
    import json
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"pa_{s}", email=f"pa_{s}@local.test", password="x", is_admin=False,
                    ui_language="en")
        db.session.add(user)
        db.session.commit()
        group = Group(name=f"pa_{s}", created_by=user.id)
        db.session.add(group)
        db.session.flush()
        db.session.add(GroupMembership(group_id=group.id, user_id=user.id, role="admin"))
        db.session.commit()
        try:
            client = _Client(app, app.response_class)
            with client.session_transaction() as sess:
                sess["_user_id"] = str(user.id)
                sess["_fresh"] = True
            resp = client.get("/group-management")
            assert resp.status_code == 200
            html = resp.get_data(as_text=True)
            match = re.search(r'<script type="application/json" id="group-admin-bootstrap">(.*?)</script>', html, re.S)
            assert match, "group-admin bootstrap"
            data = json.loads(match.group(1))
            assert isinstance(data["globalRetentionDays"], int)
            assert "js/group-admin/main.js" in html or "group-admin/main-" in html
        finally:
            GroupMembership.query.filter_by(group_id=group.id).delete()
            db.session.delete(db.session.get(Group, group.id))
            db.session.delete(db.session.get(User, user.id))
            db.session.commit()


def test_the_sso_unlink_button_sends_nothing_without_the_page_script():
    """The confirmation of "Unlink SSO account" is in static/js/account/main.js.
    The button is type="button" with no handler of its own, so a page whose
    script did not load sends no unlink request; the script sends the form
    (with its CSRF field) after the confirmation."""
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"pa_{s}", email=f"pa_{s}@local.test", password="x", ui_language="en",
                    sso_provider="Keycloak", sso_subject=f"sub-{s}")
        db.session.add(user)
        db.session.commit()
        try:
            client = _Client(app, app.response_class)
            with client.session_transaction() as sess:
                sess["_user_id"] = str(user.id)
                sess["_fresh"] = True
            with patch("src.api.auth.is_sso_enabled", return_value=True), patch("src.api.auth.init_sso_client"):
                html = client.get("/account").get_data(as_text=True)
        finally:
            db.session.delete(db.session.get(User, user.id))
            db.session.commit()
    form = re.search(r'<form method="POST" action="/auth/sso/unlink">(.*?)</form>', html, re.S)
    assert form, "the unlink form is not in the page"
    controls = re.findall(r"<(?:button|input)\b[^>]*>", form.group(1))
    assert len(controls) == 2, controls
    assert 'type="hidden"' in controls[0] and 'name="csrf_token"' in controls[0]
    button = controls[1]
    assert button.startswith("<button") and "data-confirm-sso-unlink" in button
    assert 'type="button"' in button
    # Nothing in the form sends it: no submit control, no inline handler.
    assert not re.search(r'type="(?:submit|image)"', form.group(1))
    assert not re.search(r"\son\w+=", form.group(1))
    # The page script asks first and sends the button's form on "yes" only.
    source = open(os.path.join(ROOT, "static", "js", "account", "main.js"), encoding="utf-8").read()
    start = source.index("document.querySelectorAll('[data-confirm-sso-unlink]')")
    handler = source[start:source.index("document.addEventListener('DOMContentLoaded'", start)]
    assert "const form = button.form;" in handler and "confirmDialog({" in handler
    assert ".then((ok) => { if (ok && form) form.submit(); });" in handler
    assert handler.count("submit(") == 1


WORKER_SCRIPT = re.compile(r'<script src="/static/js/service-worker-client\.js\?v=[^"]+"( data-register)?></script>')


def _worker_scripts(html):
    """The service worker client tags of a rendered page: True where it registers."""
    return [bool(m.group(1)) for m in WORKER_SCRIPT.finditer(html)]


@pytest.mark.parametrize("path", ["/", "/account", "/admin", "/inquire"])
def test_signed_in_pages_register_the_service_worker(english_client, path):
    with patch("src.app.ENABLE_INQUIRE_MODE", True), patch("src.api.inquire.ENABLE_INQUIRE_MODE", True):
        response = english_client.get(path)
    assert response.status_code == 200, path
    assert _worker_scripts(response.get_data(as_text=True)) == [True], path


def test_the_group_management_page_registers_the_service_worker():
    with _signed_in_client("en", is_admin=False) as client, \
            patch("src.api.groups.can_create_groups", return_value=True):
        response = client.get("/group-management")
    assert response.status_code == 200
    assert _worker_scripts(response.get_data(as_text=True)) == [True]


def test_the_sign_in_page_loads_the_worker_client_without_registering():
    """The client script clears what a sign-out left behind; it registers no worker."""
    response = app.test_client().get("/login")
    assert response.status_code == 200
    assert _worker_scripts(response.get_data(as_text=True)) == [False]


def test_public_pages_do_not_load_the_service_worker_client(shared_recording):
    with patch("src.api.auth.registration_enabled", return_value=True):
        register = app.test_client().get("/register")
    share = app.test_client().get(f"/share/{shared_recording[2]}")
    for response in (register, share):
        assert response.status_code == 200
        assert "service-worker-client.js" not in response.get_data(as_text=True)


def test_only_the_client_script_registers_a_worker():
    """One place registers, with scope /; nothing registers /static/sw.js."""
    hits = []
    for top in ("templates", os.path.join("static", "js")):
        for d, _, fs in os.walk(os.path.join(ROOT, top)):
            for f in fs:
                if f.endswith((".html", ".js")) and not f.endswith(".test.js") and "vendor" not in d:
                    text = open(os.path.join(d, f), encoding="utf-8").read()
                    if "serviceWorker.register" in text or "sw.register(" in text:
                        hits.append(f)
                    assert "'/static/sw.js" not in text and "`/static/sw.js" not in text, f
    assert hits == ["service-worker-client.js"]


THEME_INCLUDE = "{% include 'includes/theme_bootstrap.html' %}"
THEME_ACCOUNT_INCLUDE = "{% include 'includes/theme_account.html' %}"


@pytest.mark.parametrize("page", PAGES)
def test_theme_is_applied_before_first_paint(page):
    """Each page sets the dark/theme classes in <head>, before any stylesheet.

    On a page whose theme was set only by Vue after mounting, the first paint
    was light, and the body's color transition then faded it to dark.
    """
    html = _read(page)
    head = html.split("</head>")[0]
    applies = (THEME_INCLUDE in head or THEME_ACCOUNT_INCLUDE in head
               or re.search(r"classList\.(add|toggle)\('dark'", head))
    assert applies, f"{page}: no theme script in <head>"
    for include in (THEME_INCLUDE, THEME_ACCOUNT_INCLUDE):
        if include in head:
            first_css = head.find('rel="stylesheet"')
            assert first_css == -1 or head.find(include) < first_css, f"{page}: {include} after a stylesheet"


def test_one_apply_theme_definition_is_shared_by_every_page():
    """The page-level light/dark and colour-scheme switch is defined once.

    Every page used to carry an inline copy and call it there, so the copies
    drifted apart in comments alone. The definition lives in
    includes/theme_account.html, which every page includes first in <head>.
    """
    defining = []
    for dirpath, _, files in os.walk(TEMPLATES):
        for name in files:
            if not name.endswith(".html"):
                continue
            path = os.path.join(dirpath, name)
            if "function applyTheme(" in open(path, encoding="utf-8").read():
                defining.append(os.path.relpath(path, TEMPLATES))
    assert sorted(defining) == ["includes/theme_account.html"]
    for page in PAGES:
        assert THEME_ACCOUNT_INCLUDE in _read(page), page


@pytest.mark.parametrize("path", ["/", "/inquire"])
def test_scripts_follow_the_stylesheets(english_client, path):
    """No external script blocks the parser before the stylesheets are known.

    While such a script was loading, some browsers painted the default white
    canvas, which showed as a white flash before a dark page.
    """
    with patch("src.app.ENABLE_INQUIRE_MODE", True), patch("src.api.inquire.ENABLE_INQUIRE_MODE", True):
        html = english_client.get(path).get_data(as_text=True)
    head = html.split("</head>")[0]
    last_css = max(m.start() for m in re.finditer(r'rel="stylesheet"', head))
    early = [m.group(0) for m in re.finditer(r"<script[^>]*\ssrc=[^>]*>", head) if m.start() < last_css]
    assert not early, f"{path}: before the last stylesheet: {early}"


def test_main_page_has_one_loading_screen_in_the_theme_colours(english_client):
    """The main page had a second loading screen in Tailwind gray-800 (navy),
    shown on every load until the app mounted. The theme-coloured overlay
    (includes/loading_overlay.html) is the only loading screen."""
    html = english_client.get("/").get_data(as_text=True)
    assert 'id="loader"' not in html
    assert html.count("document.documentElement.classList.add('app-loading')") == 1


def test_loading_overlay_hides_the_page_from_the_first_paint():
    """The hiding class is set on <html> in <head>, not by a timer on <body>.

    The 8 second fallback and the reload offer of an app whose script fails
    are tested in the browser (tests/e2e/test_startup_ui.py). The first paint
    and an app that never mounts are not observable there.
    """
    overlay = _read("includes/loading_overlay.html")
    assert "document.documentElement.classList.add('app-loading')" in overlay
    assert "html.app-loading body > *:not(.app-loading-overlay)" in overlay
    # An app that has not mounted is not shown as raw template text.
    assert "if (document.querySelector('[v-cloak]')) {" in overlay
    assert "removeAttribute('v-cloak')" not in overlay


# --- Public share page ----------------------------------------------------------

@pytest.fixture
def shared_recording():
    """A recording with a public link, owned by a German-speaking user."""
    from src.models import Recording, Share
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        owner = User(username=f"ps_{s}", email=f"ps_{s}@local.test", password="x", ui_language="de")
        db.session.add(owner)
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Share page test", audio_path="/tmp/x.mp3", status="COMPLETED")
        db.session.add(rec)
        db.session.commit()
        share = Share(recording_id=rec.id, user_id=owner.id)
        db.session.add(share)
        db.session.commit()
        ids = (owner.id, rec.id, share.public_id)
    yield ids
    with app.app_context():
        Share.query.filter_by(recording_id=ids[1]).delete()
        db.session.delete(db.session.get(Recording, ids[1]))
        db.session.delete(db.session.get(User, ids[0]))
        db.session.commit()


def _bootstrap_value(html):
    """The embedded bootstrap value and its raw JSON text, decoded from the
    assignment (the block that carries it also sets the other globals)."""
    import json
    marker = "window.__I18N_BOOTSTRAP = "
    at = html.index(marker) + len(marker)
    data, end = json.JSONDecoder().raw_decode(html, at)
    return data, html[at:end]


def _bootstrap_payload(html):
    assert html.index("window.__I18N_BOOTSTRAP") < html.index("/static/js/i18n.js")
    return _bootstrap_value(html)[0]


def _bootstrap_locale(html):
    data = _bootstrap_payload(html)
    return data["locale"], set(data["translations"])


@pytest.mark.parametrize("accept, locale", [("fr-FR,fr;q=0.9", "fr"), ("pt", "pt-BR"), (None, "en")])
def test_public_share_page_follows_the_visitors_browser_language(shared_recording, accept, locale):
    """An anonymous visitor gets the Accept-Language locale, not the owner's."""
    headers = {"Accept-Language": accept} if accept else {}
    response = app.test_client().get(f"/share/{shared_recording[2]}", headers=headers)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _bootstrap_locale(html) == (locale, {locale})
    assert f'<html lang="{locale}"' in html


def test_public_share_page_uses_a_signed_in_viewers_language(german_client, shared_recording):
    response = german_client.get(f"/share/{shared_recording[2]}", headers={"Accept-Language": "fr"})
    assert response.status_code == 200
    assert _bootstrap_locale(response.get_data(as_text=True)) == ("de", {"de"})


def test_public_share_page_embeds_only_the_namespaces_it_uses(shared_recording):
    """A visitor with only a link does not get the whole app catalogue."""
    response = app.test_client().get(f"/share/{shared_recording[2]}")
    assert response.status_code == 200
    data = _bootstrap_payload(response.get_data(as_text=True))
    embedded = data["translations"]["en"]
    assert set(embedded) == set(SHARE_PAGE_I18N_NAMESPACES)
    assert "admin" not in embedded
    assert "inquire" not in embedded


def test_public_share_page_keeps_the_namespaces_and_keys_it_calls(shared_recording):
    response = app.test_client().get(f"/share/{shared_recording[2]}")
    embedded = _bootstrap_payload(response.get_data(as_text=True))["translations"]["en"]
    for namespace, keys in {
        "sharePage": ("subtitle", "follow", "builtWith", "pageTitle"),
        "tooltips": ("play", "pause", "mute", "unmute", "playbackSpeed", "followPlayerDisabled"),
        "buttons": ("copy", "close", "toggleTheme"),
        "findReplace": ("find", "previous", "next", "noMatches"),
        "messages": ("transcriptionCopied", "summaryCopied", "notesCopied"),
        "toast": ("dismiss",),
        "help": ("audioDeletedMessage",),
        "notes": ("title",),
        "attachments": ("title",),
        "common": ("download",),
        "fileSize": ("bytes", "kilobytes", "megabytes", "gigabytes", "terabytes"),
        "summary": ("title",),
        "transcription": ("title",),
        "speakerModal": ("volume",),
    }.items():
        assert namespace in embedded, namespace
        missing = [key for key in keys if key not in embedded[namespace]]
        assert not missing, (namespace, missing)


def test_a_namespace_missing_from_the_allowlist_does_not_break_the_share_page(shared_recording):
    with patch("src.api.shares.SHARE_PAGE_I18N_NAMESPACES", SHARE_PAGE_I18N_NAMESPACES | {"not_a_namespace"}):
        response = app.test_client().get(f"/share/{shared_recording[2]}")
    assert response.status_code == 200
    embedded = _bootstrap_payload(response.get_data(as_text=True))["translations"]["en"]
    assert "not_a_namespace" not in embedded
    assert set(embedded) == set(SHARE_PAGE_I18N_NAMESPACES)


def test_pages_without_a_namespace_allowlist_embed_the_full_catalogue(german_client):
    data = _bootstrap_payload(german_client.get("/account").get_data(as_text=True))
    assert data["locale"] == "de"
    assert data["translations"] == {"de": i18n_bootstrap("de")["translations"]["de"]}
    assert len(data["translations"]["de"]) == len(i18n_bootstrap("en")["translations"]["en"])


def _share_page_sources():
    """share.html, share-page.js and every module it imports, directly or not."""
    seen, todo = [], [os.path.join(ROOT, "static", "js", "share-page.js")]
    imports = re.compile(r"""(?:import|from)\s*\(?\s*['"](\.{1,2}/[^'"]+)['"]""")
    while todo:
        path = os.path.normpath(todo.pop())
        if path in seen:
            continue
        seen.append(path)
        source = open(path, encoding="utf-8").read()
        todo.extend(os.path.join(os.path.dirname(path), m.group(1)) for m in imports.finditer(source))
    return [os.path.join(ROOT, "templates", "share.html")] + seen


def test_the_share_page_allowlist_names_every_namespace_its_keys_use():
    """Each quoted key of en.json in the share page and its modules belongs to a
    namespace of SHARE_PAGE_I18N_NAMESPACES, or the page would show the raw key."""
    import json
    english = json.load(open(os.path.join(ROOT, "static", "locales", "en.json"), encoding="utf-8"))

    def is_key(path):
        node = english
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        return isinstance(node, str)

    literal = re.compile(r"""['"`]([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)['"`]""")
    used = {}
    for path in _share_page_sources():
        for key in literal.findall(open(path, encoding="utf-8").read()):
            if is_key(key):
                used.setdefault(key.split(".")[0], set()).add(os.path.relpath(path, ROOT))
    assert "sharePage" in used and "findReplace" in used, sorted(used)
    missing = {namespace: sorted(files) for namespace, files in used.items()
               if namespace not in SHARE_PAGE_I18N_NAMESPACES}
    assert not missing, f"add these namespaces to SHARE_PAGE_I18N_NAMESPACES: {missing}"


# --- Sign-in pages (server-side text) ----------------------------------------

@pytest.mark.parametrize("accept, locale", [("fr-FR,fr;q=0.9", "fr"), ("pt", "pt-BR"), (None, "en")])
@pytest.mark.parametrize("path, key", [("/login", "authPages.loginTitle"), ("/register", "authPages.createAccount")])
def test_sign_in_pages_follow_the_visitors_browser_language(path, key, accept, locale):
    """The forms are rendered on the server in the Accept-Language locale, so
    they read correctly without JavaScript."""
    from markupsafe import escape
    from src.utils.localization import translate
    headers = {"Accept-Language": accept} if accept else {}
    with patch.dict(os.environ, {"ALLOW_REGISTRATION": "true"}):
        response = app.test_client().get(path, headers=headers)
    assert response.status_code == 200, path
    html = response.get_data(as_text=True)
    assert f'<html lang="{locale}">' in html
    with app.test_request_context():
        heading = translate(key, locale)
    assert heading != key
    assert str(escape(heading)) in html
    # No catalog key leaks into the page as literal text.
    assert "authPages." not in html


@pytest.mark.parametrize("hours, expected", [("8", 8.0), ("inf", 8760.0), ("-inf", 0.0), ("nan", 8.0), ("soon", 8.0)])
def test_the_configuration_of_the_main_page_is_valid_json(english_client, monkeypatch, hours, expected):
    """Infinity and NaN are valid in the json module of Python, but not in JSON.parse."""
    import json

    def refuse(name):
        raise AssertionError(f"{name} is not JSON")

    monkeypatch.setenv("RECORDING_MAX_HOURS", hours)
    html = english_client.get("/").get_data(as_text=True)
    match = re.search(r'<script id="page-bootstrap" type="application/json">(.*?)</script>', html, re.S)
    assert match and "</" not in match.group(1)
    config = json.loads(match.group(1), parse_constant=refuse)
    assert config["recordingMaxHours"] == expected
    assert isinstance(config["liveText"], bool) and "live-text-worklet.js" in config["liveTextWorklet"]
