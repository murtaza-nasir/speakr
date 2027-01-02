"""Browser test of saved Ambrose chats on a recording.

With saved chats enabled, a recording chat is stored on the server: it
survives a reload and a new browser context, can be searched, renamed,
pinned and deleted, and shows the saved status and retention copy. After
an edit of the transcript a note says that some answers are older, and the
chat goes on. Text that was not sent is kept per chat. The phone Ambrose tab
lists saved chats in a bottom sheet. Turning
the setting off restores the tab-only chat controls and sends to /chat.

The language model answers through the FakeLLMServer of this directory; the
recordings come from seed_recordings.py. Every page fails on a JavaScript
error, an unexpected same-origin response of 400 or higher and template text
left in the page (tests/e2e/browser_checks.py).

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import secrets
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, en, login, open_page, precondition_unmet  # noqa: E402
from fake_llm_server import FakeLLMServer  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
ANSWER = "Test meeting summary."
HOSTILE_REPLY = (
    '<style>body{display:none}</style>\n\n'
    '<form action="/x"><input name="q"><button type="submit">Send</button></form>\n\n'
    '<base href="https://example.invalid/">\n\n'
    '<template><p>template</p></template>\n\n'
    '<svg><script>window.__xss=1</script></svg>\n\n'
    '<math><mtext>math</mtext></math>\n\n'
    '<p>Test meeting summary.</p>'
)
FORBIDDEN_IN_ANSWER = (
    "style, form, base, input, button, select, textarea, template, svg, math, "
    "script, iframe, object, embed, link, meta"
)
WAIT = 30000
RUN = secrets.token_hex(3)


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


def wait_answer(panel, text=ANSWER):
    panel.get_by_text(text, exact=True).wait_for(state="visible", timeout=WAIT)


def wait_saved(page):
    page.wait_for_function("(text) => (document.querySelector('.floating-chat-panel')?.innerText || '').includes(text)",
                            arg=en("chatHistory.status.savedToAccount"), timeout=WAIT)


def send(page, panel, text):
    composer = panel.locator("textarea.field").first
    composer.fill(text)
    panel.locator(f"button[aria-label='{en('buttons.send')}']").first.click()
    wait_answer(panel)
    wait_saved(page)


def assert_sanitized_answer(page, root_selector, forbidden, label):
    page.locator(root_selector).first.wait_for(state="visible", timeout=WAIT)
    assert page.evaluate("() => window.__xss") is None, f"{label}: hostile script ran"
    state = page.evaluate("""([selector, forbidden]) => {
        const root = document.querySelector(selector);
        if (!root) return {missing: true};
        const elements = [...root.querySelectorAll(forbidden)]
            .map((el) => el.tagName.toLowerCase());
        const attributes = [];
        for (const el of root.querySelectorAll('*')) {
            for (const attr of el.attributes) {
                const name = attr.name.toLowerCase();
                if (name === 'style' || name === 'id' || name.startsWith('on')
                    || name.startsWith('data-') || name.startsWith('aria-')) {
                    attributes.push(el.tagName.toLowerCase() + '@' + name);
                }
            }
        }
        const body = getComputedStyle(document.body);
        return {
            display: body.display,
            visibility: body.visibility,
            elements,
            attributes,
            text: root.innerText,
        };
    }""", [root_selector, forbidden])
    assert not state.get("missing"), f"{label}: no sanitized content found at {root_selector}"
    assert state["display"] != "none", f"{label}: body display is {state['display']!r}"
    assert state["visibility"] != "hidden", f"{label}: body visibility is {state['visibility']!r}"
    assert state["elements"] == [], f"{label}: forbidden elements: {state['elements']}"
    assert state["attributes"] == [], f"{label}: forbidden attributes: {state['attributes']}"
    assert ANSWER in state["text"], f"{label}: answer text missing: {state['text']!r}"


class SavedChats:
    def __init__(self, browser, llm):
        self.browser = browser
        self.llm = llm
        self.context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items}
        self.rid = self.ids.get(TITLES[1])
        self.original = None
        self.original_transcription = None
        self.created_chats = set()
        self.model_id = None
        self.baseline_asks = set()

    def api(self, method, path, data=None):
        headers = {"X-CSRFToken": self.page.locator("meta[name=csrf-token]").first.get_attribute("content")}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data)
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers, data=data)

    def json_api(self, method, path, data=None):
        response = self.api(method, path, data)
        return response.status, (response.json() if response.ok and response.text() else None)

    def chats(self, kind="recording"):
        query = f"kind={kind}&limit=50"
        if kind == "recording":
            query += f"&recording_id={self.rid}"
        status, body = self.json_api("GET", f"/api/chats?{query}")
        assert status == 200, f"list chats: {status} {body}"
        return body.get("chats", [])

    def enable(self, on=True):
        response = self.api("POST", "/admin/settings",
                            {"key": "enable_persistent_chats", "value": "true" if on else "", "setting_type": "boolean"})
        assert response.ok, f"enable_persistent_chats: {response.status} {response.text()}"

    def setup(self):
        self.original = self.page.request.get(f"{BASE}/api/recordings/{self.rid}").json()
        self.original_transcription = self.original.get("transcription")
        status, body = self.json_api("GET", "/api/chats?kind=ask&limit=50")
        if status == 200 and body:
            self.baseline_asks = {c["id"] for c in body.get("chats", [])}
        self.enable(True)
        for existing in self.chats():
            self.api("DELETE", f"/api/chats/{existing['id']}")
        status, body = self.json_api("POST", "/admin/llm-config/models", {
            "label": f"Persistent chats {RUN}", "base_url": self.llm.url,
            "model_name": "test-model", "api_key": "test",
        })
        assert status == 201, f"create model: {status} {body}"
        self.model_id = body["model"]["id"]
        status, body = self.json_api("POST", "/admin/llm-config/assignments/chat", {"model_id": self.model_id})
        assert status == 200, f"assign chat model: {status} {body}"

    def cleanup(self):
        self.enable(True)
        for kind in ("recording", "ask"):
            for chat in self.chats(kind):
                if kind == "ask" and chat["id"] in self.baseline_asks:
                    continue
                self.api("DELETE", f"/api/chats/{chat['id']}")
        if self.original_transcription is not None:
            self.api("POST", f"/recording/{self.rid}/update_transcription",
                     {"transcription": self.original_transcription})
        self.api("DELETE", "/admin/llm-config/assignments/chat")
        if self.model_id:
            self.api("DELETE", f"/admin/llm-config/models/{self.model_id}")
        self.enable(False)


@pytest.fixture(scope="module")
def chats():
    with FakeLLMServer() as llm, playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        s = SavedChats(browser, llm)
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


def test_saved_chat_persists_and_can_be_searched_renamed_pinned_and_deleted(chats):
    page, problems = chats.page, chats.problems
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    assert panel.locator("[data-chat-history-toggle]").count() == 1
    assert panel.locator("[data-chat-new]").count() == 1

    # A typed draft survives a reload before its first send.
    question = "What did we decide about pricing?"
    composer = panel.locator("textarea.field").first
    composer.fill("Draft kept on this device")
    page.wait_for_timeout(200)
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    composer = panel.locator("textarea.field").first
    page.wait_for_function("""() => {
        const t = document.querySelector('.floating-chat-panel textarea.field');
        return t && t.value === 'Draft kept on this device';
    }""", timeout=WAIT)
    assert page.locator(".floating-chat-panel").inner_text().count(en("chatHistory.status.draft")) >= 1

    send(page, panel, question)
    assert question in panel.locator("[data-chat-title]").inner_text()
    footer = panel.locator("[data-chat-status]").all_inner_texts()
    assert any(en("chatHistory.status.savedToAccount") in line for line in footer), footer
    assert any(lex("chatHistory.status.keptDays", days=90) in line for line in footer), footer
    listed = chats.chats()
    assert len(listed) == 1, listed
    chat = listed[0]
    cid = chat["id"]
    assert chat["message_count"] == 2 and chat["title"] == question and chat["title_source"] == "auto"
    assert panel.locator("[data-chat-row]").count() == 0  # the drawer is closed

    # The saved chat opens after a reload.
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    wait_answer(panel)
    assert question in panel.locator("[data-chat-title]").inner_text()
    wait_saved(page)

    # A fresh browser context signed in as the same user also finds it.
    context2 = chats.browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
    page2 = context2.new_page()
    problems2 = PageProblems(page2, BASE)
    try:
        login(page2, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        open_page(page2, problems2, BASE, f"/recordings/{chats.rid}")
        panel2 = open_panel(page2)
        wait_answer(panel2)
        assert question in panel2.inner_text()
        check_common(page2, problems2, "saved chat in a new context")
    finally:
        context2.close()

    # Drawer: search, rename inline, pin, then delete with the app confirm.
    panel.locator("[data-chat-history-toggle]").click()
    drawer = panel.locator("[data-chat-drawer]")
    drawer.wait_for(state="visible", timeout=WAIT)
    search = drawer.locator("[data-chat-search]")
    search.fill("zzzz-no-match")
    drawer.locator("[data-chat-list-view='noResults']").wait_for(state="visible", timeout=WAIT)
    assert en("chatHistory.noResults") in drawer.inner_text()
    search.fill("pricing")
    row = drawer.locator(f"[data-chat-row='{cid}']")
    row.wait_for(state="visible", timeout=WAIT)
    row.hover()
    row.locator("[data-chat-row-rename]").click()
    rename_input = row.locator("[data-chat-rename-input]")
    rename_input.wait_for(state="visible", timeout=WAIT)
    rename_input.fill("Pricing follow-up")
    with page.expect_response(lambda r: f"/api/chats/{cid}" in r.url and r.request.method == "PATCH", timeout=WAIT):
        rename_input.press("Enter")
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["title"] == "Pricing follow-up" and body["chat"]["title_source"] == "user", body
    row.get_by_text("Pricing follow-up", exact=True).wait_for(state="visible", timeout=WAIT)

    with page.expect_response(lambda r: f"/api/chats/{cid}" in r.url and r.request.method == "PATCH", timeout=WAIT):
        row.hover()
        row.locator("[data-chat-pin]").click()
    row.locator("[data-chat-pin][aria-pressed='true']").wait_for(state="visible", timeout=WAIT)
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["pinned"] is True, body

    row.hover()
    row.locator("[data-chat-row-delete]").click()
    page.locator("[data-app-dialog-confirm]").click()
    row.wait_for(state="detached", timeout=WAIT)
    # The active search no longer matches anything; clearing it shows the empty list.
    drawer.locator("[data-chat-list-view='noResults']").wait_for(state="visible", timeout=WAIT)
    drawer.locator("[data-chat-search]").fill("")
    drawer.locator("[data-chat-list-view='empty']").wait_for(state="visible", timeout=WAIT)
    assert chats.chats() == []
    check_common(page, problems, "saved recording chat")


def test_chat_stays_usable_after_a_transcript_edit(chats):
    page, problems = chats.page, chats.problems
    for existing in chats.chats():
        chats.api("DELETE", f"/api/chats/{existing['id']}")
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    send(page, panel, "First question before the edit")
    assert panel.locator("[data-chat-changed]").count() == 0
    chat_id = chats.chats()[0]["id"]

    edited = chats.original_transcription
    try:
        parsed = json.loads(edited)
        parsed[0]["sentence"] = parsed[0]["sentence"] + " Edited for the test."
        edited = json.dumps(parsed)
    except (TypeError, ValueError, KeyError, IndexError):
        edited = (edited or "") + " Edited for the test."
    response = chats.api("POST", f"/recording/{chats.rid}/update_transcription", {"transcription": edited})
    assert response.ok, f"edit transcript: {response.status} {response.text()}"
    status, body = chats.json_api("GET", f"/api/chats/{chat_id}")
    assert status == 200 and body["chat"]["stale_at"], body

    # A note, and the next question goes into the same chat.
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    note = panel.locator("[data-chat-changed]")
    note.wait_for(state="visible", timeout=WAIT)
    assert en("chatHistory.stale.note") in note.inner_text()
    composer = panel.locator("textarea.field").first
    assert not composer.is_disabled()
    composer.fill("Second question after the edit")
    panel.locator(f"button[aria-label='{en('buttons.send')}']").first.click()
    page.wait_for_function("""() => document.querySelectorAll(
        '.floating-chat-panel .ai-message .assistant-answer-actions').length === 2""", timeout=WAIT)
    wait_saved(page)
    listed = chats.chats()
    assert [c["id"] for c in listed] == [chat_id] and listed[0]["message_count"] == 4, listed
    check_common(page, problems, "chat after a transcript edit")


def test_drafts_are_kept_per_chat_without_a_question(chats):
    page, problems = chats.page, chats.problems
    open_page(page, problems, BASE, f"/recordings/{chats.rid}")
    panel = open_panel(page)
    if not chats.chats():
        send(page, panel, "A question")
    composer = panel.locator("textarea.field").first
    composer.fill("About this chat")
    panel.locator("[data-chat-new]").click()
    page.wait_for_function("() => document.querySelector('.floating-chat-panel textarea.field').value === ''", timeout=WAIT)
    composer.fill("For a new chat")
    assert page.locator("[data-app-dialog]").count() == 0
    panel.locator("[data-chat-history-toggle]").click()
    panel.locator("[data-chat-drawer] .saved-chat-row__open").first.click()
    page.wait_for_function(
        "() => document.querySelector('.floating-chat-panel textarea.field').value === 'About this chat'", timeout=WAIT)
    panel.locator("[data-chat-new]").click()
    page.wait_for_function(
        "() => document.querySelector('.floating-chat-panel textarea.field').value === 'For a new chat'", timeout=WAIT)
    composer.fill("")
    page.wait_for_timeout(200)
    check_common(page, problems, "drafts of recording chats")


def test_mobile_ambrose_tab_uses_the_chats_sheet(chats):
    context = chats.browser.new_context(viewport={"width": 390, "height": 844}, locale="en-US",
                                        is_mobile=True, has_touch=True)
    page = context.new_page()
    problems = PageProblems(page, BASE)
    try:
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        open_page(page, problems, BASE, f"/recordings/{chats.rid}")
        tab = page.locator("[data-phone-tab='chat']")
        tab.wait_for(state="visible", timeout=WAIT)
        tab.click()
        pane = page.locator("[data-phone-pane='chat']")
        pane.wait_for(state="visible", timeout=WAIT)
        acts = pane.locator("[data-phone-acts='chat']")
        chats_button = acts.locator("[data-phone-chats]")
        assert chats_button.is_visible() and acts.locator("[data-phone-new-chat]").is_visible()
        chats_button.click()
        sheet = page.locator("[data-phone-sheet='chats']")
        sheet.wait_for(state="visible", timeout=WAIT)
        assert sheet.locator("[data-chat-row]").count() >= 1
        sheet.locator(".saved-chat-row__open").first.click()
        sheet.wait_for(state="detached", timeout=WAIT)
        page.wait_for_function("""() => (document.querySelector('[data-phone-pane=chat]')?.innerText || '').includes('Test meeting summary.')""", timeout=WAIT)
        assert pane.locator("[data-chat-titlebar]").is_visible()
        acts.locator("[data-phone-new-chat]").click()
        page.wait_for_function("""(title) => (document.querySelector('[data-phone-pane=chat] [data-chat-title]')?.innerText || '')
            .trim() === title""", arg=en("chatHistory.newChat"), timeout=WAIT)
        composer = pane.locator("textarea.field").first
        assert not composer.is_disabled() and composer.input_value() == ""
        check_common(page, problems, "mobile saved chats")
    finally:
        context.close()


def test_hostile_assistant_markup_is_sanitized_in_chat_reload_and_note_preview(chats):
    page, problems = chats.page, chats.problems
    for existing in chats.chats():
        chats.api("DELETE", f"/api/chats/{existing['id']}")
    previous_reply = chats.llm.reply
    chats.llm.reply = HOSTILE_REPLY
    try:
        open_page(page, problems, BASE, f"/recordings/{chats.rid}")
        panel = open_panel(page)
        send(page, panel, "What did we decide about the hostile markup?")
        listed = chats.chats()
        assert len(listed) == 1, listed
        cid = listed[0]["id"]

        answer = ".floating-chat-panel .ai-message .bidi-auto"
        assert_sanitized_answer(page, answer, FORBIDDEN_IN_ANSWER, "assistant answer")

        # The saved answer is sanitized again when the chat is reopened.
        open_page(page, problems, BASE, f"/recordings/{chats.rid}")
        panel = open_panel(page)
        panel.locator("[data-chat-title]").wait_for(state="visible", timeout=WAIT)
        panel.locator("[data-chat-history-toggle]").click()
        drawer = panel.locator("[data-chat-drawer]")
        drawer.wait_for(state="visible", timeout=WAIT)
        row = drawer.locator(f"[data-chat-row='{cid}'] .saved-chat-row__open")
        row.wait_for(state="visible", timeout=WAIT)
        row.click()
        wait_answer(panel)
        assert_sanitized_answer(page, answer, FORBIDDEN_IN_ANSWER, "reloaded assistant answer")

        # The note export preview sanitizes the stored answer too.
        panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").click()
        dialog = page.locator(".note-export-panel")
        dialog.wait_for(state="visible", timeout=WAIT)
        preview = ".note-export-panel .ne-preview"
        dialog.locator(".ne-preview").wait_for(state="visible", timeout=WAIT)
        assert_sanitized_answer(page, preview, FORBIDDEN_IN_ANSWER, "note export preview")
        dialog.locator("[data-note-cancel]").click()
        dialog.wait_for(state="detached", timeout=WAIT)
        check_common(page, problems, "hostile saved chat markup")
    finally:
        chats.llm.reply = previous_reply
        for chat in chats.chats():
            chats.api("DELETE", f"/api/chats/{chat['id']}")


def test_persistence_off_restores_the_tab_only_chat(chats):
    page, problems = chats.page, chats.problems
    chats.enable(False)
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "/api/chats" in r.url else None)

    def _answer(route):
        events = [{"delta": ANSWER}, {"end_of_stream": True}]
        route.fulfill(status=200, content_type="text/event-stream",
                      body="".join(f"data: {json.dumps(e)}\n\n" for e in events))

    try:
        open_page(page, problems, BASE, f"/recordings/{chats.rid}")
        panel = open_panel(page)
        assert panel.locator("[data-chat-history-toggle]").count() == 0
        assert panel.locator("[data-chat-new]").count() == 0
        page.route("**/chat", _answer)
        composer = panel.locator("textarea.field").first
        composer.fill("Legacy tab chat")
        panel.locator(f"button[aria-label='{en('buttons.send')}']").first.click()
        wait_answer(panel)
        clear = panel.locator("button[title='" + en("tooltips.clearChat") + "']")
        clear.wait_for(state="visible", timeout=WAIT)
        assert not requests, requests
        check_common(page, problems, "tab-only recording chat")
    finally:
        page.unroute("**/chat")
        chats.enable(True)
