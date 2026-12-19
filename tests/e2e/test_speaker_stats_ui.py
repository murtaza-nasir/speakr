"""Browser test of the speaker stats of a recording.

On a desktop screen the stats are a fold of the Summary tab, headed "Stats"
and docked at the bottom edge of the pane (or at the top edge); the right pane
has no Stats tab. What is checked, on the seeded meeting (two speakers):

- closed, the title row has the key figures in one line ("· 1:12 · 2 speakers
  · 98 words"); open, the row has the title alone and the fold has the four
  figures in one row, their labels on one line and their numbers on one line,
  also in a narrow pane, then the speakers in a table without a card, with
  every number in the font of the page;

- the fold is closed in a browser that has not opened it, and the browser
  keeps whether it is open: after a reload, and for the next recording;
- the fold is at the same place of the pane whatever the summary is: none, one
  being written, a short one, a long one, one being edited; opened, it takes
  its height from the summary, which scrolls on its own, and it takes no more
  than about half of the pane;
- with the stats at the top under Account, Preferences the fold is docked at
  the top edge in the same way;
- with "Show speaker stats" turned off under Account, Preferences the fold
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
    const body = fold.querySelector('.pane-dock__body');
    const pane = document.querySelector('#rightMainColumn').getBoundingClientRect();
    const box = fold.getBoundingClientRect();
    const split = fold.parentElement.getBoundingClientRect();
    const main = [...fold.parentElement.children].find((el) => el.matches('.pane-split__main'));
    // The box of an element with its margins: a theme may draw the summary and the fold as cards with a gap around them
    const outer = (el) => {
        const r = el.getBoundingClientRect(), c = getComputedStyle(el);
        const top = r.top - parseFloat(c.marginTop), bottom = r.bottom + parseFloat(c.marginBottom);
        return { top, bottom, height: bottom - top };
    };
    const d = outer(fold), m = outer(main);
    const px = (n) => Math.round(n * 10) / 10;
    return {
        fold: true, tabs, open: fold.open, place: fold.dataset.statsPlace,
        top: px(d.top), bottom: px(d.bottom), height: px(d.height),
        paneTop: px(split.top), paneBottom: px(split.bottom),
        mainTop: px(m.top), mainBottom: px(m.bottom), mainHeight: px(m.height),
        mainScrolls: main.scrollHeight > main.clientHeight + 1, mainScrollTop: Math.round(main.scrollTop),
        bodyScrolls: body.scrollHeight > body.clientHeight + 1,
        pageScroll: Math.round(document.scrollingElement.scrollHeight - innerHeight),
        heading: [...fold.querySelectorAll('summary > span')].filter((el) => el.checkVisibility()).map((el) => el.textContent.trim()),
        brief: fold.querySelector('[data-stats-brief]').textContent.trim(),
        badge: fold.querySelectorAll('summary .tab__count').length,
        headHeight: px(fold.querySelector('summary').getBoundingClientRect().height),
        headLines: (() => {
            const note = fold.querySelector('[data-stats-brief]');
            return note.checkVisibility() ? Math.round(note.getBoundingClientRect().height / parseFloat(getComputedStyle(note).lineHeight)) : 0;
        })(),
        body: body.checkVisibility(),
        speakers: [...fold.querySelectorAll('tbody .speaker-tablet')].map((el) => el.textContent.trim()),
        inPane: box.left >= pane.left - 1 && box.right <= pane.right + 1,
        stored: localStorage.getItem('statsExpanded'),
    };
}"""


