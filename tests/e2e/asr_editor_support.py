"""The segment transcript editor page object for the browser tests.

Moved verbatim out of test_asr_editor_ui.py so test_trim_ui.py no longer
imports from another test module.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from browser_checks import PageProblems, check_common, en, login, open_page  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402
BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")


CANVAS = "[data-asr-timeline-canvas]"


DIALOG = "[data-app-dialog]"


TL = f"document.querySelector('{CANVAS}').__tl"


class Editor:
    """The signed-in admin with one page, and the editor's parts on it."""

    def __init__(self, browser, viewport):
        self.context = browser.new_context(viewport=viewport, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        # The app asks in its own dialogs (static/js/app-dialog.js): a dialog
        # of the browser is recorded here and fails the test's check
        self.native = []
        self.page.on("dialog", self._dialog)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.problems.reset()
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items if r.get("title") in TITLES}

    def close(self):
        self.context.close()

    def _dialog(self, dialog):
        self.native.append(f"{dialog.message} (during {os.environ.get('PYTEST_CURRENT_TEST', '?')})")
        dialog.dismiss()

    # -- the stored transcript, through the app's own routes ---------------

    def csrf(self):
        return self.page.locator('meta[name="csrf-token"]').first.get_attribute("content")

    def store(self, recording_id, segments):
        """Save a transcript the way the editor does (needs an open app page for the token)."""
        if "/login" in self.page.url or self.page.url == "about:blank" or not self.page.url.startswith(BASE):
            self.page.goto(f"{BASE}/recordings/{recording_id}")
            self.page.wait_for_load_state("load")
        response = self.page.request.post(
            f"{BASE}/recording/{recording_id}/update_transcription",
            headers={"X-CSRFToken": self.csrf(), "Content-Type": "application/json"},
            data=json.dumps({"transcription": json.dumps(segments)}), timeout=120000)
        assert response.ok, f"could not store the transcript: HTTP {response.status}"

    def stored(self, recording_id):
        response = self.page.request.get(f"{BASE}/api/recordings/{recording_id}", timeout=120000)
        assert response.ok, f"could not read the recording: HTTP {response.status}"
        return json.loads(response.json()["transcription"])

    # -- the editor --------------------------------------------------------------

    def open(self, recording_id, settle_ms=1500):
        """Open the recording and its editor. Returns the seconds from the click to the first row."""
        path = f"/recordings/{recording_id}"
        open_page(self.page, self.problems, BASE, path, settle_ms=settle_ms)
        # A draft of an earlier test would be offered here
        self.page.evaluate("() => Object.keys(localStorage).filter(k => k.startsWith('speakr.asrDraft.')).forEach(k => localStorage.removeItem(k))")
        return self.click_edit()

    def click_edit(self):
        button = self.page.locator(f"button[title='{en('tooltips.editTranscript')}']:visible").first
        more = self.page.locator("[data-phone-more]")
        if more.count():
            # On a phone the editor is opened from the sheet behind More
            more.click()
            button = self.page.locator('[data-phone-action="edit-transcript"]')
        button.wait_for(state="visible", timeout=30000)
        started = time.monotonic()
        button.click()
        self.page.locator(ROW).first.wait_for(state="visible", timeout=60000)
        seconds = time.monotonic() - started
        self.opened()
        return seconds

    def opened(self):
        """Wait until the dialog has finished opening. It opens with a short scale and
        slide animation (a sheet that slides up on a phone); while it runs, nothing in it
        is where it will be: a point computed on the timeline then misses an edge by a
        few pixels, and a measured position is off by the rest of the slide."""
        self.page.wait_for_function(
            "() => { const m = document.querySelector('.asr-editor-modal'); if (!m) return false; "
            "const o = m.closest('.modal-overlay'); "
            "return [...m.getAnimations(), ...(o ? o.getAnimations() : [])].every(a => a.playState === 'finished'); }",
            timeout=10000)

    def rows(self):
        return self.page.locator(ROW)

    def texts(self):
        return self.page.eval_on_selector_all(TEXT, "els => els.map(e => e.value)")

    def speakers(self):
        return self.page.eval_on_selector_all(f"{ROW} .asr-seg__chip", "els => els.map(e => e.textContent.trim())")

    def clocks(self):
        return self.page.eval_on_selector_all(f"{ROW} .asr-seg__time", "els => els.map(e => e.textContent.trim())")

    def text_box(self, index):
        return self.page.locator(f"{ROW}[data-index='{index}'] textarea")

    def caret_in(self, index, position):
        """Put the text cursor of a row at a character position (None: the end)."""
        box = self.text_box(index)
        box.click()
        box.evaluate("(el, pos) => { const p = pos == null ? el.value.length : pos; el.setSelectionRange(p, p); }", position)

    def focused(self):
        """(row index, cursor position) of the text field that has focus, or None."""
        return self.page.evaluate("""() => {
            const el = document.activeElement;
            if (!el || el.tagName !== 'TEXTAREA' || !el.closest('.asr-seg')) return null;
            return [Number(el.closest('.asr-seg').dataset.index), el.selectionStart];
        }""")

    def select_row(self, index, modifiers=None):
        """Click a row beside its text: it is selected and keys go to the list."""
        self.page.locator(f"{ROW}[data-index='{index}'] .asr-seg__meta").click(position={"x": 2, "y": 2}, modifiers=modifiers or [])

    def selected(self):
        return self.page.eval_on_selector_all(f"{ROW}.asr-seg--selected", "els => els.map(e => Number(e.dataset.index))")

    def action(self, name):
        return self.page.locator(f"[data-asr-action='{name}']:visible").first

    def dirty(self):
        return self.page.locator("[data-asr-dirty]").count() == 1

    def save(self, timeout=60000):
        self.action("save").click()
        self.page.locator(".asr-editor-modal .pill-status--success").wait_for(state="visible", timeout=timeout)
        self.page.wait_for_function("() => !document.querySelector('[data-asr-dirty]')", timeout=timeout)

    def question(self):
        """The app's own dialog: the question it asks before something is discarded or deleted."""
        return self.page.locator(DIALOG)

    def discard(self):
        """Close the editor, agreeing to discard when it asks."""
        self.page.locator(".asr-editor-modal .modal-close").click()
        self.page.wait_for_function(
            f"() => !document.querySelector('.asr-editor-modal') || !!document.querySelector('{DIALOG}')", timeout=10000)
        if self.question().count():
            self.question().locator("[data-app-dialog-confirm]").click()
        self.page.locator(".asr-editor-modal").wait_for(state="detached", timeout=10000)

    def check(self, label):
        check_common(self.page, self.problems, label)
        assert not self.native, f"{label}: a dialog of the browser was shown: {self.native}"

    # -- the timeline ------------------------------------------------------------

    def tl(self, expression):
        """A value of the timeline's handle, e.g. tl('view.pps')."""
        return self.page.evaluate(f"() => {TL}.{expression}")

    def tl_ready(self, waveform=True):
        self.page.locator(CANVAS).wait_for(state="visible", timeout=10000)
        self.page.wait_for_function(f"() => {TL} && {TL}.width > 0 && {TL}.stats.frames > 0", timeout=10000)
        self.opened()
        if waveform:
            self.page.wait_for_function(f"() => {TL}.waveform === 'ready'", timeout=30000)

    def tl_point(self, seconds, lane=None, dx=0):
        """Page coordinates of a time on the timeline: in a lane, or on the ruler (lane None)."""
        y = "h.laneY(lane)" if lane is not None else "10"
        return self.page.evaluate(
            f"([t, lane, dx]) => {{ const c = document.querySelector('{CANVAS}'); const r = c.getBoundingClientRect(); "
            f"const h = c.__tl; return [r.left + h.xOf(t) + dx, r.top + {y}]; }}", [seconds, lane, dx])

    def tl_drag(self, start, end, keys=(), steps=8, before_release=None):
        """Drag with the mouse from one page point to another, with modifier keys held while moving."""
        mouse = self.page.mouse
        mouse.move(*start)
        mouse.down()
        for key in keys:
            self.page.keyboard.down(key)
        mouse.move(*end, steps=steps)
        if before_release:
            before_release()
        mouse.up()
        for key in keys:
            self.page.keyboard.up(key)
        self.page.wait_for_timeout(150)

    def tl_lanes(self, count):
        """The lanes, once the timeline has drawn the model's `count` speakers (it rebuilds them with its next frame)."""
        self.page.wait_for_function(f"(n) => {TL}.lanes.length === n", arg=count, timeout=5000)
        return self.tl("lanes")

    def lane_offers(self, words):
        """Wait until the lane headers offer exactly these voice-match buttons (they follow the model with the next frame)."""
        try:
            self.page.wait_for_function(
                "(words) => JSON.stringify([...document.querySelectorAll(\"[data-asr-action='timeline-accept']\")].map(e => e.textContent.trim())) === JSON.stringify(words)",
                arg=words, timeout=5000)
        except Exception:
            found = self.page.eval_on_selector_all("[data-asr-action='timeline-accept']", "els => els.map(e => e.textContent.trim())")
            raise AssertionError(f"the lane headers offer {found}, not {words}")

    def tl_segments(self):
        return self.tl("segments")

    def lanes_are(self, expected):
        """Wait until the timeline has exactly these lanes, as (name, segments) in order, canvas and headers alike."""
        want = [[name, count] for name, count in expected]
        try:
            self.page.wait_for_function(
                f"(want) => JSON.stringify({TL}.lanes.map(l => [l.name, l.count])) === JSON.stringify(want) && "
                "JSON.stringify([...document.querySelectorAll('.asr-tl__lane .asr-tl__name-text')].map(e => e.textContent.trim())) === JSON.stringify(want.map(l => l[0]))",
                arg=want, timeout=5000)
        except Exception:
            heads = self.page.eval_on_selector_all(".asr-tl__lane .asr-tl__name-text", "els => els.map(e => e.textContent.trim())")
            raise AssertionError(f"the lanes are {self.tl('lanes')} with the headers {heads}, not {want}")

    def speakers_are(self, expected):
        """Wait until the rows show these speakers (the rows follow the model with the next render)."""
        try:
            self.page.wait_for_function(
                f"(want) => JSON.stringify([...document.querySelectorAll(\"{ROW} .asr-seg__chip\")].map(e => e.textContent.trim())) === JSON.stringify(want)",
                arg=list(expected), timeout=5000)
        except Exception:
            raise AssertionError(f"the rows show {self.speakers()}, not {list(expected)}")

    def undo_depth(self, depth):
        self.page.wait_for_function(f"(n) => {TL}.undoDepth === n", arg=depth, timeout=5000)

    def lane_name(self, index):
        """The name button of a lane header."""
        return self.page.locator(f".asr-tl__lane[data-asr-lane='{index}'] [data-asr-action='lane-rename']")

    def lane_picker(self, index, name):
        """Open the speaker picker of a whole speaker from its lane header. Returns the picker."""
        self.lane_name(index).click()
        picker = self.page.locator("[data-asr-popover='picker'][data-asr-picker-scope='speaker']")
        picker.wait_for(state="visible", timeout=5000)
        assert picker.locator("[data-asr-picker-heading]").inner_text().strip() == en("asrEditor.renameSpeaker").replace("{{name}}", name)
        return picker

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))
_example = read_example()


ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))


ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)


SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")


ROW = ".asr-pane .asr-seg"


TEXT = ".asr-pane .asr-seg textarea"
