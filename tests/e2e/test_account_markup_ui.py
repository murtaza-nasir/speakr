"""Browser test of the account page's markup built in script (#692).

The cards and lists of the Speakers, Shares, Tags, Templates, API tokens and
Webhooks tabs are built with safeHtml (static/js/safe-html.js), which escapes
every value. The answers of their routes are replaced in the browser by
records whose names, titles, identifiers and dates hold markup and quotes. The
values must show as text, no attribute may gain a handler, and no script may
run, also in the dialogs built from those records (merge, delete, clear voice
profiles, change permissions, revoke). Each tab is then shown in the six UI
themes, light and dark.

A new API token's expiry, which the server sends as a UTC time without an
offset, is shown in the browser's time zone.

The rule editor of the automatic transcript corrections on the Prompt options
tab (#828): rules are added, edited, removed and saved with one request, a
wrong rule is marked on its row before anything is sent, a rule the server
refuses is marked on the row of the line it names, the rows fit a phone and
a right-to-left page, and the administrator's switch removes the section.
The number of corrections applied to a recording is shown with its details.

With SPEAKR_E2E_SHOTS set, screenshots are saved there, and the markup of
each tab in the default theme (light) is saved as account-markup-<tab>.html,
for comparing the rendered markup with that of another version.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, en, login, open_page, precondition_unmet  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
DESKTOP = {"width": 1400, "height": 900}
THEMES = ("default", "cards", "classic", "desk", "focus", "workspace")

# An image that fails to decode: an onerror handler that reached the DOM runs
XSS = '<img src="data:image/png;base64,AAAA" onerror="window.__xss692=(window.__xss692||0)+1">'
QUOTE = '" onmouseover="window.__xss692=1" x="'


def _data(hostile):
    """The records the routes answer with: hostile values, or plain ones."""
    v = (lambda plain, bad: bad) if hostile else (lambda plain, bad: plain)
    speakers = [
        {"id": v(901, f"901{QUOTE}"), "name": v("Dana Reyes", f"Dana {XSS}"), "use_count": 4,
         "created_at": "2026-03-01T10:00:00", "last_used": v("2026-03-05T10:00:00", XSS),
         "embedding_count": 2, "confidence_score": 0.85,
         "voice": {"sample_count": 2, "current_space_samples": 2, "variant_count": 1, "other_space_samples": 0}},
        {"id": 902, "name": v("Omar Haddad", f"Omar{QUOTE}"), "use_count": 1,
         "created_at": "2026-03-02T10:00:00", "last_used": "2026-03-02T11:00:00",
         "embedding_count": 0, "confidence_score": None},
    ]
    snippets = {"snippets": [
        {"recording_id": v(11, f"11{QUOTE}"), "recording_title": v("Budget review", XSS),
         "start_time": 1.5, "duration": 3},
    ]}
    shares = {
        "internal_sharing_enabled": True,
        "public_links": [{
            "id": v(31, f"31{QUOTE}"), "recording_id": v(12, f"12{QUOTE}"),
            "recording_title": v("Budget review", f"Budget {XSS}"), "public_id": v("abc123", f"abc{QUOTE}{XSS}"),
            "created_at": v("2026-03-04T09:00:00", XSS), "share_summary": True, "share_notes": False,
        }],
        "shared_by_me": [{
            "recording_id": v(13, f"13{QUOTE}"), "recording_title": v("Hiring plan", f"Hiring {XSS}"),
            "grantable": {"can_edit": True, "can_reshare": True},
            "recipients": [
                {"share_id": v(41, f"41{QUOTE}"), "username": v("lee", f"lee{XSS}"), "can_edit": False,
                 "can_reshare": False, "revocable": True, "permissions_editable": True,
                 "source": {"type": "manual"}},
                {"share_id": 42, "username": v("sam", f"sam{QUOTE}"), "can_edit": True, "can_reshare": False,
                 "revocable": False, "permissions_editable": False,
                 "source": {"type": "group_tag", "name": v("Finance", XSS)}},
            ],
        }],
        "shared_with_me": [{
            "recording_id": v(14, f"14{QUOTE}"), "recording_title": v("Roadmap", f"Roadmap {XSS}"),
            "owner_username": v("kim", f"kim{XSS}"), "created_at": v("2026-03-03T09:00:00", XSS),
            "can_edit": False, "can_reshare": False, "source": {"type": "manual"},
        }],
    }
    tokens = {"tokens": [
        {"id": v(51, f"51{QUOTE}"), "name": v("CI token", f"CI'); window.__xss692=1; ('{XSS}"),
         "created_at": "2026-03-01T10:00:00", "last_used_at": "2026-03-02T10:00:00",
         "expires_at": "2099-01-01T00:00:00", "revoked": False, "scopes": v(["full"], [XSS]),
         "sso_client_id": v(None, f"sso{XSS}"), "sso_client_name": v(None, f"Portal{XSS}")},
        {"id": 52, "name": "Laptop", "created_at": "2026-03-01T10:00:00", "last_used_at": None,
         "expires_at": None, "revoked": False, "scopes": ["full"], "sso_client_id": None},
    ]}
    tags = [{
        "id": v(61, f"61{QUOTE}"), "name": v("Finance", f"Fin {XSS}"), "color": v("#2563eb", f"#fff{QUOTE}"),
        "group_id": None, "can_edit": True, "protect_from_deletion": False, "retention_days": 30,
        "default_language": v("en", f"en{XSS}"), "default_min_speakers": 2, "default_max_speakers": 3,
        "naming_template_name": v("Meeting", XSS), "is_auto_process": True,
        "auto_process_folder_name": v("inbox", XSS), "recording_count": 3,
        "custom_prompt": v("Summarize decisions.", f"Prompt {XSS}"),
    }, {
        "id": 62, "name": "Team", "color": "#16a34a", "group_id": 5, "group_name": v("Ops", XSS),
        "can_edit": False, "auto_share_on_apply": True, "recording_count": 1, "custom_prompt": "",
    }]
    templates = [{"id": 71, "name": v("Minutes", f"Min {XSS}"), "description": v("Plain minutes", XSS),
                  "template": "{{text}}", "is_default": True}]
    webhooks = {"event_types": ["recording.completed", "recording.created"], "webhooks": [{
        "id": 81, "name": v("Zapier", f"Zap {XSS}"), "url": v("https://hooks.example.com/a", f"https://x.test/{XSS}"),
        "events": v(["recording.completed"], [XSS]), "enabled": True, "auto_paused": False,
        "consecutive_failures": 2, "last_delivery_at": "2026-03-05T10:00:00", "allow_http": False,
    }]}
    deliveries = {"deliveries": [{
        "id": 91, "event_type": v("recording.completed", XSS), "status": "failed", "response_status": 500,
        "error_message": v("HTTP 500", XSS), "created_at": "2026-03-05T10:00:00", "attempt_count": 2,
        "next_retry_at": "2026-03-05T10:10:00",
    }]}
    return {
        r"/speakers$": speakers,
        r"/speakers/[^/]+/snippets": snippets,
        r"/api/shares/overview$": shares,
        r"/api/tokens$": tokens,
        r"/api/tags$": tags,
        r"/api/transcript-templates$": templates,
        r"/api/v1/webhooks$": webhooks,
        r"/api/v1/webhooks/\d+/deliveries": deliveries,
    }


class Account:
    """The signed-in admin on /account, with the tab routes answered by the test."""

    def __init__(self, browser, hostile, timezone_id="UTC"):
        self.context = browser.new_context(viewport=DESKTOP, locale="en-US", timezone_id=timezone_id,
                                           service_workers="block")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        for pattern, body in _data(hostile).items():
            self.page.route(re.compile(r"^[^?]*" + pattern.rstrip("$") + r"(\?.*)?$"), self._answer(body))

    @staticmethod
    def _answer(body):
        def handler(route):
            if route.request.method != "GET":
                return route.fulfill(status=200, content_type="application/json", body="{}")
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        return handler

    def csrf(self):
        return self.page.locator("meta[name=csrf-token]").first.get_attribute("content")

    def api(self, method, path, data=None):
        headers = {"X-CSRFToken": self.csrf(), "Content-Type": "application/json"}
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers,
                                       data=json.dumps(data) if data is not None else None)

    def open(self):
        open_page(self.page, self.problems, BASE, "/account", settle_ms=800)

    def tab(self, name, ready):
        self.page.locator(f"#tab-{name}").click()
        self.page.locator(ready).first.wait_for(state="visible", timeout=15000)
        self.page.wait_for_timeout(300)

    def no_script_ran(self, step):
        page = self.page
        page.wait_for_timeout(300)
        assert page.evaluate("() => window.__xss692") is None, f"{step}: injected script ran"
        handlers = page.evaluate("""() => [...document.querySelectorAll('*')].filter(el =>
            [...el.attributes].some(a => /^on/i.test(a.name) && /__xss692/.test(a.value))).length""")
        assert handlers == 0, f"{step}: {handlers} elements with an injected handler"
        injected = page.evaluate("""() => [...document.querySelectorAll('*')].filter(el =>
            el.hasAttribute('onmouseover')).length""")
        assert injected == 0, f"{step}: an attribute value broke out of its quotes"

    def shows(self, selector, text):
        inner = self.page.locator(selector).first.inner_text()
        assert text in inner, f"{text!r} not shown as text in {selector}: {inner[:300]!r}"

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"), full_page=True)

    def dump(self, name, selector):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            html = self.page.locator(selector).first.evaluate("el => el.innerHTML")
            with open(os.path.join(SHOTS, f"account-markup-{name}.html"), "w", encoding="utf-8") as f:
                f.write(html)

    def close(self):
        self.context.close()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


def test_values_render_as_text_on_every_tab(browser):
    account = Account(browser, hostile=True)
    page = account.page
    try:
        account.open()
        bad = "onerror="

        account.tab("speakers", "#speakersTabGrid [data-speaker-id]")
        account.shows("#speakersTabGrid", "Dana <img")
        account.no_script_ran("speakers")
        page.locator("#speakersTabGrid .view-snippets-btn").first.click()
        page.locator("#speakersTabGrid .snippet-audio").first.wait_for(state="attached", timeout=10000)
        title = page.locator("#speakersTabGrid .snippets-content [title]").first.get_attribute("title")
        assert bad in title and title.startswith("<img")
        account.no_script_ran("snippets")
        for box in page.locator("#speakersTabGrid .speaker-select-checkbox").all():
            box.check()
        for button, dialog, listing in (("bulk-merge-btn", "#mergeSpeakersModal", "#mergeSpeakersList"),
                                         ("bulk-delete-btn", "#deleteSelectedSpeakersModal", "#deleteSelectedSpeakersList"),
                                         ("bulk-clear-btn", "#clearVoiceProfilesModal", "#clearVoiceProfilesList")):
            page.locator(f".{button}:visible").first.click()
            page.locator(dialog).wait_for(state="visible", timeout=5000)
            account.shows(listing, "Dana <img")
            account.shows(listing, "Omar\"")
            account.no_script_ran(button)
            page.evaluate("(id) => document.querySelector(id).classList.add('hidden')", dialog)

        account.tab("shares", "#shares-container section")
        container = "#shares-container"
        for text in ("Budget <img", "Hiring <img", "Roadmap <img", "lee<img", "kim<img"):
            account.shows(container, text)
        # The dates that are not dates show as the text they are (formatInstant)
        assert page.locator(container).inner_text().count("<img src=\"data:image/png") >= 2
        link = page.locator(f"{container} .share-link-input").input_value()
        assert link.endswith(f"share/abc{QUOTE}{XSS}")
        account.no_script_ran("shares")
        page.locator(f"{container} .change-permissions-btn").first.click()
        page.locator(f"{container} .permission-editor").wait_for(state="visible", timeout=5000)
        account.no_script_ran("permission editor")
        page.locator(f"{container} .revoke-internal-btn").first.click()
        account.no_script_ran("revoke confirmation")

        account.tab("organize", "#tagsGrid > *")
        account.shows("#tagsGrid", "Fin <img")
        account.shows("#tagsGrid", XSS + ": Team")
        account.no_script_ran("tags")
        page.locator("#tagsGrid .toggle-prompt-btn").first.click()
        account.shows("#tagsGrid .prompt-content", "Prompt <img")

        account.tab("templates", "#templatesList > *")
        account.shows("#templatesList", "Min <img")
        account.no_script_ran("templates")

        account.tab("tokens", "#activeTokensList > *")
        account.shows("#activeTokensList", "CI'); window.__xss692=1;")
        account.no_script_ran("tokens")
        # The revoke button passes the name as data: the app's dialog shows it as text
        page.locator("#activeTokensList .revoke-token-btn").first.click()
        message = page.locator(".app-dialog__message")
        message.wait_for(state="visible", timeout=5000)
        assert "CI'); window.__xss692=1; ('<img" in message.inner_text()
        page.keyboard.press("Escape")
        account.no_script_ran("token revoke")

        account.tab("webhooks", "#webhook-list [data-webhook-id]")
        account.shows("#webhook-list", "Zap <img")
        account.shows("#webhook-list", "https://x.test/<img")
        page.locator('#webhook-list [data-action="deliveries"]').first.click()
        page.locator("#webhook-list [data-replay]").first.wait_for(state="visible", timeout=5000)
        account.shows("#webhook-list [data-deliveries-list]", "<img")
        account.no_script_ran("webhooks")
        page.locator("#webhook-create-btn").click()
        account.no_script_ran("webhook dialog")

        check_common(page, account.problems, "/account (hostile values)")
    finally:
        account.close()


def test_a_new_tokens_expiry_is_shown_in_local_time(browser):
    # Chicago is six hours behind UTC in January
    account = Account(browser, hostile=False, timezone_id="America/Chicago")
    page = account.page

    def create(route):
        if route.request.method != "POST":
            return route.fallback()
        route.fulfill(status=201, content_type="application/json", body=json.dumps({
            "id": 53, "name": "Expiry", "token": "spk_test", "created_at": "2029-10-17T12:00:00",
            "last_used_at": None, "expires_at": "2030-01-15T12:00:00", "revoked": False, "scopes": ["full"]}))

    page.route(re.compile(r"/api/tokens$"), create)
    try:
        account.open()
        account.tab("tokens", "#activeTokensList > *")
        page.locator("#createTokenBtn").click()
        page.locator("#tokenNameInput").fill("Expiry")
        page.locator("#submitCreateTokenBtn").click()
        info = page.locator("#newTokenInfo")
        info.wait_for(state="visible", timeout=5000)
        # Chromium puts a narrow no-break space before AM
        shown = info.inner_text().replace("\u202f", " ")
        assert "1/15/2030 6:00:00 AM" in shown, shown
    finally:
        account.close()


# The tab, the element that holds its markup, and what shows it has loaded
TABS = (
    ("speakers", "#speakersTabGrid", "#speakersTabGrid [data-speaker-id]"),
    ("shares", "#shares-container", "#shares-container section"),
    ("organize", "#tagsGrid", "#tagsGrid > *"),
    ("templates", "#templatesList", "#templatesList > *"),
    ("tokens", "#activeTokensList", "#activeTokensList > *"),
    ("webhooks", "#webhook-list", "#webhook-list [data-webhook-id]"),
)


@pytest.mark.parametrize("theme", THEMES)
def test_the_tabs_in_every_theme(browser, theme):
    account = Account(browser, hostile=False)
    page = account.page
    page.goto(f"{BASE}/account")
    saved = page.evaluate(
        "() => [document.documentElement.dataset.uiTheme || 'default', document.documentElement.classList.contains('dark')]")
    try:
        assert account.api("POST", "/api/user/preferences", {"ui_theme": theme}).ok
        for mode in ("light", "dark"):
            assert account.api("POST", "/api/user/preferences", {"dark_mode": mode == "dark"}).ok
            page.evaluate("(dark) => localStorage.setItem('darkMode', dark)", "true" if mode == "dark" else "false")
            account.open()
            assert page.locator("html").get_attribute("data-ui-theme") == theme
            for name, holder, ready in TABS:
                account.tab(name, ready)
                if name == "speakers":
                    page.locator("#speakersTabGrid .view-snippets-btn").first.click()
                    page.locator("#speakersTabGrid .snippet-audio").first.wait_for(state="attached", timeout=10000)
                if name == "webhooks":
                    page.locator('#webhook-list [data-action="deliveries"]').first.click()
                    page.locator("#webhook-list [data-replay]").first.wait_for(state="visible", timeout=5000)
                account.no_script_ran(f"{theme} {mode} {name}")
                if theme == "default" and mode == "light":
                    account.dump(name, holder)
                account.shot(f"account-markup-{theme}-{mode}-{name}")
            body = page.inner_text("body")
            assert "${" not in body, f"{theme} {mode}: template text left in the page"
            assert not account.problems.errors, f"{theme} {mode}: {account.problems.errors}"
    finally:
        account.api("POST", "/api/user/preferences", {"ui_theme": saved[0], "dark_mode": saved[1]})
        account.close()


# --- Automatic transcript corrections (#828) ------------------------------------
#
# The rule editor of Account > Prompt options: rows of "Transcribed as" and
# "Replace with". The rules are sent with the form of the tab as text, one
# "original => replacement" per line, in the hidden field.

RULES = "#correctionRulesList .rule-row"


class Rules:
    """The signed-in admin on the Prompt options tab, with the saves counted."""

    def __init__(self, browser, viewport=DESKTOP):
        self.context = browser.new_context(viewport=viewport, locale="en-US", service_workers="block")
        self.page = self.context.new_page()
        self.posts = []
        self.page.on("request", lambda request: self.posts.append(request) if self._is_save(request) else None)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.open()
        self.before = self.stored()
        self.hotwords = self.page.locator("#transcription_hotwords").input_value()

    @staticmethod
    def _is_save(request):
        return request.method == "POST" and request.url == f"{BASE}/account"

    def open(self):
        # Another page first: a change of the hash alone does not load the page again.
        self.page.goto("about:blank")
        self.page.goto(f"{BASE}/account#prompts", wait_until="networkidle")
        self.page.locator("#correctionRulesAdd").wait_for(state="visible", timeout=15000)

    def stored(self):
        return self.page.locator("#transcription_corrections").input_value()

    def rows(self):
        return self.page.locator(RULES)

    def field(self, index, side):
        return self.rows().nth(index).locator(f'[data-rule-side="{side}"]')

    def values(self):
        return [(self.field(i, "original").input_value(), self.field(i, "replacement").input_value())
                for i in range(self.rows().count())]

    def error(self, index):
        return self.rows().nth(index).locator(".rule-row__error")

    def add(self, original, replacement):
        self.page.locator("#correctionRulesAdd").click()
        index = self.rows().count() - 1
        self.field(index, "original").fill(original)
        self.field(index, "replacement").fill(replacement)
        return index

    def clear(self):
        while self.rows().count():
            self.rows().first.locator("[data-rule-remove]").click()

    def click_save(self):
        self.page.locator('button[form="customPromptsForm"]').click()

    def save(self):
        """One click on "Save settings": the answer of the one request it sends."""
        count = len(self.posts)
        with self.page.expect_response(lambda reply: self._is_save(reply.request)) as saved:
            self.click_save()
        response = saved.value
        response.finished()
        playwright_api.expect(self.page.locator('button[form="customPromptsForm"]')).to_be_enabled()
        assert len(self.posts) == count + 1, "one click sent more than one request"
        return response

    def restore(self):
        """Put the saved rules and hotwords back as they were, through the page."""
        try:
            self.page.unroute_all()
            self.open()
            self.clear()
            for line in filter(None, self.before.split("\n")):
                self.add(*[part.strip() for part in line.split("=>", 1)])
            self.page.locator("#transcription_hotwords").fill(self.hotwords)
            assert self.save().status == 200, "could not restore the rules"
        finally:
            self.context.close()


def test_correction_rules_are_added_edited_removed_and_saved_with_one_request(browser):
    rules = Rules(browser)
    page = rules.page
    try:
        rules.clear()
        playwright_api.expect(page.locator("#correctionRulesEmpty")).to_be_visible()
        playwright_api.expect(page.locator("#correctionRulesHead")).to_be_hidden()
        playwright_api.expect(page.locator("#correctionRulesCount")).to_have_text("0 of 100 rules")

        # The first rule with the button, the second with Enter in the last row.
        rules.add("Acme Labz", "Acme Labs")
        playwright_api.expect(page.locator("#correctionRulesEmpty")).to_be_hidden()
        rules.field(0, "replacement").press("Enter")
        playwright_api.expect(rules.rows()).to_have_count(2)
        playwright_api.expect(rules.field(1, "original")).to_be_focused()
        assert not rules.posts, "Enter in a rule sent the form"
        page.keyboard.type("Kora Lin")
        page.keyboard.press("Tab")
        playwright_api.expect(rules.field(1, "replacement")).to_be_focused()
        page.keyboard.type("Cora Lin")
        page.keyboard.press("Tab")
        playwright_api.expect(rules.rows().nth(1).locator("[data-rule-remove]")).to_be_focused()
        playwright_api.expect(page.locator("#correctionRulesCount")).to_have_text("2 of 100 rules")
        # Enter in an empty last row adds no further one.
        rules.field(1, "replacement").press("Enter")
        rules.field(2, "original").press("Enter")
        playwright_api.expect(rules.rows()).to_have_count(3)

        # Every field has a name, and the remove buttons name their rule.
        assert rules.field(1, "original").get_attribute("aria-label") == "Transcribed as, rule 2"
        assert rules.field(1, "replacement").get_attribute("aria-label") == "Replace with, rule 2"
        assert rules.field(1, "original").get_attribute("dir") == "auto"
        assert page.locator(f'label[for="{rules.field(1, "original").get_attribute("id")}"]').count() == 1
        assert rules.rows().nth(1).locator("[data-rule-remove]").get_attribute("aria-label") == "Remove rule 2"

        # The other fields of the tab are saved by the same request.
        page.locator("#transcription_hotwords").fill("Acme Labs, Northwind")
        assert rules.save().status == 200
        page.get_by_text(en("account.savedSuccess"), exact=True).first.wait_for(state="visible")
        rules.open()
        assert rules.stored() == "Acme Labz => Acme Labs\nKora Lin => Cora Lin"
        assert rules.values() == [("Acme Labz", "Acme Labs"), ("Kora Lin", "Cora Lin")]
        assert page.locator("#transcription_hotwords").input_value() == "Acme Labs, Northwind"
        playwright_api.expect(page.locator("#correctionRulesCount")).to_have_text("2 of 100 rules")

        # Edit one rule, remove the other.
        rules.field(1, "replacement").fill("Cora Lynn")
        rules.rows().first.locator("[data-rule-remove]").click()
        playwright_api.expect(rules.field(0, "original")).to_be_focused()
        assert rules.save().status == 200
        rules.open()
        assert rules.values() == [("Kora Lin", "Cora Lynn")]

        # Without rules the field is empty, which turns the corrections off.
        rules.clear()
        playwright_api.expect(page.locator("#correctionRulesAdd")).to_be_focused()
        assert rules.save().status == 200
        rules.open()
        assert rules.stored() == "" and rules.rows().count() == 0
    finally:
        rules.restore()


def test_a_wrong_correction_rule_is_marked_on_its_row_and_nothing_is_sent(browser):
    rules = Rules(browser)
    page = rules.page
    try:
        rules.clear()
        rules.add("Kora Lin", "Cora Lin")
        duplicate = rules.add("Kora Lin", "K. Lin")
        # The problem shows when the row is left, and the button pressed meanwhile still works.
        page.locator("#correctionRulesAdd").click()
        playwright_api.expect(rules.rows()).to_have_count(3)
        playwright_api.expect(rules.error(duplicate)).to_have_text(en("account.correctionsErrorDuplicate"))
        assert rules.field(duplicate, "original").get_attribute("aria-invalid") == "true"
        assert rules.field(duplicate, "replacement").get_attribute("aria-invalid") == "false"
        playwright_api.expect(rules.error(0)).to_be_hidden()

        # Saving is refused before a request: the row gets the focus, a toast says why.
        rules.click_save()
        page.get_by_text(en("account.correctionsErrorFix"), exact=True).first.wait_for(state="visible")
        playwright_api.expect(rules.field(duplicate, "original")).to_be_focused()
        page.wait_for_timeout(500)
        assert not rules.posts, "a wrong rule was sent"

        # The mark goes as soon as the row is right.
        rules.field(duplicate, "original").fill("Kora Lynn")
        playwright_api.expect(rules.error(duplicate)).to_be_hidden()
        assert rules.field(duplicate, "original").get_attribute("aria-invalid") == "false"

        # One empty side, the separator of the stored text, and a side over 120 characters.
        rules.field(2, "original").fill("Acme")
        rules.field(0, "replacement").fill("Cora => Lin")
        rules.field(duplicate, "replacement").fill("x" * 121)
        rules.click_save()
        playwright_api.expect(rules.error(0)).to_have_text(en("account.correctionsErrorSeparator"))
        playwright_api.expect(rules.error(duplicate)).to_have_text(
            en("account.correctionsErrorTooLong").replace("{{max}}", "120"))
        playwright_api.expect(rules.error(2)).to_have_text(en("account.correctionsErrorIncomplete"))
        assert rules.field(2, "replacement").get_attribute("aria-invalid") == "true"
        playwright_api.expect(rules.field(0, "replacement")).to_be_focused()
        page.wait_for_timeout(500)
        assert not rules.posts

        # Corrected, the rules are saved; the empty row is not part of them.
        rules.field(0, "replacement").fill("Cora Lin")
        rules.field(duplicate, "replacement").fill("Cora Lynn")
        rules.field(2, "original").fill("")
        assert rules.save().status == 200
        assert rules.stored() == "Kora Lin => Cora Lin\nKora Lynn => Cora Lynn"
    finally:
        rules.restore()


@pytest.mark.parametrize("width,height", [(1400, 900), (390, 844)])
def test_a_failure_shows_the_toast_of_the_app_clear_of_the_header(browser, width, height):
    """The account page shows the toasts of the main page (toast.js): at the
    bottom, never over the buttons of the header, an error until it is closed."""
    rules = Rules(browser, {"width": width, "height": height})
    page = rules.page
    try:
        rules.clear()
        rules.add("Acme", "")
        rules.click_save()
        toast = page.locator("#toastContainer .toast--error")
        playwright_api.expect(toast).to_have_count(1)
        playwright_api.expect(toast.locator(".toast__body")).to_have_text(en("account.correctionsErrorFix"))
        assert toast.get_attribute("role") == "alert"
        page.wait_for_timeout(500)  # the entry transition
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"account-toast-{width}.png"))
        box = toast.bounding_box()
        # Above the bar with the Save button, which an error would block until it is closed
        footer = page.locator("#content-prompts .tab-footer").bounding_box()
        assert box["y"] > height / 2 and box["y"] + box["height"] <= footer["y"]
        assert box["x"] >= 0 and box["x"] + box["width"] <= width

        # The same failure again is counted, not stacked.
        rules.click_save()
        playwright_api.expect(toast).to_have_count(1)
        playwright_api.expect(toast.locator(".toast__count")).to_be_visible()

        page.wait_for_timeout(3500)
        playwright_api.expect(toast).to_be_visible()
        toast.locator(".toast__close").click()
        playwright_api.expect(toast).to_have_count(0)
        assert not rules.posts, "a wrong rule was sent"
    finally:
        rules.restore()


def test_a_correction_rule_the_server_refuses_is_marked_on_its_row(browser):
    """The server repeats the checks. Its answer names the line; the page
    shows the message on that row and keeps the edit."""
    rules = Rules(browser)
    page = rules.page
    try:
        rules.clear()
        rules.add("Acme Labz", "Acme Labs")
        rules.page.locator("#correctionRulesAdd").click()      # an empty row is no line of the stored text
        rules.add("Kora Lin", "Cora Lin")
        message = "Check correction rule 2."

        def refuse(route):
            if route.request.method != "POST":
                return route.fallback()
            route.fulfill(status=400, content_type="application/json", body=json.dumps(
                {"success": False, "error": message, "field": "transcription_corrections", "line": 2}))

        page.route(f"{BASE}/account", refuse)
        assert rules.save().status == 400
        playwright_api.expect(rules.error(2)).to_have_text(message)
        playwright_api.expect(rules.field(2, "original")).to_be_focused()
        assert rules.field(2, "original").get_attribute("aria-invalid") == "true"
        assert page.get_by_text(en("account.savedSuccess"), exact=True).count() == 0
        assert rules.values() == [("Acme Labz", "Acme Labs"), ("", ""), ("Kora Lin", "Cora Lin")]
        rules.field(2, "original").fill("Kora Linn")
        playwright_api.expect(rules.error(2)).to_be_hidden()
        page.unroute(f"{BASE}/account", refuse)

        # The real server: a list it refuses is answered with the line, and nothing is stored.
        token = page.locator('#customPromptsForm [name=csrf_token]').input_value()
        reply = page.request.post(f"{BASE}/account", headers={"X-Requested-With": "XMLHttpRequest"}, form={
            "csrf_token": token, "summary_prompt": "", "transcription_corrections": "a => b\n\na => c"})
        assert reply.status == 400
        answer = reply.json()
        assert answer["field"] == "transcription_corrections" and answer["line"] == 3 and "3" in answer["error"]
        rules.open()
        assert rules.stored() == rules.before
    finally:
        rules.restore()


@pytest.mark.parametrize("width", [390, 1400])
def test_the_correction_rules_fit_a_phone_and_a_right_to_left_page(browser, width):
    rules = Rules(browser, viewport={"width": width, "height": 900})
    page = rules.page
    try:
        rules.clear()
        rules.add("Acme Labz", "Acme Labs")
        rules.add("Kora Lin", "K" * 121)
        page.locator("#corrections-title").click()
        playwright_api.expect(rules.error(1)).to_be_visible()
        for direction in ("ltr", "rtl"):
            page.evaluate("(direction) => { document.documentElement.dir = direction; }", direction)
            box = page.evaluate("""() => {
                const rect = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
                const row = document.querySelector('#correctionRulesList .rule-row');
                return {
                    section: rect(document.getElementById('transcript-corrections')),
                    original: rect(row.querySelector('[data-rule-side="original"]')),
                    replacement: rect(row.querySelector('[data-rule-side="replacement"]')),
                    remove: rect(row.querySelector('[data-rule-remove]')),
                    label: getComputedStyle(row.querySelector('.rule-row__label')).position,
                    scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                };
            }""")
            where = f"{width}px {direction}"
            assert box["scroll"] <= 0, f"{where}: the page scrolls sideways"
            for part in ("original", "replacement", "remove"):
                assert box[part]["left"] >= box["section"]["left"] - 1 and box[part]["right"] <= box["section"]["right"] + 1, \
                    f"{where}: {part} leaves the section"
            if width < 640:
                # Stacked, each under its label
                assert box["replacement"]["top"] >= box["original"]["bottom"], f"{where}: the fields are side by side"
                assert box["label"] == "static"
            else:
                assert abs(box["replacement"]["top"] - box["original"]["top"]) < 2, f"{where}: the fields are not in a line"
                first, second = ("original", "replacement") if direction == "ltr" else ("replacement", "original")
                assert box[first]["right"] <= box[second]["left"], f"{where}: the fields are in the wrong order"
                assert box["label"] == "absolute"
        page.evaluate("() => { document.documentElement.dir = 'ltr'; }")
    finally:
        rules.restore()


def test_the_admin_switch_removes_the_correction_rules_from_the_page(browser):
    """With transcript_corrections off in System settings the section is not
    on the page, the tab still saves, and the saved rules are kept."""
    rules = Rules(browser)
    page = rules.page

    def setting(value):
        token = page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
        reply = page.request.post(f"{BASE}/admin/settings", data=json.dumps({"key": "transcript_corrections", "value": value}),
                                  headers={"X-CSRFToken": token, "Content-Type": "application/json"})
        assert reply.ok, f"could not save the setting: HTTP {reply.status}"

    try:
        rules.clear()
        rules.add("Acme Labz", "Acme Labs")
        assert rules.save().status == 200
        setting("false")
        try:
            page.goto("about:blank")
            page.goto(f"{BASE}/account#prompts", wait_until="networkidle")
            page.locator("#transcription_hotwords").wait_for(state="visible", timeout=15000)
            assert page.locator("#transcript-corrections").count() == 0
            assert page.locator("#transcription_corrections").count() == 0
            page.locator("#transcription_hotwords").fill("Northwind")
            assert rules.save().status == 200
            page.get_by_text(en("account.savedSuccess"), exact=True).first.wait_for(state="visible")
        finally:
            setting("")      # an empty value: the default applies again
        rules.open()
        assert rules.values() == [("Acme Labz", "Acme Labs")]
        assert page.locator("#transcription_hotwords").input_value() == "Northwind"
    finally:
        rules.restore()


@pytest.mark.parametrize("count,text", [(3, "3 automatic corrections applied"), (1, "1 automatic correction applied"),
                                        (None, None), (0, None)])
def test_a_recording_shows_the_number_of_automatic_corrections(browser, count, text):
    """The count is stored when a recording is transcribed (tests/test_transcript_corrections.py).
    Here the answer of a seeded recording gets one, so nothing is stored."""
    context = browser.new_context(viewport=DESKTOP, locale="en-US", service_workers="block")
    page = context.new_page()
    try:
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = page.request.get(f"{BASE}/api/recordings?per_page=50").json()["recordings"]
        if not listing:
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        rid = listing[0]["id"]

        def recording(route):
            if route.request.method != "GET":
                return route.fallback()
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), "transcript_corrections_applied": count})

        page.route(re.compile(rf"/api/recordings/{rid}$"), recording)
        page.goto(f"{BASE}/recordings/{rid}", wait_until="networkidle")
        row = page.locator("[data-meta-row]")
        row.wait_for(state="visible", timeout=15000)
        facts = row.locator("[data-meta-fact]")
        playwright_api.expect(facts.first).to_be_visible()
        if text:
            playwright_api.expect(facts.filter(has_text=text)).to_have_count(1)
            playwright_api.expect(facts.filter(has_text=text)).to_be_visible()
        else:
            assert "correction" not in row.inner_text().lower()
    finally:
        context.close()
