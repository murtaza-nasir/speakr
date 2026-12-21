"""The signed-in admin app page object for the browser tests.

Moved verbatim out of test_keyboard_shortcuts_ui.py so
test_notification_menu_ui.py no longer imports from another test module.
"""
import datetime
import json
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, login  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
DESKTOP = {"width": 1280, "height": 800}
WAIT = 30000
HELP = "[data-shortcut-help]"
DIALOG = "[data-app-dialog]"
def iso(seconds_ago=0):
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


MEETING_TITLE = TITLES[1]

MODAL = ".modal-overlay:not(.app-dialog):visible"

AUDIO = """() => {
    const a = [...document.querySelectorAll('audio, video')].find((el) => el.currentSrc || el.src);
    return a ? { paused: a.paused, time: a.currentTime, rate: a.playbackRate, ready: a.readyState, duration: a.duration } : null;
}"""


class App:
    """The signed-in admin, with the queue's answer given by the test."""

    signed_in = None

    def __init__(self, browser, viewport=None, dark=False):
        viewport = viewport or DESKTOP
        phone = viewport["width"] < 768
        self.phone = phone
        # Answers are changed on their way to the browser, which a route can
        # only do while no service worker answers the request
        self.context = browser.new_context(viewport=viewport, locale="en-US", timezone_id="UTC", is_mobile=phone, has_touch=phone,
                                           color_scheme="dark" if dark else "light", storage_state=App.signed_in,
                                           service_workers="block")
        self.context.add_init_script("try { localStorage.setItem('darkMode', '%s'); } catch (e) {}" % ("true" if dark else "false"))
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.dialogs = []
        self.page.on("dialog", self._dialog)
        self.jobs = []
        self.patches = {}
        if App.signed_in is None:
            login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
            App.signed_in = self.context.storage_state()
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items if r.get("title") in TITLES}
        self.page.route(re.compile(r"/api/recordings/job-queue-status$"), self._status)
        self.page.route(re.compile(r"/api/recordings/\d+$"), self._recording)

    def _dialog(self, dialog):
        self.dialogs.append(dialog.message)
        dialog.dismiss()

    def _status(self, route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"server_time": iso(), "jobs": self.jobs}))

    def _recording(self, route):
        """A seeded recording may be changed on its way to the page."""
        recording_id = int(route.request.url.rsplit("/", 1)[1])
        patch = self.patches.get(recording_id)
        if route.request.method != "GET" or not patch:
            return route.continue_()
        response = route.fetch()
        body = response.json()
        body.update(patch)
        route.fulfill(response=response, body=json.dumps(body), headers={**response.headers, "content-type": "application/json"})

    # ---- the page ----------------------------------------------------------

    def close(self):
        self.context.close()

    def csrf(self):
        return self.page.locator('meta[name="csrf-token"]').first.get_attribute("content")

    def set_prefs(self, **prefs):
        response = self.page.request.post(f"{BASE}/api/user/preferences", headers={"X-CSRFToken": self.csrf(), "Content-Type": "application/json"},
                                          data=json.dumps(prefs))
        assert response.ok, f"could not save {prefs}: HTTP {response.status}"

    def record(self, title):
        """The recording as the instance has it."""
        return self.page.request.get(f"{BASE}/api/recordings/{self.ids[title]}").json()

    def leave(self):
        self.page.goto("about:blank")
        self.page.wait_for_timeout(300)
        self.problems.reset()

    def open(self, recording=MEETING_TITLE):
        """Open the app on a recording (or on the list with None)."""
        self.leave()
        if recording is None:
            self.page.goto(f"{BASE}/")
            self.page.evaluate("() => localStorage.removeItem('lastSelectedRecordingId')")
            self.page.goto(f"{BASE}/")
        else:
            self.page.goto(f"{BASE}/recordings/{self.ids[recording]}")
        try:
            self.page.locator("aside.sidebar").wait_for(state="attached", timeout=60000)
        except Exception as error:
            raise AssertionError(f"the app did not load: {self.page.url} shows {self.page.inner_text('body')[:300]!r}") from error
        if recording is not None and self.phone:
            self.page.locator('[data-phone-bar="recording"]').wait_for(state="visible", timeout=60000)
            self.wait("() => { const el = document.querySelector('[data-phone-detail]'); return !!el && el.dataset.phoneRecord === 'full'; }", timeout=120000)
        elif recording is not None:
            self.page.locator("#mainContentColumns").wait_for(state="visible", timeout=60000)
            # The full record has arrived: its transcript is on the page
            self.page.locator("[data-tv-list]").first.wait_for(state="attached", timeout=60000)
        else:
            self.page.locator("aside.sidebar .recording-group > *").first.wait_for(state="visible", timeout=60000)
        self.rendered()

    def open_page(self, path):
        """Open a page outside the main app and wait for its header."""
        self.leave()
        self.page.goto(f"{BASE}{path}")
        self.page.locator("[data-user-menu-toggle]").wait_for(state="visible", timeout=60000)
        self.rendered()

    def rendered(self):
        """Two frames later: what the app was told is on the page."""
        self.page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 50))))")

    def wait(self, script, arg=None, timeout=WAIT):
        self.page.wait_for_function(script, arg=arg, timeout=timeout)

    def press(self, *keys):
        """Press keys one after the other, with the page rendered after each."""
        for key in keys:
            self.page.keyboard.press(key)
            try:
                self.rendered()
            except playwright_api.Error:
                # The key opened another page
                self.page.wait_for_load_state("load")

    def blur(self):
        """Take the focus out of any field, as a click on an empty part of the page does."""
        self.page.evaluate("() => { if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); }")

    def cursor(self):
        """The id of the framed row of the list, or None."""
        return self.page.evaluate("""() => {
            const row = [...document.querySelectorAll('.recording-row[data-kbd-cursor]')].find((el) => el.getClientRects().length);
            return row ? Number(row.dataset.recordingId) : null;
        }""")

    def row_ids(self):
        return self.page.evaluate("() => [...document.querySelectorAll('aside.sidebar .recording-row')].filter((el) => el.getClientRects().length).map((el) => Number(el.dataset.recordingId))")

    def open_id(self):
        """The id of the open recording, from the address."""
        match = re.search(r"/recordings/(\d+)", self.page.url)
        return int(match.group(1)) if match else None

    def audio(self):
        return self.page.evaluate(AUDIO)

    def help_open(self):
        return self.page.locator(HELP).count() == 1 and self.page.locator(HELP).is_visible()

    def nothing_opened(self, label):
        assert self.page.locator(DIALOG).count() == 0, f"{label}: a dialog was opened"
        assert self.page.locator(MODAL).count() == 0, f"{label}: a modal was opened"

    def check(self, label, utilities=True):
        assert not self.dialogs, f"{label}: a dialog of the browser was shown: {self.dialogs}"
        if utilities:
            return check_common(self.page, self.problems, label)
        body = self.page.inner_text("body")
        leftovers = [m for m in ("${", "{{") if m in body]
        assert not leftovers, f"{label}: template text left in the page: {leftovers}"
        assert not self.problems.failed, f"{label}: failed requests: {self.problems.failed}"
        assert not self.problems.errors, f"{label}: JavaScript errors: {self.problems.errors}"

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(300)
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))

    def set_shortcuts(self, on):
        """Turn the account's keyboard shortcuts on or off with the checkbox under Account, Preferences."""
        self.open_page("/account")
        page = self.page
        page.locator('button:has([data-i18n="accountTabs.preferences"]), a:has([data-i18n="accountTabs.preferences"])').first.click()
        box = page.locator("#prefKeyboardShortcuts")
        box.wait_for(state="visible", timeout=WAIT)
        box.scroll_into_view_if_needed()
        if box.is_checked() != on:
            box.click()
        assert box.is_checked() == on
        with page.expect_response(lambda r: r.url.rstrip("/").endswith("/account") and r.request.method == "POST", timeout=WAIT) as saved:
            page.locator('button[type="submit"][form="preferencesForm"]').click()
        assert saved.value.ok, f"the preferences were not saved: HTTP {saved.value.status}"