# The four figures of the open fold: where the label and the number of each are, and the fonts of the table
FIGURES = """() => {
    const fold = document.querySelector('#rightMainColumn [data-stats-fold]');
    const px = (n) => Math.round(n * 10) / 10;
    const figures = [...fold.querySelectorAll('.stats-figs > .stats-fig')].map((el) => {
        const label = el.querySelector('.stats-fig__label'), value = el.querySelector('.stats-fig__value');
        const l = label.getBoundingClientRect(), v = value.getBoundingClientRect(), box = getComputedStyle(el);
        return {
            label: label.textContent.trim(), value: value.textContent.trim(),
            labelTop: px(l.top), valueTop: px(v.top), valueBottom: px(v.bottom),
            lines: Math.round(l.height / parseFloat(getComputedStyle(label).lineHeight)),
            cut: label.scrollWidth > label.clientWidth,
            boxed: parseFloat(box.borderTopWidth) > 0 || parseFloat(box.borderLeftWidth) > 0,
        };
    });
    const cells = [...fold.querySelectorAll('table.stats-table tbody td')].filter((td) => td.checkVisibility());
    const speakers = fold.querySelector('.stats-speakers'), frame = getComputedStyle(speakers);
    return {
        figures, pane: px(fold.getBoundingClientRect().width),
        page: getComputedStyle(document.body).fontFamily,
        fonts: [...new Set(cells.map((td) => getComputedStyle(td).fontFamily))],
        tabular: cells.every((td) => getComputedStyle(td).fontVariantNumeric.includes('tabular-nums')),
        right: cells.filter((td) => !td.classList.contains('stats-table__who')).every((td) => getComputedStyle(td).textAlign === 'right'),
        headings: [...fold.querySelectorAll('table.stats-table thead th')].filter((th) => th.checkVisibility()).map((th) => th.textContent.trim()),
        headingsRight: [...fold.querySelectorAll('table.stats-table thead th')].slice(1).every((th) => getComputedStyle(th).textAlign === 'right'),
        sortNote: fold.querySelector('table.stats-table thead th:nth-child(2)').title,
        card: parseFloat(frame.borderTopWidth) > 0 || frame.backgroundColor !== 'rgba(0, 0, 0, 0)',
        sideways: speakers.scrollWidth > speakers.clientWidth + 1,
    };
}"""


# The key figures in the title row of the closed fold: whether they are cut, and whether they are inside the row
BRIEF = """() => {
    const fold = document.querySelector('#rightMainColumn [data-stats-fold]');
    const head = fold.querySelector('summary'), note = head.querySelector('[data-stats-brief]');
    const h = head.getBoundingClientRect(), n = note.getBoundingClientRect(), style = getComputedStyle(note);
    return { cut: note.scrollWidth > note.clientWidth, shown: n.width > 0,
             inside: n.right <= h.right + 0.5 && n.top >= h.top && n.bottom <= h.bottom,
             ellipsis: style.textOverflow === 'ellipsis' && style.whiteSpace === 'nowrap' && style.overflow === 'hidden' };
}"""


def in_a_line(look, rows):
    """The labels are whole and on one line, and the numbers of a row of figures stand on one line."""
    figures = look["figures"]
    assert len(figures) == 4, look
    assert all(f["lines"] == 1 and not f["cut"] and not f["boxed"] for f in figures), f"a label is broken or cut, or a figure is boxed: {look}"
    tops = sorted({f["labelTop"] for f in figures})
    assert len(tops) == rows, f"the figures are in {len(tops)} rows, not {rows}: {look}"
    for top in tops:
        row = [f for f in figures if f["labelTop"] == top]
        assert max(f["valueBottom"] for f in row) - min(f["valueBottom"] for f in row) <= 1, f"the numbers are not on one line: {look}"
        assert max(f["valueTop"] for f in row) - min(f["valueTop"] for f in row) <= 1, f"the numbers are not on one line: {look}"


SHORT = "### Follow-up\n\n- Review the budget slides"
LONG = SHORT + "\n\n" + "\n\n".join(f"Paragraph {n}: the figures are reviewed again after the fees are confirmed." for n in range(1, 61))
# What the summary of the meeting is made to be on its way to the page
SUMMARIES = {
    "none": {"summary": "", "summary_html": ""},
    "writing": {"summary": "", "summary_html": "", "status": "SUMMARIZING"},
    "short": {"summary": SHORT, "summary_html": "<h3>Follow-up</h3><ul><li>Review the budget slides</li></ul>"},
    "long": {"summary": LONG, "summary_html": "<h3>Follow-up</h3>" + "".join(f"<p>Paragraph {n}: the figures are reviewed again.</p>" for n in range(1, 61))},
}


