"""Browser test of the header at the widths where it changes (#418 follow-ups).

- From 768 to 1023px the row of the recording header leaves out inbox,
  highlight, archive and tags; the More menu offers them there. From
  1024px they are back in the row and gone from the menu.
- Without delete rights the More menu holds no deletes, so it is shown
  below 1024px only, with the folder and Identify speakers items.
- Below 1280px the recording header's buttons drop their labels.
- The page label beside the logo (Ask page, account page) shows from 768px.

It uses the seeded recordings of seed_recordings.py. The account's UI theme
is set to the default theme, whose header this is, and put back at the end.
It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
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

from browser_checks import PageProblems, check_common, en, login, open_page, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
# The actions the row leaves out below 1024px, by their icons.
LESSER = ("fa-inbox", "fa-star", "fa-box-archive", "fa-tags")
PAGE_LABEL = "header span.t-meta[class*='md:inline']"


class Session:
    def __init__(self, browser):
        self.context = browser.new_context(service_workers="block", viewport={"width": 1300, "height": 900}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50")
        items = listing.json().get("recordings", []) if listing.ok else []
        self.ids = {r["title"]: r["id"] for r in items}
        self.page.goto(f"{BASE}/")
        self.saved_theme = self.page.evaluate("() => document.documentElement.dataset.uiTheme || 'default'")
        self.ui_theme("default")

    def ui_theme(self, theme):
        token = self.page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
        response = self.page.request.post(f"{BASE}/api/user/preferences", data=json.dumps({"ui_theme": theme}),
                                          headers={"X-CSRFToken": token, "Content-Type": "application/json"})
        assert response.ok, f"could not save the UI theme: HTTP {response.status}"

    def width(self, px):
        self.page.set_viewport_size({"width": px, "height": 900})
        self.page.wait_for_timeout(300)


@pytest.fixture(scope="module")
def session():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        s = Session(browser)
        if TITLES[1] not in s.ids:
            s.ui_theme(s.saved_theme)
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        try:
            yield s
        finally:
            s.ui_theme(s.saved_theme)
            s.context.close()
            browser.close()


def _row_buttons(page, icon):
    """Visible buttons of the header row (not menu items) with this icon."""
    return page.locator(f"header button:not([role=menuitem]):visible:has(i.{icon})").count()


def _menu_items(page, icon):
    return page.locator(f"[data-header-more-menu] [role=menu] [role=menuitem]:visible:has(i.{icon})").count()


def test_between_768_and_1023px_the_lesser_actions_are_in_the_more_menu(session):
    page = session.page
    open_page(page, session.problems, BASE, f"/recordings/{session.ids[TITLES[1]]}")
    more = page.locator(f"[data-header-more-menu] button[aria-label='{en('headerActions.more')}']")
    session.width(900)
    for icon in LESSER:
        assert _row_buttons(page, icon) == 0, f"900px: {icon} is in the row"
    more.click()
    for icon in LESSER:
        assert _menu_items(page, icon) == 1, f"900px: {icon} is not in the More menu"
    page.keyboard.press("Escape")
    page.mouse.click(5, 450)
    session.width(1300)
    for icon in LESSER:
        assert _row_buttons(page, icon) == 1, f"1300px: {icon} is not in the row"
    more.click()
    for icon in LESSER:
        assert _menu_items(page, icon) == 0, f"1300px: {icon} is still in the More menu"
    page.mouse.click(5, 450)
    check_common(page, session.problems, "recording header")


def test_the_recording_header_drops_its_button_labels_below_1280px(session):
    page = session.page
    open_page(page, session.problems, BASE, f"/recordings/{session.ids[TITLES[1]]}")
    labels = page.locator(".app-header--detail .header-action__label:visible")
    session.width(1300)
    assert labels.count() >= 1
    session.width(1200)
    assert labels.count() == 0


def test_without_delete_rights_the_more_menu_is_shown_below_1024px_only(session):
    page = session.page
    config_url = re.compile(r"/api/config$")

    def config(route):
        # Deletion turned off by the admin
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "can_delete_recordings": False})

    def folders_on(route):
        response = route.fetch()
        route.fulfill(response=response,
                      body=response.text().replace('data-enable-folders="False"', 'data-enable-folders="True"'))

    page_url = re.compile(r"/recordings/\d+$")
    page.route(config_url, config)
    page.route(page_url, folders_on)
    try:
        open_page(page, session.problems, BASE, f"/recordings/{session.ids[TITLES[1]]}")
        more = page.locator(f"[data-header-more-menu] button[aria-label='{en('headerActions.more')}']")
        session.width(900)
        assert more.is_visible(), "900px: no More menu"
        assert _row_buttons(page, "fa-user-tag") == 0, "900px: Identify speakers is in the row"
        more.click()
        for icon in LESSER + ("fa-user-tag",):
            assert _menu_items(page, icon) == 1, f"900px: {icon} is not in the More menu"
        assert page.locator("[data-header-more-folders]:visible").count() == 1, "900px: no folder item"
        assert _menu_items(page, "fa-trash") == 0, "900px: a delete without delete rights"
        page.mouse.click(5, 450)
        session.width(1300)
        assert not more.is_visible(), "1300px: the More menu is shown without delete rights"
        assert _row_buttons(page, "fa-user-tag") == 1, "1300px: Identify speakers is not in the row"
    finally:
        page.unroute(config_url)
        page.unroute(page_url)
        session.width(1300)


@pytest.mark.parametrize("path", ["/inquire", "/account"])
def test_the_page_label_shows_from_768px(session, path):
    page = session.page
    open_page(page, session.problems, BASE, path)
    label = page.locator(PAGE_LABEL).first
    session.width(800)
    assert label.is_visible(), f"{path}: no page label at 800px"
    session.width(700)
    assert not label.is_visible(), f"{path}: page label at 700px"
    session.width(1300)
