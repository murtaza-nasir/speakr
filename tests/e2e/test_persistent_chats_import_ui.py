"""Browser test of importing legacy tab chats into saved Ambrose chats.

With saved chats enabled, finished local tab threads seeded in
sessionStorage (`speakr.chatThreads.v1.<userId>`) are offered for import
the first time a recording chat opens in the tab: a modal asks to save,
keep them in this tab, or never ask again. Saving uploads only finished
question and answer pairs through POST /api/chats/import, removes the
imported local threads, and opens the imported chat. A partial failure
keeps the failed threads local and says so exactly. Keeping them in this
tab suppresses the modal and banner for the tab session, and "Don't ask
again" suppresses the prompt in this browser, while the Chats list keeps
an "Import from this tab" action. With persistence off nothing is offered.

Every page fails on a JavaScript error, an unexpected same-origin
response of 400 or higher and template text left in the page
(tests/e2e/browser_checks.py). The import itself needs no language model.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
WAIT = 30000

MISSING_RID = 999999


def lex(key, **params):
    text = en(key)
    for name, value in params.items():
        text = text.replace("{{" + name + "}}", str(value))
    return text


def open_panel(page):
    panel = page.locator(".floating-chat-panel")
    page.wait_for_function("""() => {
        const p = document.querySelector('.floating-chat-panel');
        const f = document.querySelector('.floating-chat-fab');
        return (p && p.getClientRects().length) || (f && f.getClientRects().length);
    }""", timeout=WAIT)
    if not panel.count() or not panel.is_visible():
        page.locator(".floating-chat-fab").click()
    panel.wait_for(state="visible", timeout=WAIT)
    return panel


def answer_import_dialog(page, action, count):
    """Answer the first-open import modal. Must run before any FAB click."""
    dialog = page.locator("[data-app-dialog='confirm']")
    dialog.wait_for(state="visible", timeout=WAIT)
    assert en("chatHistory.import.title") in dialog.inner_text()
    body_key = "chatHistory.import.body" if count == 1 else "chatHistory.import.bodyPlural"
    assert lex(body_key, count=count) in dialog.inner_text()
    assert en("chatHistory.import.privacyNote") in dialog.inner_text()
    assert en("chatHistory.import.limitNote") in dialog.inner_text()
    save_key = "chatHistory.import.save" if count == 1 else "chatHistory.import.savePlural"
    assert dialog.locator("[data-app-dialog-confirm]").inner_text().strip() == lex(save_key, count=count)
    assert dialog.locator("[data-app-dialog-cancel]").inner_text().strip() == en("chatHistory.import.keep")
    assert dialog.locator("[data-app-dialog-alternate]").inner_text().strip() == en("chatHistory.import.dismiss")
    selector = {"save": "[data-app-dialog-confirm]",
                "keep": "[data-app-dialog-cancel]",
                "alternate": "[data-app-dialog-alternate]"}[action]
    dialog.locator(selector).click()
    dialog.wait_for(state="detached", timeout=WAIT)


def wait_toast(page, text):
    toast = page.locator("#toastContainer .toast-message", has_text=text).first
    toast.wait_for(state="visible", timeout=WAIT)
    return toast


def user_msg(content):
    return {"role": "user", "content": content}


def assistant_msg(content, **extra):
    message = {"role": "assistant", "content": content}
    message.update(extra)
    return message


def finished_thread(rid, question="Legacy question about the budget?",
                    answer="Legacy answer about the budget.", extra=(), input_text=""):
    sources = [{
        "n": 1, "kind": "segment", "segment_index": 0, "verified": True,
        "start_time": 1.5, "end_time": 4.0, "speaker": "Ada",
        "quote": "legacy-quoted-secret", "title": "LegacyTitleSecret",
        "html": "<p>legacy-html-secret</p>", "marker": "[legacy-marker-secret]",
    }]
    return {
        "key": str(rid), "recordingId": rid, "title": "Legacy thread", "lastUsed": 1,
        "input": input_text,
        "messages": [user_msg(question),
                     assistant_msg(answer, html="<p>legacy-html-secret</p>", sources=sources),
                     *extra],
    }


def current_user_id(page):
    return page.evaluate(
        "() => JSON.parse(document.getElementById('page-bootstrap').textContent).currentUserId")


def ensure_app_uid(page):
    if not page.locator("#page-bootstrap").count():
        page.goto(f"{BASE}/")
        page.wait_for_load_state("load")
        page.locator("#page-bootstrap").wait_for(state="attached", timeout=WAIT)
    return current_user_id(page)


def seed_storage_on_neutral_page(page, uid, threads):
    """Clear import state and seed legacy threads from a page without app JS.

    The recording page's pagehide handler saves its (empty) thread map. Seeding
    and then reloading that page would be overwritten by the old page, so the
    seed is written on a static same-origin page before the app opens.
    """
    page.goto(f"{BASE}/static/robots.txt")
    page.wait_for_load_state("load")
    page.evaluate("""([uid, threads]) => {
        const prefixes = ['speakr.chatThreads.v1.', 'speakr.chatImportKept.', 'speakr.chatImportDismissed.',
                          'speakr.lastChat.', 'speakr.chatDraft.'];
        for (const store of [window.sessionStorage, window.localStorage]) {
            const keys = [];
            for (let i = 0; i < store.length; i += 1) {
                const k = store.key(i);
                if (k && prefixes.some((p) => k.startsWith(p))) keys.push(k);
            }
            keys.forEach((k) => store.removeItem(k));
        }
        sessionStorage.setItem('speakr.chatThreads.v1.' + uid, JSON.stringify({ threads }));
    }""", [uid, threads])


def stored_thread_ids(page):
    uid = current_user_id(page)
    raw = page.evaluate(
        "(uid) => sessionStorage.getItem('speakr.chatThreads.v1.' + uid)", uid)
    if not raw:
        return []
    doc = json.loads(raw)
    ids = []
    for thread in doc.get("threads", []):
        rid = thread.get("recordingId", thread.get("key"))
        ids.append(str(rid))
    return ids


def chat_list_response(rid):
    def matches(response):
        url = response.url
        return (response.request.method == "GET" and "/api/chats" in url
                and "kind=recording" in url and f"recording_id={rid}" in url)
    return matches


def wait_chat_ui(page, mobile=False):
    if mobile:
        page.locator("[data-phone-tab='chat']").wait_for(state="visible", timeout=WAIT)
    else:
        page.wait_for_function("""() => {
            const p = document.querySelector('.floating-chat-panel');
            const f = document.querySelector('.floating-chat-fab');
            return (p && p.getClientRects().length) || (f && f.getClientRects().length);
        }""", timeout=WAIT)
    page.wait_for_load_state("networkidle", timeout=WAIT)


def open_recording(page, problems, rid, expect_chats=True, mobile=False):
    # Leave an app page first so in-flight requests of the previous page do
    # not report errors for the new one. A static seeding page has no app JS.
    if not page.url.endswith("/static/robots.txt"):
        page.goto("about:blank")
        page.wait_for_timeout(300)
    problems.reset()
    if expect_chats:
        with page.expect_response(chat_list_response(rid), timeout=WAIT) as info:
            page.goto(f"{BASE}/recordings/{rid}")
        assert info.value.status == 200
    else:
        page.goto(f"{BASE}/recordings/{rid}")
    page.wait_for_load_state("load")
    wait_chat_ui(page, mobile=mobile)


def reload_recording(page, problems, rid, expect_chats=True, mobile=False):
    problems.reset()
    if expect_chats:
        with page.expect_response(chat_list_response(rid), timeout=WAIT) as info:
            page.reload()
        assert info.value.status == 200
    else:
        page.reload()
    page.wait_for_load_state("load")
    wait_chat_ui(page, mobile=mobile)


def seed_and_open(page, problems, rid, threads, expect_chats=True, mobile=False):
    uid = ensure_app_uid(page)
    seed_storage_on_neutral_page(page, uid, threads)
    open_recording(page, problems, rid, expect_chats=expect_chats, mobile=mobile)
    return uid


class ImportChats:
    def __init__(self, browser):
        self.browser = browser
        self.context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.request_urls = []
        self.page.on("request", lambda request: self.request_urls.append(request.url))
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items}
        self.rid = self.ids.get(TITLES[1])

    def api(self, method, path, data=None):
        headers = {"X-CSRFToken": self.page.locator("meta[name=csrf-token]").first.get_attribute("content")}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data)
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers, data=data)

    def json_api(self, method, path, data=None):
        response = self.api(method, path, data)
        return response.status, (response.json() if response.ok and response.text() else None)

    def chats(self, rid=None):
        rid = self.rid if rid is None else rid
        status, body = self.json_api("GET", f"/api/chats?kind=recording&recording_id={rid}&limit=50")
        assert status == 200, f"list chats: {status} {body}"
        return body.get("chats", [])

    def enable(self, on=True):
        response = self.api("POST", "/admin/settings",
                            {"key": "enable_persistent_chats", "value": "true" if on else "", "setting_type": "boolean"})
        assert response.ok, f"enable_persistent_chats: {response.status} {response.text()}"

    def delete_recording_chats(self):
        for existing in self.chats():
            self.api("DELETE", f"/api/chats/{existing['id']}")

    def setup(self):
        self.enable(True)
        self.delete_recording_chats()

    def cleanup(self):
        self.enable(True)
        self.delete_recording_chats()
        self.enable(False)

    def fresh_page_with_seed(self, threads, expect_chats=True):
        """Seed legacy threads from a neutral page, then open the recording."""
        return seed_and_open(self.page, self.problems, self.rid, threads, expect_chats=expect_chats)


@pytest.fixture(scope="module")
def chats():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        s = ImportChats(browser)
        if TITLES[1] not in s.ids:
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        s.setup()
        try:
            yield s
        finally:
            try:
                s.cleanup()
            finally:
                s.context.close()
                browser.close()


def test_first_open_save_imports_only_finished_messages(chats):
    page, problems = chats.page, chats.problems
    chats.delete_recording_chats()
    extra = [
        user_msg("Failed legacy question?"),
        assistant_msg("Failed legacy answer stays local.", failed=True),
        user_msg("Streaming legacy question?"),
        assistant_msg("Streaming legacy answer stays local.", streaming=True),
    ]
    incognito = {
        "key": "incognito", "recordingId": None, "title": "", "lastUsed": 2, "input": "",
        "messages": [user_msg("Incognito legacy question?"),
                     assistant_msg("Incognito legacy answer stays local.")],
    }
    chats.fresh_page_with_seed([
        finished_thread(chats.rid, extra=extra, input_text="draft-never-imported-secret"),
        incognito,
    ])

    # Answer the modal before any FAB click opens the panel.
    answer_import_dialog(page, "save", count=1)
    wait_toast(page, lex("chatHistory.import.success", count=1))

    assert str(chats.rid) not in stored_thread_ids(page)
    listed = chats.chats()
    assert len(listed) == 1, listed
    assert listed[0]["message_count"] == 2, listed
    status, body = chats.json_api("GET", f"/api/chats/{listed[0]['id']}")
    assert status == 200, body
    messages = body.get("messages") or (body.get("chat") or {}).get("messages") or []
    assert [m["role"] for m in messages] == ["user", "assistant"], messages
    assert messages[0]["content"] == "Legacy question about the budget?"
    assert messages[1]["content"] == "Legacy answer about the budget."
    raw = json.dumps(body)
    for secret in ("legacy-quoted-secret", "LegacyTitleSecret", "legacy-html-secret",
                   "legacy-marker-secret", "draft-never-imported-secret",
                   "Failed legacy answer stays local.", "Streaming legacy answer stays local.",
                   "Incognito legacy answer stays local."):
        assert secret not in raw, secret
    sources = messages[1].get("sources")
    if not isinstance(sources, list):
        sources = json.loads(messages[1].get("sources_json") or "[]")
    assert sources and sources[0].get("segment_index") == 0, sources
    for key in ("quote", "title", "html", "marker"):
        assert key not in sources[0], sources

    panel = open_panel(page)
    assert "Legacy answer about the budget." in panel.inner_text()
    assert panel.locator("[data-chat-import-banner]").count() == 0
    panel.locator("[data-chat-history-toggle]").click()
    drawer = panel.locator("[data-chat-drawer]")
    drawer.wait_for(state="visible", timeout=WAIT)
    assert drawer.locator("[data-chat-import-action]").count() == 0
    check_common(page, problems, "import save on first open")


def test_partial_import_keeps_failed_thread_and_drawer_action(chats):
    page, problems = chats.page, chats.problems
    chats.delete_recording_chats()
    chats.fresh_page_with_seed([
        finished_thread(chats.rid),
        finished_thread(MISSING_RID, question="Missing recording question?",
                        answer="Missing recording answer stays local."),
    ])

    answer_import_dialog(page, "save", count=2)
    toast = wait_toast(page, lex("chatHistory.import.partial", saved=1, total=2))
    text = toast.inner_text()
    assert lex("chatHistory.import.partial", saved=1, total=2) in text
    assert en("chatHistory.import.skippedRecording") in text
    assert en("chatHistory.errors.recording_not_found") in text

    ids = stored_thread_ids(page)
    assert str(MISSING_RID) in ids, ids
    assert str(chats.rid) not in ids, ids
    assert len(chats.chats()) == 1

    panel = open_panel(page)
    banner = panel.locator("[data-chat-import-banner]")
    banner.wait_for(state="visible", timeout=WAIT)
    assert en("chatHistory.import.banner") in banner.inner_text()
    dismiss = banner.locator("[data-chat-import-dismiss]")
    assert dismiss.get_attribute("aria-label") == en("chatHistory.close")
    assert dismiss.get_attribute("title") == en("chatHistory.close")
    dismiss.click()
    banner.wait_for(state="detached", timeout=WAIT)
    uid = current_user_id(page)
    assert page.evaluate(
        "(uid) => sessionStorage.getItem('speakr.chatImportKept.' + uid)", uid) == "1"
    panel.locator("[data-chat-history-toggle]").click()
    drawer = panel.locator("[data-chat-drawer]")
    drawer.wait_for(state="visible", timeout=WAIT)
    assert drawer.locator("[data-chat-import-action]").is_visible()
    check_common(page, problems, "partial import keeps failed thread")


def test_keep_in_this_tab_suppresses_prompt_and_drawer_action_still_imports(chats):
    page, problems = chats.page, chats.problems
    chats.delete_recording_chats()
    chats.fresh_page_with_seed([finished_thread(chats.rid)])

    answer_import_dialog(page, "keep", count=1)
    uid = current_user_id(page)
    kept = page.evaluate(
        "(uid) => sessionStorage.getItem('speakr.chatImportKept.' + uid)", uid)
    assert kept == "1", kept

    reload_recording(page, problems, chats.rid)
    assert page.locator("[data-app-dialog='confirm']").count() == 0
    panel = open_panel(page)
    assert panel.locator("[data-chat-import-banner]").count() == 0

    panel.locator("[data-chat-history-toggle]").click()
    drawer = panel.locator("[data-chat-drawer]")
    drawer.wait_for(state="visible", timeout=WAIT)
    drawer.locator("[data-chat-import-action]").click()
    wait_toast(page, lex("chatHistory.import.success", count=1))
    assert len(chats.chats()) == 1
    assert str(chats.rid) not in stored_thread_ids(page)

    reload_recording(page, problems, chats.rid)
    assert page.locator("[data-app-dialog='confirm']").count() == 0
    panel = open_panel(page)
    assert panel.locator("[data-chat-import-banner]").count() == 0
    check_common(page, problems, "keep in this tab then import from drawer")


def test_dont_ask_again_dismisses_prompt_but_drawer_action_remains(chats):
    page, problems = chats.page, chats.problems
    chats.delete_recording_chats()
    chats.fresh_page_with_seed([finished_thread(chats.rid)])

    answer_import_dialog(page, "alternate", count=1)
    uid = current_user_id(page)
    dismissed = page.evaluate(
        "(uid) => localStorage.getItem('speakr.chatImportDismissed.' + uid)", uid)
    assert dismissed == "1", dismissed
    assert chats.chats() == []

    reload_recording(page, problems, chats.rid)
    assert page.locator("[data-app-dialog='confirm']").count() == 0
    panel = open_panel(page)
    assert panel.locator("[data-chat-import-banner]").count() == 0
    panel.locator("[data-chat-history-toggle]").click()
    drawer = panel.locator("[data-chat-drawer]")
    drawer.wait_for(state="visible", timeout=WAIT)
    assert drawer.locator("[data-chat-import-action]").is_visible()
    assert str(chats.rid) in stored_thread_ids(page)
    check_common(page, problems, "dont ask again keeps drawer action")


def test_persistence_off_shows_no_import_prompt_or_banner(chats):
    page, problems = chats.page, chats.problems
    chats.enable(False)
    try:
        chats.request_urls.clear()
        chats.fresh_page_with_seed([finished_thread(chats.rid)], expect_chats=False)
        assert not [url for url in chats.request_urls if "/api/chats" in url], chats.request_urls
        assert page.locator("[data-app-dialog='confirm']").count() == 0
        panel = open_panel(page)
        assert panel.locator("[data-chat-import-banner]").count() == 0
        assert panel.locator("[data-chat-history-toggle]").count() == 0
        assert panel.locator("[data-chat-import-action]").count() == 0
        check_common(page, problems, "no import prompt with persistence off")
    finally:
        chats.enable(True)
    assert chats.chats() == []


def test_mobile_chats_sheet_shows_import_action(chats):
    context = chats.browser.new_context(viewport={"width": 390, "height": 844}, locale="en-US",
                                        is_mobile=True, has_touch=True)
    page = context.new_page()
    problems = PageProblems(page, BASE)
    try:
        chats.delete_recording_chats()
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        seed_and_open(page, problems, chats.rid, [finished_thread(chats.rid)], mobile=True)

        # Answer before opening the Ambrose tab.
        answer_import_dialog(page, "keep", count=1)

        tab = page.locator("[data-phone-tab='chat']")
        tab.wait_for(state="visible", timeout=WAIT)
        tab.click()
        pane = page.locator("[data-phone-pane='chat']")
        pane.wait_for(state="visible", timeout=WAIT)
        pane.locator("[data-phone-chats]").click()
        sheet = page.locator("[data-phone-sheet='chats']")
        sheet.wait_for(state="visible", timeout=WAIT)
        action = sheet.locator("[data-chat-import-action]")
        assert action.is_visible()
        assert action.inner_text().strip() == en("chatHistory.import.action")
        box = action.bounding_box()
        assert box and box["height"] >= 44, box
        check_common(page, problems, "mobile sheet import action")
    finally:
        context.close()