def near(a, b, slack=1.0):
    return abs(a - b) <= slack


def docked(state, place="below"):
    """The fold is at its edge of the pane, the summary fills the rest, and the page does not scroll."""
    assert state["fold"] and state["place"] == place, state
    if place == "below":
        assert near(state["bottom"], state["paneBottom"]) and near(state["mainBottom"], state["top"]), f"the fold is not at the bottom edge: {state}"
        assert near(state["mainTop"], state["paneTop"]), state
    else:
        assert near(state["top"], state["paneTop"]) and near(state["mainTop"], state["bottom"]), f"the fold is not at the top edge: {state}"
        assert near(state["mainBottom"], state["paneBottom"]), state
    assert state["pageScroll"] <= 0, f"the page scrolls: {state}"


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
        self.page.route(re.compile(r"/api/recordings/\d+(?:\?.*)?$"), self._recording)
        self.problems.reset()

    def _recording(self, route):
        path = route.request.url.split("?")[0]
        patch = self.patches.get(int(path.rsplit("/", 1)[1]))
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

    def same_place(self, place):
        """The fold is at the same edge of the pane in every state of the summary; returns the states."""
        states = {}
        for name, patch in SUMMARIES.items():
            self.patches[self.ids[MEETING_TITLE]] = patch
            self.open()
            states[name] = self.state()
            docked(states[name], place)
        # While the summary is edited
        self.page.locator(f'#rightMainColumn .tabs-bar .tabs-bar__inline button[title="{en("buttons.editSummary")}"]:visible').click()
        self.page.locator("#rightMainColumn .CodeMirror").wait_for(state="visible", timeout=WAIT)
        self.rendered()
        states["editing"] = self.state()
        docked(states["editing"], place)
        self.page.locator("#rightMainColumn .tabs-bar__actions button", has_text=en("buttons.cancel")).click()
        self.rendered()
        edges = {(s["top"], s["bottom"], s["paneTop"], s["paneBottom"]) for s in states.values()}
        assert len(edges) == 1, f"the fold moves with the summary: {states}"
        assert states["long"]["mainScrolls"] and not states["short"]["mainScrolls"] and not states["none"]["mainScrolls"], states
        return states

    def fold(self, open_):
        """Open or close the fold with its title row."""
        if self.page.locator(FOLD).evaluate("(el) => el.open") != open_:
            self.page.locator(f"{FOLD} > summary").click()
            self.page.wait_for_function("(want) => localStorage.getItem('statsExpanded') === want", arg="true" if open_ else "false")
        self.rendered()

    def set_stats(self, on, position=None):
        """Turn "Show speaker stats" on or off with the checkbox under Account, Preferences, and choose the edge of the fold."""
        page = self.page
        page.goto(f"{BASE}/account")
        page.locator('button:has([data-i18n="accountTabs.preferences"]), a:has([data-i18n="accountTabs.preferences"])').first.click()
        box = page.locator("#prefShowSpeakerStats")
        box.wait_for(state="visible", timeout=WAIT)
        box.scroll_into_view_if_needed()
        if box.is_checked() != on:
            box.click()
        assert box.is_checked() == on
        if position:
            page.locator(f'input[name="stats_position"][value="{position}"]').check()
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


