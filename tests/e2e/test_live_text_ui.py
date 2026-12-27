"""Browser test of live text on the recording screen (composables/live-text.js).

The sound is synthetic, as in test_silence_warning_ui.py: a tone of two
seconds and a short pause, again and again. The recorder, the audio worklet
and the cutting into pieces are real; the answers of /live-text are given by
the test, so no transcription service is needed (tests/test_live_text.py
covers the server).

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set, screenshots are saved there.
"""

import io
import json
import os
import re
import sys
import wave

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import en, login  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS", "")
WAIT = 20000
DESKTOP, PHONE = {"width": 1400, "height": 900}, {"width": 390, "height": 844}
PANEL = "section[data-live-text]"
LINES = [
    "Good morning, everyone. Let us start with the budget for the spring.",
    "The printer contract ends in March, so we need a decision before then.",
    "I can ask for two more offers this week and send them around on Friday.",
    "That works for me. Who takes the notes for the meeting with the landlord?",
]

# A microphone with a tone of two seconds and a pause of 0.6 s, in turn.
MICROPHONE = """() => {
    const md = navigator.mediaDevices;
    if (!md) return;
    md.getUserMedia = async () => {
        const ac = new AudioContext();
        await ac.resume();
        const osc = ac.createOscillator(), gain = ac.createGain(), dest = ac.createMediaStreamDestination();
        gain.gain.value = 0;
        for (let i = 0; i < 200; i++) {
            gain.gain.setValueAtTime(0.1, ac.currentTime + i * 2.6);
            gain.gain.setValueAtTime(0, ac.currentTime + i * 2.6 + 2);
        }
        osc.connect(gain).connect(dest);
        osc.start();
        return dest.stream;
    };
}"""


def api(page, method, path, body=None):
    token = page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
    answer = page.request.fetch(f"{BASE}{path}", method=method, data=json.dumps(body or {}),
                                headers={"X-CSRFToken": token, "Content-Type": "application/json"})
    assert answer.ok, f"{path}: HTTP {answer.status}"


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                           "--autoplay-policy=no-user-gesture-required"])
        yield instance
        instance.close()


@pytest.fixture(scope="module")
def cookies(browser):
    """One sign-in for the file, with live text on until the file ends."""
    ctx = browser.new_context(locale="en-US")
    page = ctx.new_page()
    login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    api(page, "POST", "/admin/settings", {"key": "enable_live_text", "value": "true"})
    yield ctx.cookies()
    api(page, "POST", "/admin/settings", {"key": "enable_live_text", "value": ""})
    api(page, "POST", "/api/user/preferences", {"dark_mode": False})
    ctx.close()


class Service:
    """The answers of /live-text. `status` is the answer to a piece."""

    def __init__(self, page):
        self.pieces, self.calls, self.status, self.start_status = [], [], 200, 201
        self.questions, self.kept = [], False
        page.route(re.compile(r"/live-text(/|$)"), self.answer)

    def answer(self, route):
        request, path = route.request, route.request.url.split("/live-text", 1)[1]
        self.calls.append((request.method, path))
        if path == "":
            return route.fulfill(status=self.start_status, json={"id": "live-1", "max_piece_seconds": 35,
                                                                    "used_as_transcript": self.kept})
        if path == "/live-1/chat":
            self.questions.append(request.post_data_json)
            source = {"marker": '[S1 "ends in March"]', "index": 1, "quote": "ends in March", "start_time": 9.9,
                      "speaker": "Dana", "verified": True}
            events = [{"source": source}, {"delta": 'The contract ends in March [S1 "ends in March"].'}, {"end_of_stream": True}]
            return route.fulfill(content_type="text/event-stream", body="".join(f"data: {json.dumps(e)}\n\n" for e in events))
        match = re.match(r"/live-1/pieces/(\d+)\?start_ms=(\d+)$", path)
        if not match:
            return route.fulfill(status=204)
        if self.status != 200:
            return route.fulfill(status=self.status, json={"code": "live_text_busy"})
        number, start = int(match[1]), int(match[2]) / 1000
        self.pieces.append((number, start, request.post_data_buffer))
        return route.fulfill(json={"segments": [{"id": number, "start_time": start, "end_time": start + 4,
                                                 "text": LINES[(number - 1) % len(LINES)],
                                                 "speaker": f"SPEAKER_0{(number - 1) % 2}"}],
                                   "speakers": {"SPEAKER_01": "Dana"}})


