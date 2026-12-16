"""Browser test of the speaker stats of a recording.

On a desktop screen the stats are a folded section at the end of the Summary
tab, headed "Stats" with the number of speakers; the right pane has no Stats
tab. What is checked, on the seeded meeting (two speakers):

- the section is closed in a browser that has not opened it, and the browser
  keeps whether it is open: after a reload, and for the next recording;
- the section is also there while the recording has no summary;
- with "Show speaker stats" turned off under Account, Preferences the section
  is gone, the 3 key does nothing, and a phone has no stats button and no
  stats row in the actions of a recording; turned on again, they are back.

    SPEAKR_BROWSER_SMOKE=1 python -m pytest tests/e2e/test_speaker_stats_ui.py -v --noconftest

With SPEAKR_E2E_SHOTS=<dir> the states are saved as screenshots.
"""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="set SPEAKR_BROWSER_SMOKE=1 with Speakr running")
playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
ADMIN = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)

LONG_TITLE, MEETING_TITLE = TITLES
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 375, "height": 812}
WAIT = 30000
FOLD = "#rightMainColumn [data-stats-fold]"

# The section as the reader sees it
STATE = """() => {
    const fold = document.querySelector('#rightMainColumn [data-stats-fold]');
    const bar = [...document.querySelectorAll('#mainContentColumns .tabs-bar')][1];
    const tabs = [...bar.querySelectorAll('.tab')].map((t) => t.querySelector('span').textContent.trim());
    if (!fold) return { fold: false, tabs };
    const body = fold.querySelector('.pane-fold__body');
    const pane = document.querySelector('#rightMainColumn').getBoundingClientRect();
    const box = fold.getBoundingClientRect();
    return {
        fold: true, tabs, open: fold.open,
        heading: [...fold.querySelectorAll('summary > span')].map((el) => el.textContent.trim()),
        body: body.checkVisibility(),
        speakers: [...fold.querySelectorAll('tbody .speaker-tablet')].map((el) => el.textContent.trim()),
        inPane: box.left >= pane.left - 1 && box.right <= pane.right + 1,
        stored: localStorage.getItem('statsExpanded'),
    };
}"""


class Session:
    """The signed-in admin in a browser context of its own (a new browser: nothing stored)."""

    def __init__(self, browser, viewport=DESKTOP):
        self.phone = viewport["width"] < 768
        # A recording is changed on its way to the page, which a route can
        # only do while no service worker answers the request
        self.context = browser.new_context(viewport=viewport, locale="en-US", is_mobile=self.phone, has_touch=self.phone,
                                           service_workers="block")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.patches = {}
        login(self.page, BASE, ADMIN, PASSWORD)
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items if r.get("title") in TITLES}
        self.page.route(re.compile(r"/api/recordings/\d+$"), self._recording)
        self.problems.reset()

    def _recording(self, route):
        patch = self.patches.get(int(route.request.url.rsplit("/", 1)[1]))
        if route.request.method != "GET" or not patch:
            return route.continue_()
        response = route.fetch()
        body = response.json()
        body.update(patch)
        route.fulfill(response=response, body=json.dumps(body), headers={**response.headers, "content-type": "application/json"})

    def open(self, title=MEETING_TITLE):
        page = self.page
        page.goto("about:blank")
        self.problems.reset()
        page.goto(f"{BASE}/recordings/{self.ids[title]}")
        if self.phone:
            page.locator('[data-phone-bar="recording"]').wait_for(state="visible", timeout=60000)
            page.wait_for_function("() => document.querySelector('[data-phone-detail]')?.dataset.phoneRecord === 'full'", timeout=120000)
        else:
            page.locator("[data-tv-list]").first.wait_for(state="attached", timeout=60000)
        self.rendered()

    def rendered(self):
        self.page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 80))))")

    def state(self):
        return self.page.evaluate(STATE)

    def check(self, label):
        check_common(self.page, self.problems, label)

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(300)
            self.page.screenshot(path=os.path.join(SHOTS, f"stats-{name}.png"), animations="disabled")

    def set_stats(self, on):
        """Turn "Show speaker stats" on or off with the checkbox under Account, Preferences."""
        page = self.page
        page.goto(f"{BASE}/account")
        page.locator('button:has([data-i18n="accountTabs.preferences"]), a:has([data-i18n="accountTabs.preferences"])').first.click()
        box = page.locator("#prefShowSpeakerStats")
        box.wait_for(state="visible", timeout=WAIT)
        box.scroll_into_view_if_needed()
        if box.is_checked() != on:
            box.click()
        assert box.is_checked() == on
        with page.expect_response(lambda r: r.url.rstrip("/").endswith("/account") and r.request.method == "POST", timeout=WAIT) as saved:
            page.locator('button[type="submit"][form="preferencesForm"]').click()
        assert saved.value.status < 400, f"the preferences were not saved: HTTP {saved.value.status}"
        page.wait_for_load_state("load")

    def close(self):
        self.context.close()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def desk(browser):
    session = Session(browser)
    if set(session.ids) != set(TITLES):
        session.close()
        precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
    yield session
    session.close()