def test_the_stats_are_a_closed_fold_of_the_summary_tab(desk):
    page = desk.page
    desk.open()
    state = desk.state()
    # No Stats tab: the recording has no events, so two tabs
    assert state["tabs"] == [en("summary.title"), en("notes.title")], state
    assert state["fold"] and state["open"] is False and state["body"] is False, state
    # Closed: the title and, muted, the key figures, in one line; no count beside the title
    brief = "· 1:12 · 2 speakers · 98 words"
    assert state["heading"] == [en("stats.title"), brief] and state["brief"] == brief, state
    assert state["badge"] == 0 and state["headLines"] == 1 and state["headHeight"] <= 40, state
    # In a pane too narrow for the figures the text is cut with an ellipsis: one line still, inside the title row,
    # which ends before the room kept for the assistant button
    whole = page.evaluate(BRIEF)
    assert not whole["cut"] and whole["inside"] and whole["ellipsis"], whole
    page.evaluate("() => { document.querySelector('#rightMainColumn [data-stats-fold]').style.width = '190px'; }")
    desk.rendered()
    cut, narrow = page.evaluate(BRIEF), desk.state()
    assert cut["cut"] and cut["inside"] and cut["shown"], cut
    assert narrow["headLines"] == 1 and narrow["headHeight"] == state["headHeight"], (narrow, state)
    page.evaluate("() => document.querySelector('#rightMainColumn [data-stats-fold]').removeAttribute('style')")
    desk.rendered()
    assert state["inPane"] and state["stored"] is None, state
    docked(state)
    desk.shot("closed")
    desk.check("stats closed")

    # Only the Summary tab has the fold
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
    # Open: the title alone, the figures are in the fold
    assert state["heading"] == [en("stats.title")] and state["headLines"] == 0 and state["headHeight"] <= 40, state
    look = page.evaluate(FIGURES)
    assert [(f["label"], f["value"]) for f in look["figures"]] == [
        (en("stats.length"), "1:12"), (en("stats.speakers"), "2"), (en("stats.turns"), "12"), (en("stats.words"), "98")], look
    # One row of four: no label is broken, and the four numbers stand on one line
    in_a_line(look, rows=1)
    # The table: column headings, no card and no heading row above them, every number in the font of the page
    assert look["headings"][:2] == [en("stats.speaker"), en("stats.time")], look
    assert look["sortNote"] == en("stats.sortedBySpeakingTime"), look
    assert en("stats.perSpeaker") not in page.locator(FOLD).inner_text()
    assert look["fonts"] == [look["page"]] and look["tabular"] and look["right"] and look["headingsRight"], look
    assert not look["card"] and not look["sideways"], look
    # In a narrower window, and in the narrowest pane, the same holds; four figures stay in rows that line up
    for width in (1100, 1024):
        page.set_viewport_size({"width": width, "height": 900})
        desk.rendered()
        narrow = page.evaluate(FIGURES)
        assert narrow["pane"] < look["pane"], (narrow["pane"], look["pane"])
        in_a_line(narrow, rows=len({f["labelTop"] for f in narrow["figures"]}))
        assert len({f["labelTop"] for f in narrow["figures"]}) in (1, 2), narrow
        assert narrow["fonts"] == [narrow["page"]] and not narrow["sideways"], narrow
        assert desk.state()["headHeight"] <= 40
    page.set_viewport_size(DESKTOP)
    desk.rendered()
    # A pane too narrow for four in a row has them two by two, each row in a line; a wide one has one row
    for width, rows in ((300, 2), (620, 1), (900, 1)):
        page.evaluate("""(w) => { const fold = document.querySelector('#rightMainColumn [data-stats-fold]');
            fold.style.width = w + 'px'; fold.style.maxWidth = 'none'; fold.style.flex = 'none'; }""", width)
        desk.rendered()
        sized = page.evaluate(FIGURES)
        assert sized["pane"] == width, sized
        in_a_line(sized, rows=rows)
        assert not sized["sideways"], sized
    page.evaluate("() => document.querySelector('#rightMainColumn [data-stats-fold]').removeAttribute('style')")
    desk.rendered()
    desk.shot("open")
    desk.check("stats open")

    # The browser keeps it open: after a reload, and on another recording
    desk.open()
    state = desk.state()
    assert state["open"] and state["body"] and state["speakers"] == ["SPEAKER_00", "SPEAKER_01"], state
    desk.open(LONG_TITLE)
    assert desk.state()["open"], "the fold did not stay open for the next recording"

    # Closed again, it stays closed
    page.locator(f"{FOLD} > summary").click()
    page.wait_for_function("() => localStorage.getItem('statsExpanded') === 'false'")
    desk.open()
    state = desk.state()
    assert state["fold"] and state["open"] is False and state["body"] is False, state
    desk.check("stats closed again")


