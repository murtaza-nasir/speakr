"""Browser test of the safe areas of the app installed on a phone.

Chromium reports the status bar and the home indicator of an iPhone
(Emulation.setSafeAreaInsetsOverride). The top bar has to be sticky, reach
the top edge and span the width: iOS takes the color of the status bar from
such a bar and blurs the page there without one. The tabs, the dialogs and
the notifications have to end above the home indicator, and a phone held
sideways has to keep clear of the camera.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

from browser_app_support import App, playwright_api  # noqa: E402
from browser_checks import en  # noqa: E402

PHONE = {"width": 390, "height": 844}
SIDEWAYS = {"width": 844, "height": 390}
TOP, BOTTOM, SIDE = 62, 34, 62
# The home indicator itself, at the bottom of its safe area
INDICATOR = 13
BAR = '[data-phone-bar="recording"]'


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        # A sign-in kept from an earlier file may have ended
        App.signed_in = None
        instance = p.chromium.launch()
        yield instance
        instance.close()


def _open(browser, viewport, **insets):
    app = App(browser, viewport=viewport)
    devtools = app.context.new_cdp_session(app.page)
    devtools.send("Emulation.setSafeAreaInsetsOverride", {"insets": insets})
    app.open()
    return app


@pytest.fixture()
def phone(browser):
    app = _open(browser, PHONE, top=TOP, bottom=BOTTOM)
    yield app
    app.close()


def _style(locator, name):
    return locator.evaluate("(el, name) => getComputedStyle(el)[name]", name)


def test_the_top_bar_colors_the_status_bar(phone):
    bar = phone.page.locator(BAR)
    box = bar.bounding_box()
    assert (box["x"], box["y"], box["width"]) == (0, 0, PHONE["width"])
    assert _style(bar, "position") == "sticky"
    color = _style(bar, "backgroundColor")
    assert "/" not in color and "rgba" not in color, color
    # Its controls are below the status bar
    assert bar.locator("[data-phone-back]").bounding_box()["y"] >= TOP


def test_the_tabs_end_above_the_home_indicator(phone):
    tabs = phone.page.locator(".ph-tabs")
    box = tabs.bounding_box()
    assert box["y"] + box["height"] == PHONE["height"]
    button = tabs.locator("button").first.bounding_box()
    space = PHONE["height"] - (button["y"] + button["height"])
    assert INDICATOR < space < BOTTOM, space


def test_a_notification_is_right_above_the_player(phone):
    page = phone.page
    page.locator(f'[title="{en("buttons.copySummary")}"]:visible').click()
    toast = page.locator("#toastContainer .toast-message").first
    toast.wait_for()
    page.wait_for_timeout(400)
    strip = page.locator(".ph-mp").bounding_box()
    box = toast.bounding_box()
    gap = strip["y"] - (box["y"] + box["height"])
    assert 0 <= gap <= 24, gap


def test_sideways_the_page_keeps_clear_of_the_camera(browser):
    app = _open(browser, SIDEWAYS, left=SIDE, right=SIDE, bottom=20)
    try:
        box = app.page.locator("#app > header").bounding_box()
        assert box["x"] == SIDE and box["x"] + box["width"] == SIDEWAYS["width"] - SIDE
        assert app.page.evaluate("() => document.documentElement.scrollWidth") <= SIDEWAYS["width"]
    finally:
        app.close()
