"""Browser test of the assistant's chat: the Ask page and the recording chat.

The assistant's name (Account -> Preferences, Ambrose by default) fills the
Ask page's title, heading and composer, the header button and the
recording chat's button and composer. On the Ask page an answer gets a Copy
and a Download button below it once it has finished, and the conversation
gets a header with its scope and the Download and Clear buttons; Clear
empties the conversation and keeps the filters, Clear all empties both.

The answers of POST /api/inquire/chat and /api/inquire/download are given by
the test, so no language model is needed. The recordings come from
seed_recordings.py. Every test fails on a JavaScript error, a same-origin
response of 400 or higher and template text left in the page.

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

from browser_checks import PageProblems, check_common, en, login, open_page, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
NAME = "Hortense"
ANSWER = "The budget was approved."
WAIT = 15000


def named(key):
    return en(key).replace("{{name}}", NAME)


class Session:
    def __init__(self, browser):
        self.context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items}

    def preferences(self, data):
        token = self.page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
        response = self.page.request.post(f"{BASE}/api/user/preferences", headers={"X-CSRFToken": token}, data=data)
        assert response.ok, f"preferences: HTTP {response.status}"


@pytest.fixture(scope="module")
def session():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        s = Session(browser)
        if TITLES[1] not in s.ids:
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        s.preferences({"assistant_name": NAME})
        try:
            yield s
        finally:
            s.preferences({"assistant_name": ""})
            s.context.close()
            browser.close()


def _answer(route):
    events = [{"delta": ANSWER}, {"end_of_stream": True}]
    route.fulfill(status=200, content_type="text/event-stream",
                  body="".join(f"data: {json.dumps(e)}\n\n" for e in events))


def _x(locator):
    return locator.bounding_box()["x"]


def test_the_ask_page_and_the_header_use_the_assistants_name(session):
    page = session.page
    open_page(page, session.problems, BASE, "/inquire")
    page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
    assert page.get_by_text(named("inquire.title"), exact=True).first.is_visible()
    assert page.get_by_text(named("inquire.askQuestions"), exact=True).first.is_visible()
    assert page.locator("textarea.field").first.get_attribute("placeholder") == named("inquire.placeholder")
    assert page.locator("a[href='/inquire']").first.get_attribute("aria-label") == named("inquire.title")
    # No filter is set: the scope is the whole library.
    assert page.locator(".assistant-scope:visible").first.inner_text().strip() == en("assistant.scopeLibrary")
    check_common(page, session.problems, "/inquire")


def test_an_answer_gets_copy_and_download_and_the_conversation_a_header(session):
    page = session.page
    open_page(page, session.problems, BASE, "/inquire")
    page.route("**/api/inquire/chat", _answer)
    downloads = []

    def _download(route):
        downloads.append(json.loads(route.request.post_data))
        route.fulfill(status=200, body=b"PK", content_type="application/octet-stream")

    page.route("**/api/inquire/download", _download)
    header = page.locator(".inquire-conversation-header")
    assert header.count() == 0
    page.locator(f"input[aria-label='{en('inquire.from')}']:visible").fill("2026-01-01")
    composer = page.locator("textarea.field").first
    composer.fill("What was decided?")
    composer.press("Enter")

    actions = page.locator(".assistant-answer-actions")
    actions.wait_for(state="visible", timeout=WAIT)
    answer = page.get_by_text(ANSWER, exact=True)
    assert answer.bounding_box()["y"] < actions.bounding_box()["y"], "the buttons are not below the answer"
    copy = actions.locator(f"button[aria-label='{en('buttons.copyMessage')}']")
    download = actions.locator(f"button[aria-label='{en('buttons.downloadResponse')}']")
    assert copy.is_visible() and download.is_visible() and _x(copy) < _x(download)

    # The header: label, scope (the date filter), then Download and Clear.
    assert header.is_visible()
    assert en("inquire.conversation") in header.inner_text()
    scope = header.locator(".assistant-scope")
    assert en("inquire.dateRange") in scope.inner_text()
    save = header.locator(f"button[aria-label='{en('inquire.downloadConversation')}']")
    clear = header.locator(f"button[aria-label='{en('inquire.clearConversation')}']")
    assert _x(save) < _x(clear)

    # Download of the one answer: the answer and its question, scope response.
    download.click()
    page.wait_for_timeout(500)
    assert len(downloads) == 1 and downloads[0]["scope"] == "response"
    assert [m["role"] for m in downloads[0]["messages"]] == ["user", "assistant"]

    # Clear empties the conversation and keeps the filter.
    clear.click()
    header.wait_for(state="detached", timeout=WAIT)
    assert page.locator(".assistant-answer-actions").count() == 0
    assert en("inquire.dateRange") in page.locator(".assistant-scope:visible").first.inner_text()

    # Clear all empties the filters and the conversation.
    composer.fill("And the date?")
    composer.press("Enter")
    actions.first.wait_for(state="visible", timeout=WAIT)
    page.get_by_role("button", name=en("inquire.clearAll")).first.click()
    header.wait_for(state="detached", timeout=WAIT)
    assert page.locator(".assistant-scope:visible").first.inner_text().strip() == en("assistant.scopeLibrary")
    check_common(page, session.problems, "/inquire answer")
    page.unroute("**/api/inquire/chat")
    page.unroute("**/api/inquire/download")


def test_the_recording_chat_uses_the_assistants_name_and_sends_no_filters(session):
    page = session.page
    sent = []

    def _chat(route):
        sent.append(json.loads(route.request.post_data))
        _answer(route)

    open_page(page, session.problems, BASE, f"/recordings/{session.ids[TITLES[1]]}")
    page.route("**/chat", _chat)
    fab = page.locator(".floating-chat-fab")
    fab.wait_for(state="visible", timeout=WAIT)
    assert fab.get_attribute("aria-label") == named("assistant.ask")
    assert fab.locator("i.fa-comments").count() == 1
    fab.click()
    panel = page.locator(".floating-chat-panel")
    panel.wait_for(state="visible", timeout=WAIT)
    assert en("assistant.scopeRecording") in panel.inner_text()
    composer = panel.locator("textarea.field")
    assert composer.get_attribute("placeholder") == named("chat.placeholder")
    composer.fill("Who spoke first?")
    composer.press("Enter")
    panel.locator(".assistant-answer-actions").wait_for(state="visible", timeout=WAIT)
    assert len(sent) == 1 and not [key for key in sent[0] if key.startswith("filter_")], sent
    check_common(page, session.problems, "recording chat")
    page.unroute("**/chat")