def test_the_fold_is_there_without_a_summary(desk):
    page = desk.page
    desk.patches[desk.ids[MEETING_TITLE]] = {"summary": "", "summary_html": ""}
    desk.open()
    state = desk.state()
    assert state["fold"] and state["open"] is False, state
    assert state["heading"][0] == en("stats.title") and state["headLines"] == 1, state
    # At the bottom edge of the pane, not under the "No summary yet" message
    docked(state)
    page.locator(f"{FOLD} > summary").click()
    desk.rendered()
    assert desk.state()["speakers"] == ["SPEAKER_00", "SPEAKER_01"]
    desk.shot("no-summary")
    desk.check("stats without a summary")


def test_the_fold_is_docked_whatever_the_summary_is(desk):
    page = desk.page
    states = desk.same_place("below")
    closed = states["long"]
    assert all(s["open"] is False and s["body"] is False for s in states.values()), states
    desk.shot("docked-long-closed")

    # The long summary scrolls on its own: the fold and the page stay where they are
    desk.patches[desk.ids[MEETING_TITLE]] = SUMMARIES["long"]
    desk.open()
    page.locator("#rightMainColumn .pane-split__main").evaluate("(el) => { el.scrollTop = 300; }")
    desk.rendered()
    scrolled = desk.state()
    assert scrolled["mainScrollTop"] == 300, scrolled
    assert (scrolled["top"], scrolled["bottom"]) == (closed["top"], closed["bottom"]), (closed, scrolled)

    # Opened, the fold grows up from the bottom edge and the summary gives the height
    desk.fold(True)
    opened = desk.state()
    docked(opened)
    grown = opened["height"] - closed["height"]
    pane = opened["paneBottom"] - opened["paneTop"]
    assert opened["body"] and grown > 100, opened
    assert near(opened["bottom"], closed["bottom"]), f"the bottom edge of the fold moved: {closed} {opened}"
    assert near(closed["mainHeight"] - opened["mainHeight"], grown), f"the summary did not give the height: {closed} {opened}"
    assert opened["mainScrolls"], opened
    assert opened["height"] <= pane * 0.55 and opened["mainHeight"] >= pane * 0.45, f"the fold takes the pane: {opened}"
    desk.shot("docked-long-open")

    # Open, the fold is at the same place in every state of the summary
    states = desk.same_place("below")
    assert all(s["open"] and s["body"] for s in states.values()), states
    assert (states["none"]["top"], states["none"]["bottom"]) == (opened["top"], opened["bottom"]), (opened, states["none"])
    # In a low window the stats scroll inside the fold
    page.set_viewport_size({"width": 1440, "height": 560})
    desk.rendered()
    low = desk.state()
    docked(low)
    assert low["bodyScrolls"] and low["mainHeight"] >= (low["paneBottom"] - low["paneTop"]) * 0.3, low
    page.set_viewport_size(DESKTOP)
    desk.fold(False)
    desk.check("docked stats")


def test_the_account_chooses_the_top_or_the_bottom_of_the_summary_tab(desk):
    page = desk.page
    try:
        desk.set_stats(True, "above")
        assert page.locator('input[name="stats_position"][value="above"]').is_checked()
        labels = page.locator("[data-stats-position] label .font-medium").all_inner_texts()
        assert labels == [en("display.statsPositionBelow"), en("display.statsPositionAbove")], labels
        closed = desk.same_place("above")["long"]
        desk.shot("top-closed")
        # Opened, the fold grows down from the top edge and the summary gives the height
        desk.patches[desk.ids[MEETING_TITLE]] = SUMMARIES["long"]
        desk.open()
        desk.fold(True)
        opened = desk.state()
        docked(opened, "above")
        grown = opened["height"] - closed["height"]
        assert grown > 100 and near(opened["top"], closed["top"]), (closed, opened)
        assert near(closed["mainHeight"] - opened["mainHeight"], grown), (closed, opened)
        assert opened["speakers"] == ["SPEAKER_00", "SPEAKER_01"], opened
        desk.shot("top-open")
        desk.fold(False)
        desk.check("stats at the top")
    finally:
        desk.set_stats(True, "below")
    assert page.locator('input[name="stats_position"][value="below"]').is_checked()
    desk.patches.clear()
    desk.open()
    docked(desk.state(), "below")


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