@pytest.fixture
def open_page(browser, cookies):
    contexts = []

    def make(viewport=DESKTOP, dark=False, wait=True, start_status=201):
        ctx = browser.new_context(viewport=viewport, locale="en-US", permissions=["microphone"])
        contexts.append(ctx)
        ctx.add_cookies(cookies)
        ctx.add_init_script(f"({MICROPHONE})();")
        page = ctx.new_page()
        api(page, "POST", "/api/user/preferences", {"dark_mode": dark})
        page.on("dialog", lambda d: d.accept())
        page.js_errors = []
        page.on("pageerror", lambda e: page.js_errors.append(str(e)))
        service = Service(page)
        service.start_status = start_status
        page.goto(f"{BASE}/")
        page.wait_for_function("() => !!document.querySelector('[data-v-app]')", timeout=WAIT)
        page.wait_for_function("() => !document.documentElement.classList.contains('app-loading')", timeout=WAIT)
        return page, service

    yield make
    for ctx in contexts:
        ctx.close()


def record(page):
    page.set_viewport_size(DESKTOP) if page.viewport_size["width"] < 500 else None
    page.locator(f'button.header-action[aria-label="{en("nav.newRecording")}"]:visible').first.click()
    page.locator("#upload-tab-record").click()
    page.locator('#upload-panel-record [role="radio"]', has_text=en("recording.microphone")).first.click()
    page.locator(".modal-footer button", has_text=en("buttons.startRecording")).click()
    page.locator("button", has_text=en("recording.stopRecording")).first.wait_for(state="visible", timeout=WAIT)


def shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(SHOTS, f"live-{name}.png"))


def lines(page, count, timeout=45000):
    page.wait_for_function(f"() => document.querySelectorAll('.lt-line').length >= {count}", timeout=timeout)


def stop(page):
    page.locator("button", has_text=en("recording.stopRecording")).first.click()


def discard(page):
    page.locator("button", has_text=en("help.discard")).first.click()
    confirm = page.locator("[data-app-dialog-confirm]")
    try:
        confirm.wait_for(state="visible", timeout=3000)
        confirm.click()
    except playwright_api.TimeoutError:
        pass


def fits(page):
    return page.evaluate("() => document.scrollingElement.scrollWidth <= window.innerWidth")


def test_text_appears_and_goes_into_the_notes(open_page):
    page, service = open_page()
    record(page)
    assert page.locator(".lt-empty").inner_text() == en("liveText.waiting")
    shot(page, "desktop-start")
    lines(page, 2)
    shot(page, "desktop-light")
    assert fits(page)

    number, start, data = service.pieces[0]
    assert number == 1 and start < 1.5
    with wave.open(io.BytesIO(data)) as piece:
        assert (piece.getframerate(), piece.getnchannels(), piece.getsampwidth()) == (16000, 1, 2)
        assert 7 < piece.getnframes() / 16000 < 21
        assert max(piece.readframes(16000)) > 0
    assert service.pieces[1][1] > start + 7

    line = page.locator(".lt-line").first
    line.hover()
    line.locator(".lt-add").click()
    notes = page.evaluate("() => document.querySelector('.lt-notes .CodeMirror').CodeMirror.getValue()")
    assert re.match(r"> \[00:0\d\] Speaker 1: " + re.escape(LINES[0]), notes), notes
    assert page.locator(".lt-speaker").all_inner_texts()[:2] == ["Speaker 1", "Dana"]

    stop(page)
    page.wait_for_timeout(1500)
    assert ("POST", "/live-1/end") in service.calls
    discard(page)
    page.wait_for_timeout(500)
    assert ("DELETE", "/live-1") in service.calls
    assert page.js_errors == []


def test_hidden_live_text_sends_nothing_and_stays_hidden(open_page):
    page, service = open_page()
    record(page)
    page.locator("[data-live-text-hide]").click()
    page.locator(PANEL).wait_for(state="detached")
    page.wait_for_timeout(500)
    sent = len(service.pieces)
    shot(page, "desktop-hidden")
    page.wait_for_timeout(12000)
    assert len(service.pieces) <= sent + 1, "sound was sent while live text was hidden"
    page.locator("[data-live-text-show]").click()
    page.locator(PANEL).wait_for(state="visible")
    stop(page)
    discard(page)
    assert page.js_errors == []


def test_a_busy_or_missing_service_does_not_touch_the_recording(open_page):
    page, service = open_page(dark=True)
    record(page)
    lines(page, 1)
    service.status = 503
    page.locator("[data-live-text-notice]").wait_for(state="visible", timeout=75000)
    shot(page, "desktop-dark-behind")
    before = page.locator(".lt-time").inner_text()
    page.wait_for_timeout(2100)
    assert page.locator(".lt-time").inner_text() != before
    service.status = 200
    page.locator("[data-live-text-notice]").wait_for(state="detached", timeout=30000)
    service.status = 403
    page.locator("[data-live-text-notice]", has_text=en("liveText.failed")).wait_for(state="visible", timeout=40000)
    stop(page)
    page.locator("audio").first.wait_for(state="attached", timeout=WAIT)
    discard(page)
    assert page.js_errors == []


