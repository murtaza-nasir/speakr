"""Browser test of the master checkboxes of the sidebar list in selection mode.

Above the list, "Select all" has a checkbox in the column of the checkboxes
of the rows, and the header of each date group has one for its recordings.
A master checkbox is checked when all of its recordings are selected and
partly filled (indeterminate) when some are. The row above the list has the
inset of the list: its text was at the edge of the window before.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
import re
import sys
from datetime import datetime, timedelta

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, login, precondition_unmet  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
USER = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)

LISTING = re.compile(r"/api/recordings\?")
THEMES = ["default", "classic", "cards", "desk", "focus", "workspace"]

# Where the checkboxes are, and what is selected.
STATE = """() => {
    const box = (el) => { const r = el.getBoundingClientRect(); return {x: Math.round(r.left + r.width / 2), left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom)}; };
    const flag = (el) => el.indeterminate ? 'some' : (el.checked ? 'all' : 'none');
    const bar = document.querySelector('[data-select-master]');
    const all = document.querySelector('[data-select-all]');
    if (!bar || !all) return null;
    const side = bar.closest('aside') || document.body;
    const groups = [...document.querySelectorAll('.recording-group-header')].map((h) => {
        const input = h.querySelector('[data-group-select]');
        const rows = [...h.nextElementSibling.querySelectorAll('[data-recording-id]')];
        return {input: input ? box(input) : null, state: input ? flag(input) : null, header: box(h),
                label: input ? input.getAttribute('aria-label') : null,
                rows: rows.map((r) => { const c = r.querySelector('.selection-checkbox'); return {box: c ? box(c) : null, on: !!(c && c.checked)}; })};
    });
    return {side: box(side), bar: box(bar), count: box(bar.querySelector('.select-master__count')),
            countText: bar.querySelector('.select-master__count').innerText.trim(),
            all: box(all), allState: flag(all), groups};
}"""


@pytest.fixture(scope="module")
def session():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US",
                                      service_workers="block")
        page = context.new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, USER, PASSWORD)
        saved = page.evaluate(
            "() => [document.documentElement.dataset.uiTheme || 'default', document.documentElement.classList.contains('dark')]")
        yield page, problems
        page.unroute(LISTING)
        page.request.post(f"{BASE}/api/user/preferences", data={"ui_theme": saved[0], "dark_mode": saved[1]},
                          headers={"X-CSRFToken": page.evaluate(
                              "() => document.querySelector('meta[name=csrf-token]')?.content || ''")})
        browser.close()


def _set_theme(page, theme):
    token = page.evaluate("() => document.querySelector('meta[name=csrf-token]')?.content || ''")
    response = page.request.post(f"{BASE}/api/user/preferences", data={"ui_theme": theme},
                                 headers={"X-CSRFToken": token})
    assert response.ok, f"{theme}: the theme was not saved ({response.status})"
    page.evaluate("(theme) => localStorage.setItem('uiTheme', theme)", theme)


def _two_groups(route):
    """Give the list two date groups: the last recording of the answer is
    dated 40 days back (the seeded recordings are all of one day)."""
    response = route.fetch()
    body = response.json()
    items = body.get("recordings") or []
    if len(items) >= 3:
        for key in ("meeting_date", "created_at", "completed_at"):
            value = items[-1].get(key)
            if isinstance(value, str) and "T" in value:
                moved = datetime.fromisoformat(value.replace("Z", "+00:00")) - timedelta(days=40)
                items[-1][key] = moved.isoformat().replace("+00:00", "Z" if value.endswith("Z") else "")
    route.fulfill(response=response, json=body)


def _selection_mode(page, theme):
    page.route(LISTING, _two_groups)
    page.goto(f"{BASE}/")
    page.wait_for_load_state("load")
    assert (page.locator("html").get_attribute("data-ui-theme") or "default") == theme
    rows = page.locator("aside [data-recording-id]")
    try:
        rows.first.wait_for(state="visible", timeout=15000)
    except Exception:
        precondition_unmet("no recordings on this instance")
    if rows.count() < 2:
        precondition_unmet("fewer than two recordings on this instance")
    rows.first.click(modifiers=["Control"])
    page.locator("[data-select-all]").wait_for(state="visible", timeout=5000)
    # Start from an empty selection.
    if page.evaluate(f"({STATE})().allState") != "none":
        page.locator("[data-select-all]").click()
        if page.evaluate(f"({STATE})().allState") != "none":
            page.locator("[data-select-all]").click()
    page.wait_for_function(f"() => ({STATE})().allState === 'none'", timeout=5000)


@pytest.mark.parametrize("theme", THEMES)
def test_the_master_checkboxes_are_in_the_column_of_the_row_checkboxes(session, theme):
    page, problems = session
    _set_theme(page, theme)
    problems.reset()
    _selection_mode(page, theme)
    state = page.evaluate(STATE)
    shots = os.environ.get("SPEAKR_SHOTS")
    if shots:
        page.locator("[data-select-all]").click()
        page.locator("aside [data-recording-id] .selection-checkbox").first.click()
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(shots, f"select-master-{theme}.png"),
                        clip={"x": 0, "y": 0, "width": 520, "height": 700})
        page.locator("[data-select-all]").click()
        page.locator("[data-select-all]").click()

    row_boxes = [row["box"] for group in state["groups"] for row in group["rows"]]
    assert row_boxes and all(row_boxes), f"{theme}: a row has no checkbox: {state['groups']}"
    column = row_boxes[0]["x"]
    assert all(abs(box["x"] - column) <= 1 for box in row_boxes), f"{theme}: {row_boxes}"

    assert abs(state["all"]["x"] - column) <= 2, (
        f"{theme}: the Select all checkbox is at x={state['all']['x']}, the row checkboxes at x={column}")
    for group in state["groups"]:
        assert group["input"], f"{theme}: a group header has no checkbox"
        assert abs(group["input"]["x"] - column) <= 2, (
            f"{theme}: a group checkbox is at x={group['input']['x']}, the row checkboxes at x={column}")
        inside = group["header"]["top"] <= group["input"]["top"] and group["input"]["bottom"] <= group["header"]["bottom"]
        assert inside, f"{theme}: a group checkbox is outside its header: {group}"
        assert group["label"] and "{{" not in group["label"] and "." not in group["label"].split()[0], group["label"]

    # The text of the row above the list is not at the edge of the sidebar.
    inset = state["count"]["left"] - state["side"]["left"]
    assert inset >= 10, f"{theme}: the count is {inset}px from the edge of the sidebar"
    assert not problems.errors, problems.errors


def test_a_master_checkbox_selects_its_recordings_and_shows_a_partial_state(session):
    page, problems = session
    _set_theme(page, "default")
    problems.reset()
    _selection_mode(page, "default")
    read = lambda: page.evaluate(STATE)  # noqa: E731
    state = read()
    total = sum(len(group["rows"]) for group in state["groups"])
    index = next((i for i, group in enumerate(state["groups"]) if len(group["rows"]) >= 2), None)
    if index is None or len(state["groups"]) < 2:
        precondition_unmet("no date group with two recordings next to another group")
    size = len(state["groups"][index]["rows"])
    boxes = page.locator("[data-group-select]")

    # The checkbox of a group selects the recordings of that group only.
    boxes.nth(index).click()
    state = read()
    assert state["groups"][index]["state"] == "all" and all(row["on"] for row in state["groups"][index]["rows"]), state
    others = [row["on"] for i, group in enumerate(state["groups"]) if i != index for row in group["rows"]]
    assert not any(others), f"recordings of another group were selected: {state['groups']}"
    assert state["allState"] == "some" and state["countText"].startswith(str(size)), state

    # One recording of the group cleared: the group is partly selected.
    header = page.locator(".recording-group-header").nth(index)
    header.locator("xpath=following-sibling::*[1]").locator(".selection-checkbox").first.click()
    state = read()
    assert state["groups"][index]["state"] == "some" and state["countText"].startswith(str(size - 1)), state

    # A partly selected group is selected in full by its checkbox, then cleared.
    boxes.nth(index).click()
    assert read()["groups"][index]["state"] == "all"
    boxes.nth(index).click()
    state = read()
    assert state["groups"][index]["state"] == "none" and state["allState"] == "none", state

    # "Select all" selects every recording of the list, then none.
    page.locator("[data-select-all]").click()
    state = read()
    assert state["allState"] == "all" and all(group["state"] == "all" for group in state["groups"]), state
    assert state["countText"].startswith(str(total)), state
    page.locator(".select-master__all span").click()
    state = read()
    assert state["allState"] == "none" and state["countText"].startswith("0"), state
    assert not problems.errors, problems.errors


# One scroll position of the list: where the sticky parts are, and every row
# checkbox whose middle is under a sticky part but is drawn over that part.
SCROLLED = """(top) => {
    const list = document.querySelector('.sidebar-list');
    list.scrollTop = top;
    const rect = (el) => el.getBoundingClientRect();
    const bar = rect(document.querySelector('[data-select-master]'));
    const headers = [...document.querySelectorAll('.recording-group-header')].map(rect);
    const covers = [bar, ...headers];
    let under = 0; const over = [];
    for (const box of document.querySelectorAll('[data-recording-id] .selection-checkbox')) {
        const r = rect(box); const x = r.left + r.width / 2, y = r.top + r.height / 2;
        if (!covers.some((c) => y > c.top + 1 && y < c.bottom - 1 && x > c.left && x < c.right)) continue;
        under += 1;
        if (document.elementFromPoint(x, y) === box) over.push({x: Math.round(x), y: Math.round(y)});
    }
    return {scrollTop: list.scrollTop, max: list.scrollHeight - list.clientHeight, listTop: Math.round(rect(list).top),
            barTop: Math.round(bar.top), barBottom: Math.round(bar.bottom),
            headerTops: headers.map((h) => Math.round(h.top)), under, over};
}"""


@pytest.mark.parametrize("theme", THEMES)
def test_the_select_all_row_stays_at_the_top_and_no_row_checkbox_is_drawn_over_it(session, theme):
    """While the list scrolls in selection mode, the row with the count and
    "Select all" stays at the top, a sticky group header stays below that
    row, and the checkbox of a row that passes under either is hidden like
    the rest of the row (two checkboxes were visible side by side before)."""
    page, problems = session
    _set_theme(page, theme)
    problems.reset()
    try:
        # A window low enough for the three seeded recordings to scroll; the
        # rows of the compact themes need a lower one.
        for height in (420, 320, 260):
            page.set_viewport_size({"width": 1400, "height": height})
            _selection_mode(page, theme)
            page.locator("[data-select-all]").click()
            first = page.evaluate(SCROLLED, 0)
            if first["max"] >= 40:
                break
        if first["max"] < 40:
            precondition_unmet(f"{theme}: the list does not scroll at this height ({first})")
        under = stuck = 0
        for top in range(0, first["max"] + 4, 4):
            at = page.evaluate(SCROLLED, top)
            assert at["barTop"] == first["listTop"], f"{theme}: the Select all row moved with the list: {at}"
            assert not at["over"], f"{theme}: a row checkbox is drawn over a sticky part at scroll {top}: {at}"
            under += at["under"]
            # A sticky header rests directly below the row (a header at the
            # end of its group then leaves upward, under the row).
            stuck += sum(1 for h in at["headerTops"] if abs(h - at["barBottom"]) <= 1) if top >= 8 else 0
        assert under, f"{theme}: no row checkbox passed under a sticky part, so nothing was checked"
        if theme != "default":  # the group headers of the default theme are not sticky
            assert stuck, f"{theme}: no group header stayed below the Select all row"
        # The master checkbox is in reach at the end of the list.
        page.locator("[data-select-all]").click()
        assert page.evaluate(f"({STATE})().allState") == "none"
    finally:
        page.set_viewport_size({"width": 1400, "height": 900})
    assert not problems.errors, problems.errors
