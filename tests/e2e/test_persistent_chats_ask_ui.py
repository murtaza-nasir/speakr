"""Browser test of saved Ambrose chats on the Ask page.

With saved chats enabled, a question on /inquire is stored on the server,
survives a reload, restores its filters, can be renamed inline in the
header and the history rail, pinned and deleted, and shows the saved status
and retention copy. Changing a filter while a saved chat is open starts a
new draft, keeps the typed question and leaves the saved chat untouched. A
compacted saved chat restores its pinned or inline memory divider and
context meter. On a phone-sized viewport the rail overlays the chat with a
backdrop and never stacks over the filters drawer. Turning the setting off
restores the stateless Ask page and sends to /api/inquire/chat.

The language model answers through the FakeLLMServer of this directory; the
recordings come from seed_recordings.py. Every page fails on a JavaScript
error, an unexpected same-origin response of 400 or higher and template text
left in the page (tests/e2e/browser_checks.py).

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import re
import secrets
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import (PageProblems, check_common, en, fetch_unconditional, login,  # noqa: E402
                            open_page, precondition_unmet)
from fake_llm_server import FakeLLMServer  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
ANSWER = "Test meeting summary."
MEMORY_TEXT = "Earlier turns discussed the launch plan."
WAIT = 30000
RUN = secrets.token_hex(3)


def lex(key, **params):
    text = en(key)
    for name, value in params.items():
        text = text.replace("{{" + name + "}}", str(value))
    return text


def composer(page):
    return page.locator(".assistant-composer textarea.field").first


def send_question(page, text):
    area = composer(page)
    area.fill(text)
    area.press("Enter")


def wait_answers(page, count, text=ANSWER):
    page.wait_for_function(
        """(args) => {
            const actions = document.querySelectorAll('.assistant-answer-actions');
            if (actions.length < args.count) return false;
            const messages = document.querySelectorAll('.ai-message');
            if (messages.length < args.count) return false;
            return Array.from(messages).slice(-args.count)
                .every((el) => el.innerText.includes(args.text));
        }""",
        arg={"count": count, "text": text}, timeout=WAIT)


def wait_saved(page):
    page.wait_for_function(
        """(args) => {
            const el = document.querySelector('[data-ask-footer-status]');
            const text = el ? el.innerText : '';
            return text.includes(args.saved) && text.includes(args.retained);
        }""",
        arg={"saved": en("chatHistory.status.saved"),
             "retained": lex("chatHistory.status.keptDays", days=90)},
        timeout=WAIT)


def wait_saved_chats(chats, count, message_count=None, title=None):
    deadline = time.monotonic() + WAIT / 1000
    last = None
    while time.monotonic() < deadline:
        items = chats.chats()
        last = items
        if len(items) == count and all(not item.get("has_active_stream") for item in items):
            if message_count is None or any(item.get("message_count") == message_count for item in items):
                if title is None or any(item.get("title") == title for item in items):
                    return items
        time.sleep(0.25)
    raise AssertionError(f"expected {count} saved chat(s), got {last!r}")


def open_rail(page):
    rail = page.locator("#ask-history-rail")
    if not rail.is_visible():
        trigger = page.locator("[data-ask-conv-header] [data-ask-chats-trigger]:visible")
        if trigger.count() == 0:
            trigger = page.locator("[data-ask-compact-header] [data-ask-chats-trigger]:visible")
        trigger.first.click()
    rail.wait_for(state="visible", timeout=WAIT)
    return rail


def row_for(rail, chat_id):
    return rail.locator(f"[data-chat-row='{chat_id}']")


class AskChats:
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

    def chats(self):
        status, body = self.json_api("GET", "/api/chats?kind=ask&limit=50")
        assert status == 200, f"list Ask chats: {status} {body}"
        return [chat for chat in body.get("chats", []) if chat["id"] not in self.baseline_asks]

    def delete_new_chats(self):
        for chat in self.chats():
            self.api("DELETE", f"/api/chats/{chat['id']}")

    def enable(self, on=True):
        response = self.api("POST", "/admin/settings",
                            {"key": "enable_persistent_chats", "value": "true" if on else "",
                             "setting_type": "boolean"})
        assert response.ok, f"enable_persistent_chats: {response.status} {response.text()}"

    def setup(self):
        status, body = self.json_api("GET", "/api/chats?kind=ask&limit=50")
        if status == 200 and body:
            self.baseline_asks = {c["id"] for c in body.get("chats", [])}
        self.enable(True)
        self.delete_new_chats()
        status, body = self.json_api("POST", "/admin/llm-config/models", {
            "label": f"Persistent Ask chats {RUN}", "base_url": self.llm.url,
            "model_name": "test-model", "api_key": "test",
        })
        assert status == 201, f"create model: {status} {body}"
        self.model_id = body["model"]["id"]
        status, body = self.json_api("POST", "/admin/llm-config/assignments/chat", {"model_id": self.model_id})
        assert status == 200, f"assign chat model: {status} {body}"

    def cleanup(self):
        self.enable(True)
        self.delete_new_chats()
        self.api("DELETE", "/admin/llm-config/assignments/chat")
        if self.model_id:
            self.api("DELETE", f"/admin/llm-config/models/{self.model_id}")
        self.enable(False)


@pytest.fixture(scope="module")
def chats():
    with FakeLLMServer() as llm, playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        s = AskChats(browser, llm)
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


@pytest.fixture(autouse=True)
def clean_new_chats(chats):
    chats.delete_new_chats()
    yield
    chats.delete_new_chats()


def test_saved_ask_chat_persists_restores_filters_and_can_be_renamed_pinned_and_deleted(chats):
    page, problems = chats.page, chats.problems
    open_page(page, problems, BASE, "/inquire")
    page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
    assert page.locator("[data-ask-conv-header]").is_visible()
    assert not page.locator("[data-ask-compact-header]").is_visible()

    page.locator(f"input[aria-label='{en('inquire.from')}']:visible").fill("2026-01-01")
    question = "What did we decide about pricing?"
    send_question(page, question)
    wait_answers(page, 1)
    wait_saved(page)
    footer = page.locator("[data-ask-footer-status]").inner_text()
    assert en("chatHistory.status.saved") in footer
    assert lex("chatHistory.status.keptDays", days=90) in footer

    listed = wait_saved_chats(chats, 1, message_count=2, title=question)
    chat = listed[0]
    cid = chat["id"]
    assert chat["title_source"] == "auto"
    assert chat["filters"]["filter_date_from"] == "2026-01-01", chat["filters"]
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and len(body["messages"]) == 2, body

    # The rail stays open across a reload and the saved chat opens with its
    # question, answer and filters restored.
    rail = open_rail(page)
    row = row_for(rail, cid)
    row.wait_for(state="visible", timeout=WAIT)
    assert en("chatHistory.title") in rail.inner_text()

    open_page(page, problems, BASE, "/inquire")
    page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
    rail = page.locator("#ask-history-rail")
    rail.wait_for(state="visible", timeout=WAIT)
    row = row_for(rail, cid)
    row.wait_for(state="visible", timeout=WAIT)
    assert page.locator(".assistant-answer-actions").count() == 0
    row.locator(".recording-chat-row__open").click()

    wait_answers(page, 1)
    wait_saved(page)
    assert ANSWER in page.locator(".assistant-timeline").inner_text()
    assert page.locator("[data-ask-conv-header] .ask-conv-title").inner_text().strip() == question
    assert page.locator(f"input[aria-label='{en('inquire.from')}']:visible").input_value() == "2026-01-01"
    assert en("inquire.dateRange") in page.locator("[data-ask-conv-header] .assistant-scope").inner_text()

    # A typed draft survives a filter change; the header title can be renamed
    # inline while the chat is open.
    draft = "Draft kept while switching"
    composer(page).fill(draft)
    page.locator("[data-ask-conv-header] .ask-conv-title").dblclick()
    rename_input = page.locator("[data-ask-conv-header] [data-chat-rename-input]")
    rename_input.wait_for(state="visible", timeout=WAIT)
    rename_input.fill("Pricing follow-up")
    with page.expect_response(lambda r: f"/api/chats/{cid}" in r.url and r.request.method == "PATCH", timeout=WAIT):
        rename_input.press("Enter")
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["title"] == "Pricing follow-up", body
    assert body["chat"]["title_source"] == "user", body
    page.wait_for_function(
        "(title) => (document.querySelector('[data-ask-conv-header] .ask-conv-title')?.innerText || '').trim() === title",
        arg="Pricing follow-up", timeout=WAIT)

    # Changing a filter starts a new draft with the new filter, keeps the
    # typed question and leaves the saved chat untouched.
    page.locator(f"input[aria-label='{en('inquire.from')}']:visible").fill("2026-02-02")
    toast = page.locator("#toastContainer .toast__body", has_text=en("chatHistory.filtersChangedNewChat"))
    toast.wait_for(state="visible", timeout=WAIT)
    page.wait_for_function(
        """(args) => {
            const title = (document.querySelector('[data-ask-conv-header] .ask-conv-title')?.innerText || '').trim();
            return title === args.title && !!document.querySelector('.assistant-empty')
                && document.querySelectorAll('.ai-message').length === 0;
        }""",
        arg={"title": en("chatHistory.newChat")}, timeout=WAIT)
    assert composer(page).input_value() == draft
    rail = page.locator("#ask-history-rail")
    row = row_for(rail, cid)
    row.wait_for(state="visible", timeout=WAIT)
    assert row.get_by_text("Pricing follow-up", exact=True).is_visible()
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["message_count"] == 2, body
    assert body["chat"]["filters"]["filter_date_from"] == "2026-01-01", body["chat"]["filters"]

    # Rail row: inline rename, pin, then delete with the app confirm.
    row.locator("[data-chat-row-rename]").click()
    inline = row.locator("[data-chat-rename-input]")
    inline.wait_for(state="visible", timeout=WAIT)
    inline.fill("Pricing review")
    with page.expect_response(lambda r: f"/api/chats/{cid}" in r.url and r.request.method == "PATCH", timeout=WAIT):
        inline.press("Enter")
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["title"] == "Pricing review", body
    row.get_by_text("Pricing review", exact=True).wait_for(state="visible", timeout=WAIT)

    with page.expect_response(lambda r: f"/api/chats/{cid}" in r.url and r.request.method == "PATCH", timeout=WAIT):
        row.locator("[data-chat-row-pin]").click()
    row.locator("[data-chat-row-pin][aria-pressed='true']").wait_for(state="visible", timeout=WAIT)
    status, body = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and body["chat"]["pinned"] is True, body

    row.locator("[data-chat-row-delete]").click()
    page.locator("[data-app-dialog-confirm]").click()
    row.wait_for(state="detached", timeout=WAIT)
    response = chats.api("GET", f"/api/chats/{cid}")
    assert response.status == 404, response.status
    assert chats.chats() == []

    composer(page).fill("")
    page.wait_for_timeout(200)
    check_common(page, problems, "saved Ask chat")


def test_saved_ask_chat_restores_memory_divider_and_context_meter(chats):
    page, problems = chats.page, chats.problems
    open_page(page, problems, BASE, "/inquire")
    page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
    page.locator(f"input[aria-label='{en('inquire.from')}']:visible").fill("2026-01-01")
    send_question(page, "First compaction question")
    wait_answers(page, 1)
    wait_saved(page)
    send_question(page, "Second compaction question")
    wait_answers(page, 2)
    wait_saved(page)

    listed = wait_saved_chats(chats, 1, message_count=4)
    cid = listed[0]["id"]
    status, original = chats.json_api("GET", f"/api/chats/{cid}")
    assert status == 200 and len(original["messages"]) == 4, original
    seqs = [message["seq"] for message in original["messages"]]
    assert all(isinstance(seq, int) for seq in seqs) and seqs == sorted(seqs), seqs
    dropped_before = seqs[1]
    start_seq = seqs[2]
    state = {"phase": "pinned"}

    def handle(route):
        if route.request.method != "GET":
            route.continue_()
            return
        response = fetch_unconditional(route)
        if response.status != 200:
            route.fulfill(response=response)
            return
        data = response.json()
        data["chat"]["memory"] = MEMORY_TEXT
        data["chat"]["context_usage"] = 72
        if state["phase"] == "pinned":
            data["chat"]["memory_start_seq"] = dropped_before
            data["messages"] = [m for m in data["messages"] if m["seq"] >= start_seq]
            data["has_more_older"] = True
        else:
            data["chat"]["memory_start_seq"] = start_seq
            data["has_more_older"] = False
        route.fulfill(response=response, json=data)

    pattern = re.compile(rf".*/api/chats/{cid}(?:\?.*)?$")
    page.route(pattern, handle)
    try:
        # Pinned divider: the loaded page starts after the summarized turns.
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        rail = open_rail(page)
        row = row_for(rail, cid)
        row.wait_for(state="visible", timeout=WAIT)
        row.locator(".recording-chat-row__open").click()
        wait_answers(page, 1)
        assert page.locator(".assistant-timeline .user-message").count() == 1
        assert page.locator(".assistant-timeline .ai-message").count() == 1
        assert "First compaction question" not in page.locator(".assistant-timeline").inner_text()
        divider = page.locator(".assistant-timeline button", has_text=en("inquire.earlierSummarized"))
        divider.wait_for(state="visible", timeout=WAIT)
        assert page.locator(".assistant-timeline .surface-raised").count() == 0
        assert divider.bounding_box()["y"] < page.locator(".assistant-timeline .ai-message").first.bounding_box()["y"]
        divider.click()
        memory = page.locator(".assistant-timeline .surface-raised", has_text=MEMORY_TEXT)
        memory.wait_for(state="visible", timeout=WAIT)
        page.locator(".assistant-composer").get_by_text("72%", exact=True).wait_for(state="visible", timeout=WAIT)

        # Inline divider: all four messages load, with the divider before the
        # verbatim turns.
        state["phase"] = "inline"
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        rail = open_rail(page)
        row = row_for(rail, cid)
        row.wait_for(state="visible", timeout=WAIT)
        row.locator(".recording-chat-row__open").click()
        wait_answers(page, 2)
        timeline = page.locator(".assistant-timeline")
        assert "First compaction question" in timeline.inner_text()
        assert "Second compaction question" in timeline.inner_text()
        divider = timeline.locator("button", has_text=en("inquire.earlierSummarized"))
        divider.wait_for(state="visible", timeout=WAIT)
        divider_box = divider.bounding_box()
        first_answer = timeline.locator(".ai-message").first.bounding_box()
        second_question = timeline.locator(".user-message").nth(1).bounding_box()
        assert first_answer["y"] < divider_box["y"] < second_question["y"], (
            first_answer, divider_box, second_question)
        assert timeline.locator(".surface-raised").count() == 0
        divider.click()
        timeline.locator(".surface-raised", has_text=MEMORY_TEXT).wait_for(state="visible", timeout=WAIT)
        page.locator(".assistant-composer").get_by_text("72%", exact=True).wait_for(state="visible", timeout=WAIT)
        check_common(page, problems, "saved Ask chat memory divider")
    finally:
        page.unroute(pattern)
        chats.api("DELETE", f"/api/chats/{cid}")


def test_mobile_ask_rail_overlays_and_does_not_stack_with_filters(chats):
    context = chats.browser.new_context(viewport={"width": 390, "height": 844}, locale="en-US",
                                        is_mobile=True, has_touch=True)
    page = context.new_page()
    problems = PageProblems(page, BASE)
    try:
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        assert page.locator("[data-ask-compact-header]").is_visible()
        assert not page.locator("[data-ask-conv-header]").is_visible()
        assert page.locator("#ask-history-rail").count() == 0

        question = "Mobile saved question"
        send_question(page, question)
        wait_answers(page, 1)
        wait_saved(page)
        listed = wait_saved_chats(chats, 1, message_count=2, title=question)
        cid = listed[0]["id"]

        trigger = page.locator("[data-ask-compact-header] [data-ask-chats-trigger]")
        trigger.click()
        rail = page.locator("#ask-history-rail")
        rail.wait_for(state="visible", timeout=WAIT)
        assert "is-overlay" in (rail.get_attribute("class") or "")
        backdrop = page.locator(".ask-rail-backdrop")
        backdrop.wait_for(state="visible", timeout=WAIT)
        row = row_for(rail, cid)
        row.wait_for(state="visible", timeout=WAIT)

        box = backdrop.bounding_box()
        page.mouse.click(box["x"] + box["width"] - 14, box["y"] + box["height"] / 2)
        rail.wait_for(state="detached", timeout=WAIT)
        assert page.locator(".ask-rail-backdrop").count() == 0

        trigger.click()
        rail.wait_for(state="visible", timeout=WAIT)
        page.locator(f"button[aria-label='{en('sidebar.filters')}']:visible").first.click()
        rail.wait_for(state="detached", timeout=WAIT)
        assert page.locator(".ask-rail-backdrop").count() == 0

        # Reloading drops the filters drawer; the closed rail stays closed.
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        assert page.locator("#ask-history-rail").count() == 0
        trigger = page.locator("[data-ask-compact-header] [data-ask-chats-trigger]")
        trigger.click()
        page.locator("#ask-history-rail").wait_for(state="visible", timeout=WAIT)

        # Reloading while the rail is open keeps it open.
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        page.locator("#ask-history-rail.is-overlay").wait_for(state="visible", timeout=WAIT)
        assert page.locator("[data-ask-compact-header]").is_visible()
        assert not page.locator("[data-ask-conv-header]").is_visible()
        check_common(page, problems, "mobile saved Ask chats")
    finally:
        chats.delete_new_chats()
        context.close()


def test_persistence_off_keeps_the_stateless_ask_page(chats):
    page, problems = chats.page, chats.problems
    chats.enable(False)
    requests = []

    def record(request):
        if "/api/chats" in request.url:
            requests.append(request.url)

    def answer(route):
        events = [{"delta": ANSWER}, {"end_of_stream": True}]
        route.fulfill(status=200, content_type="text/event-stream",
                      body="".join(f"data: {json.dumps(e)}\n\n" for e in events))

    page.on("request", record)
    try:
        open_page(page, problems, BASE, "/inquire")
        page.locator("#inquire-app[data-v-app]").wait_for(timeout=WAIT)
        assert page.locator("[data-ask-conv-header]").count() == 0
        assert page.locator("[data-ask-compact-header]").count() == 0
        assert page.locator("[data-ask-chats-trigger]").count() == 0
        assert page.locator("#ask-history-rail").count() == 0

        page.route("**/api/inquire/chat", answer)
        composer(page).fill("Stateless Ask question")
        composer(page).press("Enter")
        wait_answers(page, 1)
        assert not requests, requests
        check_common(page, problems, "stateless Ask page")
    finally:
        page.unroute("**/api/inquire/chat")
        page.remove_listener("request", record)
        chats.enable(True)