def test_the_stats_are_a_closed_section_of_the_summary_tab(desk):
    page = desk.page
    desk.open()
    state = desk.state()
    # No Stats tab: the recording has no events, so two tabs
    assert state["tabs"] == [en("summary.title"), en("notes.title")], state
    assert state["fold"] and state["open"] is False and state["body"] is False, state
    assert state["heading"] == [en("stats.title"), "2"], state
    assert state["inPane"] and state["stored"] is None, state
    desk.shot("closed")
    desk.check("stats closed")

    # Only the Summary tab has the section
    page.locator("#rightMainColumn .tabs-bar .tab", has_text=en("notes.title")).first.click()
    desk.rendered()
    assert page.locator(FOLD).count() == 0
    page.locator("#rightMainColumn .tabs-bar .tab", has_text=en("summary.title")).first.click()
    desk.rendered()

    page.locator(f"{FOLD} > summary").click()
    page.wait_for_function("() => localStorage.getItem('statsExpanded') === 'true'")
    state = desk.state()
    assert state["open"] and state["body"], state
    assert state["speakers"] == ["SPEAKER_00", "SPEAKER_01"], state
    tiles = page.locator(f"{FOLD} .pane-fold__tiles > div")
    assert tiles.count() == 4
    # No label of a tile is broken over two lines (four tiles in a row broke "Speakers" in a pane this narrow)
    lines = page.evaluate("""() => [...document.querySelectorAll('#rightMainColumn [data-stats-fold] .pane-fold__tiles .t-label')]
        .map((el) => Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)))""")
    assert lines == [1, 1, 1, 1], lines
    desk.shot("open")
    desk.check("stats open")

    # The browser keeps it open: after a reload, and on another recording
    desk.open()
    state = desk.state()
    assert state["open"] and state["body"] and state["speakers"] == ["SPEAKER_00", "SPEAKER_01"], state
    desk.open(LONG_TITLE)
    assert desk.state()["open"], "the section did not stay open for the next recording"

    # Closed again, it stays closed
    page.locator(f"{FOLD} > summary").click()
    page.wait_for_function("() => localStorage.getItem('statsExpanded') === 'false'")
    desk.open()
    state = desk.state()
    assert state["fold"] and state["open"] is False and state["body"] is False, state
    desk.check("stats closed again")


def test_the_section_is_there_without_a_summary(desk):
    page = desk.page
    desk.patches[desk.ids[MEETING_TITLE]] = {"summary": "", "summary_html": ""}
    desk.open()
    state = desk.state()
    assert state["fold"] and state["open"] is False, state
    assert state["heading"] == [en("stats.title"), "2"]
    page.locator(f"{FOLD} > summary").click()
    desk.rendered()
    assert desk.state()["speakers"] == ["SPEAKER_00", "SPEAKER_01"]
    desk.shot("no-summary")
    desk.check("stats without a summary")


def test_the_account_can_hide_the_stats(desk, browser):
    page = desk.page
    try:
        desk.set_stats(False)
        assert not page.locator("#prefShowSpeakerStats").is_checked()
        desk.open()
        state = desk.state()
        assert state == {"fold": False, "tabs": [en("summary.title"), en("notes.title")]}, state
        assert en("stats.title") not in page.locator("#rightMainColumn").inner_text()
        # 3 has nothing to open
        page.locator("#rightMainColumn .tabs-bar .tab", has_text=en("notes.title")).first.click()
        page.keyboard.press("3")
        desk.rendered()
        assert page.evaluate("() => [...document.querySelectorAll('#mainContentColumns .tabs-bar')][1].querySelector('.tab.is-active span').textContent.trim()") == en("notes.title")
        assert page.evaluate("() => localStorage.getItem('statsExpanded')") is None
        desk.shot("hidden")
        desk.check("stats hidden")

        phone = Session(browser, PHONE)
        try:
            phone.open()
            assert phone.page.locator('[data-phone-open="stats"]').count() == 0
            phone.page.locator("[data-phone-more]").first.click()
            sheet = phone.page.locator('[data-phone-sheet="actions"] .ph-sheet')
            sheet.wait_for(state="visible", timeout=WAIT)
            names = sheet.locator("[data-phone-action]").evaluate_all("(els) => els.map((el) => el.dataset.phoneAction)")
            assert "info" in names and "stats" not in names, names
            phone.check("stats hidden, phone")
        finally:
            phone.close()
    finally:
        desk.set_stats(True)

    assert page.locator("#prefShowSpeakerStats").is_checked()
    desk.open()
    assert desk.state()["fold"] is True
    phone = Session(browser, PHONE)
    try:
        phone.open()
        phone.page.locator('[data-phone-open="stats"]').wait_for(state="visible", timeout=WAIT)
        phone.page.locator("[data-phone-more]").first.click()
        sheet = phone.page.locator('[data-phone-sheet="actions"] .ph-sheet')
        sheet.wait_for(state="visible", timeout=WAIT)
        assert sheet.locator('[data-phone-action="stats"]').count() == 1
    finally:
        phone.close()