def test_on_a_phone(open_page):
    page, _ = open_page()
    record(page)
    page.set_viewport_size(PHONE)
    lines(page, 1)
    assert page.locator(PANEL).is_hidden() and page.locator(".lt-peek").is_visible()
    assert fits(page)
    shot(page, "phone-notes")
    page.locator("[data-live-text-tab]").click()
    page.locator(PANEL).wait_for(state="visible")
    assert page.locator(".lt-peek").is_hidden() and page.locator(".lt-notes").is_hidden()
    lines(page, 2)
    assert fits(page)
    shot(page, "phone-text")
    stop(page)
    discard(page)
    assert page.js_errors == []


def test_scrolling_back_stops_the_following(open_page):
    page, _ = open_page(viewport={"width": 1400, "height": 420})
    record(page)
    lines(page, 3, timeout=60000)
    scroll = page.locator(".lt-scroll")
    at_end = "(el) => el.scrollHeight - el.scrollTop - el.clientHeight < 40"
    page.wait_for_timeout(300)
    assert scroll.evaluate("(el) => el.scrollHeight > el.clientHeight + 60"), "the text does not fill the panel"
    assert scroll.evaluate(at_end)
    scroll.evaluate("(el) => { el.scrollTop = 0; }")
    latest = page.locator("[data-live-text-latest]")
    latest.wait_for(state="visible")
    shot(page, "desktop-scrolled")
    lines(page, 4)
    page.wait_for_timeout(300)
    assert scroll.evaluate("(el) => el.scrollTop") == 0, "new text moved the reader"
    latest.click()
    latest.wait_for(state="detached")
    assert scroll.evaluate(at_end)
    stop(page)
    discard(page)
    assert page.js_errors == []


def test_the_start_can_fail(open_page):
    page, service = open_page(start_status=409)
    record(page)
    page.locator("[data-live-text-notice]").wait_for(state="visible", timeout=WAIT)
    assert service.pieces == []
    page.locator("button", has_text=en("recording.pauseRecording")).first.click()
    page.locator(".lt-status", has_text=en("recording.recordingPaused")).wait_for(state="visible")
    assert page.locator(".lt-paused").is_visible()
    shot(page, "desktop-paused")
    stop(page)
    discard(page)
    assert page.js_errors == []


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
def test_ambrose_answers_about_the_text_so_far(open_page, phone):
    page, service = open_page(dark=phone)
    record(page)
    if phone:
        page.set_viewport_size(PHONE)
    page.locator("[data-live-text-ask-tab]" if phone else "[data-live-text-ask]").click()
    question = page.locator("[data-live-text-chat] textarea")
    assert question.is_disabled(), "a question was possible without any text"
    shot(page, f"ask-empty-{'phone' if phone else 'desktop'}")
    lines(page, 2)
    question.fill("When does the contract end?")
    question.press("Enter")
    answer = page.locator("[data-live-text-chat] .ai-message", has_text="The contract ends in March")
    answer.wait_for(state="visible", timeout=WAIT)
    assert service.questions[0]["message"] == "When does the contract end?" and service.questions[0]["message_history"] == []
    assert fits(page)
    shot(page, f"ask-{'phone' if phone else 'desktop'}")
    page.locator("[data-live-text-chat] [data-seek]").first.click()
    page.locator(".lt-line--found").wait_for(state="visible", timeout=2000)
    clear = page.locator("[data-live-text-clear]")
    assert clear.count() == 0, "the chat can be cleared only where it is shown"
    page.locator("[data-live-text-ask-tab]" if phone else "[data-live-text-ask]").click()
    clear.click()
    assert page.locator("[data-live-text-chat] .message").count() == 0 and clear.count() == 0
    question.fill("And now?")
    question.press("Enter")
    answer.wait_for(state="visible", timeout=WAIT)
    assert service.questions[1]["message_history"] == [], "the cleared chat was sent with the next question"
    stop(page)
    discard(page)
    assert page.js_errors == []


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "draft"])
def test_the_upload_names_a_live_text_that_becomes_the_transcript(open_page, kept):
    page, service = open_page()
    service.kept, uploads = kept, []

    def answer(route):
        uploads.append(route.request.post_data_buffer)
        route.fulfill(status=409, json={"error": "stopped by the test", "code": "upload_canceled"})
    page.route(re.compile(r"/upload$"), answer)
    record(page)
    lines(page, 1)
    stop(page)
    page.locator("button:visible", has_text=en("help.uploadRecordingNotes")).first.click()
    page.wait_for_timeout(500)
    deadline = 40
    while not uploads and deadline:
        page.wait_for_timeout(500)
        deadline -= 1
    fields = dict(re.findall(rb'name="(live_text_\w+)"\r\n\r\n([^\r]*)', uploads[0]))
    if kept:
        assert fields[b"live_text_id"] == b"live-1" and int(fields[b"live_text_ms"]) > 7000
    else:
        assert fields == {}
    # A draft is removed by the browser, the other one by the server.
    assert (("DELETE", "/live-1") in service.calls) is not kept
    assert page.js_errors == []
