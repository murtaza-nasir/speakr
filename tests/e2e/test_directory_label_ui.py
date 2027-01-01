"""Browser test of the label "Off (directory)" in Admin > Users.

The LDAP directory check turns accounts off (src/auth/ldap_sync.py). The test
instance has no directory, so the answer of the user list is changed on its
way to the browser: one account is marked as turned off. The server side is
in tests/test_ldap_directory_sync.py.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, en, login, open_page  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_turned_off_account_is_labeled(scheme):
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US", color_scheme=scheme)
        page = context.new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        problems.reset()

        def turned_off(route):
            response = route.fetch()
            data = response.json()
            other = {**data["users"][0], "id": 99999, "username": "jdoe", "email": "jdoe@example.com",
                     "is_admin": False, "directory_disabled": True}
            data["users"] = data["users"] + [other]
            route.fulfill(response=response, json=data)

        page.route(re.compile(r"/admin/users(\?|$)"), turned_off)
        open_page(page, problems, BASE, "/admin")
        labels = page.get_by_text(en("adminDashboard.directoryDisabled"), exact=True)
        labels.first.wait_for(state="visible", timeout=30000)
        assert labels.count() == 1
        assert "jdoe" in page.locator("tr.user-row").filter(has=labels).inner_text()
        assert labels.first.get_attribute("title") == en("adminDashboard.directoryDisabledHint")
        check_common(page, problems, "/admin")
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.screenshot(path=os.path.join(SHOTS, f"directory-label-{scheme}.png"))
        browser.close()
