"""Browser test of the Notifications section of the user menu: it is shown
only while there are notices, lists them, and goes away with the last one.

The notices come from stubbed /api/notifications responses, so the test
covers the menu and not the producers (tests/test_notice_conditions.py).
"""
import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_keyboard_shortcuts_ui import App, playwright_api  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("SPEAKR_BROWSER_SMOKE"), reason="browser smoke tests are opt-in")

NOTICE = {"id": 9001, "kind": "recording.failed", "level": "error",
          "message_key": "notifications.transcriptionFailed", "params": {"title": "Board call"},
          "link": "/recordings/1", "created_at": "2026-12-02T10:00:00", "read": False, "resolved": False}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


class Notices:
    """The stubbed notification endpoints: `items` is what the server has."""

    def __init__(self, page, items):
        self.items = list(items)
        page.route(re.compile(r"/api/notifications(/count|/read|/\d+)?$"), self.handle)

    def counts(self):
        return {"unread_count": sum(1 for n in self.items if not n["read"]), "active_count": len(self.items)}

    def handle(self, route):
        request = route.request
        if request.method == "DELETE":
            nid = int(request.url.rsplit("/", 1)[1])
            self.items = [n for n in self.items if n["id"] != nid]
            body = {"dismissed": nid, **self.counts()}
        elif request.url.endswith("/read"):
            for n in self.items:
                n["read"] = True
            body = {"marked": len(self.items), **self.counts()}
        elif request.url.endswith("/count"):
            body = self.counts()
        else:
            body = {"notifications": self.items, **self.counts()}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _open_menu(page):
    page.locator("[data-user-menu-toggle]").first.click()
    page.locator("[data-user-menu-dropdown]").wait_for(state="visible", timeout=10000)


@pytest.mark.parametrize("has_notice", [False, True])
def test_the_section_is_shown_only_while_there_are_notices(browser, has_notice):
    App.signed_in = None
    app = App(browser)
    notices = Notices(app.page, [dict(NOTICE)] if has_notice else [])
    app.open()
    _open_menu(app.page)
    toggle = app.page.locator("[data-user-menu-dropdown] [data-notifications-toggle]")
    if not has_notice:
        assert toggle.count() == 0, "an empty Notifications section is shown"
        app.close()
        return

    assert toggle.is_visible()
    assert app.page.locator("[data-notification-badge]").inner_text().strip() == "1"
    toggle.click()
    panel = app.page.locator("[data-user-menu-dropdown] [data-notifications-panel]")
    panel.wait_for(state="visible", timeout=10000)
    assert 'The transcription of "Board call" failed.' in panel.inner_text()
    assert panel.locator("a[href='/recordings/1']").count() == 1
    assert panel.locator("i.fa-circle-exclamation").count() == 1

    # Dismissing the last notice closes the list and hides the section.
    panel.locator("button[title]").first.click()
    app.page.wait_for_function(
        "() => !document.querySelector('[data-user-menu-dropdown] [data-notifications-toggle]')", timeout=10000)
    assert notices.items == []
    assert app.page.locator("[data-user-menu-dropdown] [data-notifications-panel]").count() == 0
    app.close()
