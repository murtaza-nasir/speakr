"""Browser test of right-to-left text in the recording page (#414).

Each paragraph takes its direction from its own text: an Arabic segment of
the transcript reads right to left, in the simple and the bubble view, next
to an English one that stays left to right. The recording's title in the
header and in the list, and the question and answer of the recording chat,
do the same.

The direction is read from the rendered text: in a right-to-left paragraph
the full stop at the end of an Arabic sentence is shown left of its first
letter, in a left-to-right one right of it.

The answers of the seeded recording (title and transcript) and of the chat
are replaced in the browser, so nothing is stored. The account's UI theme is
set to the default theme, whose templates these are, and put back at the
end. It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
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

from browser_checks import (PageProblems, check_common, fetch_unconditional, login, metadata_patch,
                            precondition_unmet, transcript_answer)  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
WAIT = 15000

TITLE = "اجتماع الميزانية."
ARABIC = "الميزانية للعام القادم جاهزة."
ENGLISH = "The budget for next year is ready."
QUESTION = "من تحدث أولاً?"
ANSWER = "تحدث المدير أولاً."
SEGMENTS = [{"speaker": f"SPEAKER_0{i % 2}", "sentence": ARABIC if i % 2 == 0 else ENGLISH,
             "start_time": i * 6.0, "end_time": i * 6.0 + 5.5} for i in range(4)]

# "rtl" when the last letter of the element's text is shown left of the first
DIRECTION = """(el) => {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const chars = [];
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        for (let i = 0; i < node.data.length; i++) if (node.data[i].trim()) chars.push([node, i]);
    }
    const x = ([node, i]) => {
        const range = document.createRange();
        range.setStart(node, i);
        range.setEnd(node, i + 1);
        const r = range.getBoundingClientRect();
        return r.left + r.width / 2;
    };
    return x(chars[0]) > x(chars[chars.length - 1]) ? 'rtl' : 'ltr';
}"""


def set_ui_theme(page, theme):
    token = page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
    response = page.request.post(f"{BASE}/api/user/preferences", data=json.dumps({"ui_theme": theme}),
                                 headers={"X-CSRFToken": token, "Content-Type": "application/json"})
    assert response.ok, f"could not save the UI theme: HTTP {response.status}"


def direction(locator):
    locator.wait_for(state="visible", timeout=WAIT)
    return locator.evaluate(DIRECTION)


@pytest.fixture(scope="module")
def session():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US",
                                      service_workers="block")
        page = context.new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = page.request.get(f"{BASE}/api/recordings?per_page=50")
        ids = {r["title"]: r["id"] for r in (listing.json().get("recordings", []) if listing.ok else [])}
        if TITLES[1] not in ids:
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        rid = ids[TITLES[1]]
        page.goto(f"{BASE}/")
        saved = page.evaluate("() => document.documentElement.dataset.uiTheme || 'default'")
        set_ui_theme(page, "default")

        def listed(route):
            response = fetch_unconditional(route)
            body = response.json()
            for r in body.get("recordings", []) if isinstance(body, dict) else []:
                if r.get("id") == rid:
                    r["title"] = TITLE
            route.fulfill(response=response, json=body)

        def recording(route):
            if route.request.method != "GET":
                return route.fallback()
            response = fetch_unconditional(route)
            fields = {"title": TITLE, "transcription": json.dumps(SEGMENTS)}
            if "include=metadata" in route.request.url:
                fields = metadata_patch(fields)
            route.fulfill(response=response, json={**response.json(), **fields})

        def transcript(route):
            if route.request.method not in ("GET", "HEAD"):
                return route.fallback()
            body = transcript_answer(json.dumps(SEGMENTS))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        page.route(re.compile(r"/api/recordings(\?.*)?$"), listed)
        page.route(re.compile(rf"/api/recordings/{rid}(?:\?.*)?$"), recording)
        page.route(re.compile(rf"/api/v1/recordings/{rid}/transcript(?:\?.*)?$"), transcript)
        try:
            yield page, problems, rid
        finally:
            set_ui_theme(page, saved)
            browser.close()


def _open(page, rid, view):
    page.goto(f"{BASE}/")
    page.evaluate("(view) => localStorage.setItem('transcriptionViewMode', view)", view)
    page.goto(f"{BASE}/recordings/{rid}")


@pytest.mark.parametrize("view,text", [("simple", ".speaker-text"), ("bubble", ".speaker-bubble-content")])
def test_each_transcript_segment_and_the_title_follow_their_own_text(session, view, text):
    page, problems, rid = session
    _open(page, rid, view)
    assert direction(page.locator(text).filter(has_text=ARABIC).first) == "rtl"
    assert direction(page.locator(text).filter(has_text=ENGLISH).first) == "ltr"
    assert direction(page.locator("header h1").filter(has_text=TITLE)) == "rtl", "the title in the header"
    assert direction(page.locator("h4").filter(has_text=TITLE).first) == "rtl", "the title in the list"
    check_common(page, problems, f"/recordings/{rid} ({view})")


def test_the_chat_question_and_answer_follow_their_own_text(session):
    page, problems, rid = session

    def answer(route):
        events = [{"delta": ANSWER}, {"end_of_stream": True}]
        route.fulfill(status=200, content_type="text/event-stream",
                      body="".join(f"data: {json.dumps(e)}\n\n" for e in events))

    _open(page, rid, "simple")
    page.route("**/chat", answer)
    try:
        page.locator(".floating-chat-fab").click()
        panel = page.locator(".floating-chat-panel")
        panel.locator("textarea.field").fill(QUESTION)
        panel.locator("textarea.field").press("Enter")
        assert direction(panel.locator(".bidi-auto").filter(has_text=QUESTION)) == "rtl", "the question"
        assert direction(panel.locator(".bidi-auto").filter(has_text=ANSWER)) == "rtl", "the answer"
        check_common(page, problems, f"/recordings/{rid} chat")
    finally:
        page.unroute("**/chat")
