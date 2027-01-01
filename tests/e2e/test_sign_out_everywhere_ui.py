"""Browser test of "Sign out of all browsers when I sign out".

- The switch in Account, "Sign-in & security" is saved when it is changed and
  is shown as saved after a reload; a refused save puts it back.
- With the switch on (the default), signing out ends another browser's
  session; with it off, the other browser stays signed in.
- The three choices of the system setting sign_out_everywhere are offered to
  the administrator, and with "always" the switch is on, disabled and
  explained.
- A recording that is sent to the server in parts, while its session is ended
  from another browser: after a reload and a new sign-in, the parts that were
  not sent are sent, and the whole recording arrives once.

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

from browser_checks import clear_finished_jobs, en, login  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS", "")
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SETTING = "sign_out_everywhere"
MODES = {"default_off": "signOutEverywhereDefaultOff", "default_on": "signOutEverywhereDefaultOn",
         "always": "signOutEverywhereAlways"}
WAIT = 20000
FAKE_MEDIA = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch(args=FAKE_MEDIA)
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


def reset(page):
    """Back to a cleared setting (the default_on default) and the switch on."""
    page.goto(BASE + "/account")
    post(page, "/admin/settings", {"key": SETTING, "value": ""})
    post(page, "/account", {SETTING: "true"})


@pytest.fixture
def page(browser):
    page = signed_in(browser)
    reset(page)
    yield page
    # The instance is shared with the other files: back to the defaults.
    page.context.close()
    page = signed_in(browser)
    try:
        reset(page)
    finally:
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
    assert switch.is_checked()
    assert page.locator("#signOutEverywhereLabel").inner_text() == en("account.signOutEverywhere")
    assert flip(page).status == 200
    assert not open_account(page).is_checked(), "not saved"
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
    assert switch.is_checked()
    page.context.clear_cookies()
    flip(page)
    assert switch.is_checked()


def test_the_administrator_has_three_choices_and_can_turn_it_on_for_everyone(page):
    for mode in MODES:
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


def recording_ids(page):
    return {r["id"] for r in page.context.request.get(BASE + "/api/recordings?per_page=200").json()["recordings"]}


def open_app(page):
    page.goto(BASE + "/")
    page.wait_for_function("() => !!document.querySelector('[data-v-app]')", timeout=WAIT)


def test_a_recording_whose_session_ends_arrives_whole_after_a_reload(browser, page):
    assert open_account(page).is_checked()
    other = signed_in(browser)
    other.on("dialog", lambda dialog: dialog.accept())  # leave the page while it records
    before = recording_ids(other)
    parts = []
    other.on("response", lambda r: "/chunks/" in r.url and r.status == 204 and parts.append(r.url))
    open_app(other)
    # As with ENABLE_SERVER_RECORDING_CHUNKS=true and RECORDING_CHUNK_SECONDS=1
    other.evaluate("""() => { const el = document.getElementById('page-bootstrap');
        const cfg = JSON.parse(el.textContent);
        Object.assign(cfg, { serverRecordingChunks: true, recordingChunkSeconds: 1 });
        el.textContent = JSON.stringify(cfg); }""")
    other.locator(f'button.header-action[aria-label="{en("nav.newRecording")}"]:visible').first.click()
    other.locator("#upload-tab-record").click()
    other.locator(".modal-footer button", has_text=en("buttons.startRecording")).click()
    other.locator("button", has_text=en("recording.stopRecording")).first.wait_for(state="visible", timeout=WAIT)
    other.wait_for_timeout(2500)  # recording duration
    sign_out(page)
    on_server = len(parts)
    assert on_server >= 2
    other.wait_for_timeout(5500)  # recording duration, the session has ended
    assert len(parts) <= on_server + 1, "parts were accepted after the sign-out"

    login(other, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    open_app(other)
    other.locator("button", has_text=en("recording.recoveryFinishProcessing")).click(timeout=WAIT)
    other.wait_for_function("() => !localStorage.getItem('speakr.serverRecordingSession')", timeout=WAIT)
    assert len(parts) >= on_server + 4
    new = recording_ids(other) - before
    assert len(new) == 1, new
    [recording] = new
    seconds = other.evaluate("""async (id) => {
        for (let i = 0; i < 40; i++) {
            const answer = await fetch(`/audio/${id}`);
            if (answer.ok) {
                try { return (await new AudioContext().decodeAudioData(await answer.arrayBuffer())).duration; } catch (e) { /* not assembled yet */ }
            }
            await new Promise((done) => setTimeout(done, 500));
        }
        return 0;
    }""", recording)
    assert abs(seconds - len(parts)) < 1.5, (seconds, len(parts))

    open_app(other)
    other.wait_for_timeout(2500)  # negative absence: no second offer
    assert other.get_by_text(en("recording.recoveryTitle"), exact=True).count() == 0
    token = other.evaluate("() => document.querySelector('meta[name=\"csrf-token\"]').content")
    other.context.request.delete(f"{BASE}/recording/{recording}", headers={"X-CSRFToken": token})
    clear_finished_jobs(other.context.request, BASE)
    other.context.close()
