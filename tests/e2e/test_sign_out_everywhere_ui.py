"""Browser test of "Sign out of all browsers when I sign out".

- The switch in Account, "Sign-in & security" is saved when it is changed and
  is shown as saved after a reload; a refused save puts it back.
- With the switch off, signing out leaves another browser signed in; with the
  switch on, it signs that browser out as well.
- The three choices of the system setting sign_out_everywhere are offered to
  the administrator, and with "always" the switch is on, disabled and
  explained.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test. With
SPEAKR_E2E_SHOTS set, screenshots are saved there.
"""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import en, login  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS", "")
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SETTING = "sign_out_everywhere"
MODES = {"default_off": "signOutEverywhereDefaultOff", "default_on": "signOutEverywhereDefaultOn",
         "always": "signOutEverywhereAlways"}
WAIT = 20000


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch()
        yield instance
        instance.close()


def signed_in(browser):
    page = browser.new_context(locale="en-US").new_page()
    login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    return page


def post(page, path, script_body):
    """A POST from the page itself, with its session and CSRF token."""
    status = page.evaluate("""async ([path, fields, json]) => {
        const headers = { 'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content };
        let body;
        if (json) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(json); }
        else { body = new FormData(); Object.entries(fields).forEach(([k, v]) => body.append(k, v)); }
        return (await fetch(path, { method: 'POST', headers, body })).status;
    }""", [path, script_body if path == "/account" else None, script_body if path != "/account" else None])
    assert status == 200, (path, script_body, status)


@pytest.fixture
def page(browser):
    page = signed_in(browser)
    yield page
    # The instance is shared with the other files: back to the defaults.
    page.context.close()
    page = signed_in(browser)
    page.goto(BASE + "/account")
    post(page, "/admin/settings", {"key": SETTING, "value": ""})
    post(page, "/account", {SETTING: "false"})
    page.context.close()


def open_account(page):
    page.goto(BASE + "/account")
    page.wait_for_function("() => window.i18n && document.getElementById('signOutEverywhereLabel').offsetParent", timeout=WAIT)
    return page.locator("#signOutEverywhereToggle")


def flip(page):
    # The checkbox is covered by the drawn switch, which is its label.
    with page.expect_response(lambda r: r.url == BASE + "/account" and r.request.method == "POST") as answer:
        page.locator("label:has(#signOutEverywhereToggle)").click()
    page.wait_for_function("() => !document.getElementById('signOutEverywhereToggle').disabled", timeout=WAIT)
    return answer.value


def sign_out(page):
    page.goto(BASE + "/")
    page.wait_for_function("() => !!document.querySelector('[data-v-app]')", timeout=WAIT)
    page.locator("[data-user-menu-toggle]:visible").first.click()
    with page.expect_navigation(url="**/login"):
        page.locator('form[action="/logout"] [type=submit]:visible').first.click()


def shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, f"sign-out-{name}.png"))


def test_the_switch_decides_whether_another_browser_stays_signed_in(browser, page):
    other = signed_in(browser)
    switch = open_account(page)
    assert not switch.is_checked()
    assert page.locator("#signOutEverywhereLabel").inner_text() == en("account.signOutEverywhere")
    sign_out(page)
    assert other.context.request.get(BASE + "/api/recordings").status == 200

    login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    open_account(page)
    assert flip(page).status == 200
    assert open_account(page).is_checked(), "not saved"
    shot(page, "on")
    sign_out(page)
    assert other.context.request.get(BASE + "/api/recordings").status == 401
    other.context.close()


def test_a_save_that_fails_puts_the_switch_back(page):
    switch = open_account(page)
    page.context.clear_cookies()
    flip(page)
    assert not switch.is_checked()


def test_the_administrator_has_three_choices_and_can_turn_it_on_for_everyone(page):
    for mode in ("default_on", "always"):
        page.goto(BASE + "/admin")
        page.locator("button", has_text=en("adminDashboard.systemSettings")).first.click()
        card = page.locator("div.shadow-sm", has=page.locator("h4", has_text=SETTING))
        card.get_by_role("button", name=en("buttons.editSetting")).click()
        dialog = page.locator(".modal-panel:visible")
        assert [t.strip() for t in dialog.locator("label:has(input[type=radio])").all_inner_texts()] == [
            en(f"adminDashboard.{key}") for key in MODES.values()]
        dialog.locator(f"input[value={mode}]").check()
        shot(page, f"admin-{mode}")
        dialog.locator(".modal-footer .btn--primary").click()
        card.get_by_text(en(f"adminDashboard.{MODES[mode]}"), exact=True).wait_for(timeout=WAIT)

        switch = open_account(page)
        managed = page.locator("#signOutEverywhereManaged")
        if mode == "always":
            assert switch.is_checked() and switch.is_disabled()
            assert managed.inner_text().strip() == en("account.signOutEverywhereManaged")
            shot(page, "forced")
        else:
            assert switch.is_enabled() and managed.count() == 0
