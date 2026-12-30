"""Browser test of the version history: the menu entry in every theme, the
list, both comparisons, Restore with Undo, Delete history, the two screens on
a phone, the account setting, and a recording that changed elsewhere when the
user comes back to the page.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

from browser_app_support import BASE, MEETING_TITLE, App, playwright_api  # noqa: E402
from browser_checks import en  # noqa: E402

THEMES = ("default", "cards", "classic", "desk", "focus", "workspace")
PHONE = {"width": 390, "height": 844}
PANEL = "[data-version-history]"


def _post(app, path, ok=True, **body):
    reply = app.page.request.post(f"{BASE}{path}", headers={"X-CSRFToken": app.csrf(), "Content-Type": "application/json"},
                                  data=json.dumps(body))
    assert reply.ok is ok, reply.text()
    return reply


def _allow(app, on):
    _post(app, "/admin/settings", key="enable_version_history", value="true" if on else "false", setting_type="boolean")


def _delete_history(app):
    app.page.request.delete(f"{BASE}/api/recordings/{app.ids[MEETING_TITLE]}/versions", headers={"X-CSRFToken": app.csrf()})


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        App.signed_in = None
        instance = p.chromium.launch()
        first = App(instance)
        first.open()
        _allow(first, True)
        instance.record_before = first.record(MEETING_TITLE)
        yield instance
        first.open()
        before = instance.record_before
        _post(first, "/save", id=before["id"], summary=before["summary"], notes=before["notes"] or "")
        _post(first, f"/recording/{before['id']}/update_transcription", transcription=before["transcription"])
        _delete_history(first)
        _allow(first, False)
        first.set_prefs(ui_theme="default")
        instance.close()


def _session(browser, viewport=None, dark=False):
    app = App(browser, viewport=viewport, dark=dark)
    app.open()
    return app


def _edited_meeting(app, browser_before):
    """A summary with one earlier version and a transcript with two changes."""
    _delete_history(app)
    rid = app.ids[MEETING_TITLE]
    _post(app, "/save", id=rid, summary="The budget goes up by fifty percent.\nHiring starts in May.")
    _post(app, f"/recording/{rid}/update_transcription", transcription=browser_before["transcription"])
    _delete_history(app)
    _post(app, "/save", id=rid, summary="The budget goes up by fifteen percent.\nHiring starts in May.")
    segments = json.loads(browser_before["transcription"])
    segments[0]["sentence"] = segments[0]["sentence"].rstrip(".") + " today."
    segments[-1]["speaker"] = "Leigh"
    _post(app, f"/recording/{rid}/update_transcription", transcription=json.dumps(segments))
    app.open()


@pytest.fixture()
def app(browser):
    session = _session(browser)
    _edited_meeting(session, browser.record_before)
    yield session
    session.close()


def _open(app, field=None):
    if app.phone:
        app.page.locator("[data-phone-more]").click()
        app.page.locator('[data-phone-action="version-history"]').click()
    else:
        # The Focus theme keeps its actions behind one button
        if app.page.locator("[data-focus-more]:visible").count():
            app.page.locator("[data-focus-more] > summary").click()
        app.page.locator("[data-header-more-menu] > button:visible").first.click()
        app.page.locator("[data-open-version-history]:visible").first.click()
    app.page.locator(PANEL).wait_for()
    if field:
        app.page.locator(f'{PANEL} [data-vh-field="{field}"]').click()
    app.page.locator(f"{PANEL} [data-vh-version]").first.wait_for()


def _changes(app):
    box = app.page.locator(f"{PANEL} [data-vh-changes]")
    box.wait_for()
    return {kind: box.locator(kind).all_inner_texts() for kind in ("del", "ins")}


def test_the_history_compares_restores_and_undoes(app):
    _open(app, "summary")
    rows = app.page.locator(f"{PANEL} [data-vh-version]")
    assert rows.count() == 2
    assert en("versionHistory.current") in rows.first.inner_text() and en("versionHistory.kinds.edit") in rows.first.inner_text()
    assert en("versionHistory.earliest") in rows.last.inner_text()
    # The current text shows its last change and has nothing to restore
    assert _changes(app) == {"del": ["fifty"], "ins": ["fifteen"]}
    assert app.page.locator("[data-vh-restore]").is_disabled() and not app.page.locator("[data-vh-compare]").count()
    app.shot("version-history-summary-current")
    rows.last.click()
    app.page.locator("[data-vh-restore]:enabled").wait_for()
    assert _changes(app) == {"del": ["fifteen"], "ins": ["fifty"]}
    app.shot("version-history-summary")
    app.page.locator("[data-vh-restore]").click()
    app.page.locator(PANEL).wait_for(state="detached")
    app.page.get_by_text("fifty percent").first.wait_for()
    assert "fifty" in app.record(MEETING_TITLE)["summary"]
    app.shot("version-history-restored")
    app.page.locator("#toastContainer").get_by_text(en("versionHistory.undo")).click()
    app.page.get_by_text("fifteen percent").first.wait_for()
    assert "fifteen" in app.record(MEETING_TITLE)["summary"]
    _open(app, "summary")
    assert app.page.locator(f"{PANEL} [data-vh-version]").count() == 2


def test_a_version_between_others_has_both_comparisons(app):
    rid = app.ids[MEETING_TITLE]
    version = app.page.request.get(f"{BASE}/api/recordings/{rid}/versions?field=summary").json()["versions"][0]["id"]
    _post(app, f"/api/recordings/{rid}/versions/{version}/restore")
    app.open()
    _open(app, "summary")
    rows = app.page.locator(f"{PANEL} [data-vh-version]")
    assert rows.count() == 3 and en("versionHistory.kinds.restore") in rows.first.inner_text()
    rows.nth(1).click()
    app.page.locator('[data-vh-compare="edit"]').wait_for()
    assert _changes(app) == {"del": ["fifty"], "ins": ["fifteen"]}
    app.shot("version-history-between")
    app.page.locator('[data-vh-compare="edit"]').click()
    app.wait("() => document.querySelector('[data-vh-compare=edit]').classList.contains('is-active')")
    assert _changes(app) == {"del": ["fifty"], "ins": ["fifteen"]}


def test_the_dialog_opens_on_the_text_that_has_a_history(app):
    _delete_history(app)
    _post(app, "/save", id=app.ids[MEETING_TITLE], summary="The budget goes up by twenty percent.")
    app.open()
    _open(app)
    tab = app.page.locator('[data-vh-field="summary"]')
    assert tab.get_attribute("aria-pressed") == "true" and tab.inner_text().split() == [en("summary.title"), "1"]
    app.shot("version-history-opens-on-summary")
    app.page.locator('[data-vh-field="transcript"]').click()
    app.page.locator("[data-vh-empty]").wait_for()
    assert app.page.locator("[data-vh-delete]").count() == 1


def _restore_the_earliest(app):
    _open(app, "summary")
    app.page.locator(f"{PANEL} [data-vh-version]").last.click()
    app.page.locator("[data-vh-restore]:enabled").click()
    app.page.locator(PANEL).wait_for(state="detached")
    return app.page.locator("#toastContainer").get_by_text(en("versionHistory.undo"))


def test_undo_while_the_list_is_open_updates_the_list(app):
    undo = _restore_the_earliest(app)
    _open(app, "summary")
    rows = app.page.locator(f"{PANEL} [data-vh-version]")
    assert rows.count() == 3
    undo.click()
    app.wait("() => document.querySelectorAll('[data-vh-version]').length === 2")
    assert _changes(app) == {"del": ["fifty"], "ins": ["fifteen"]}


def test_undo_asks_when_the_text_was_changed_after_the_restore(app):
    undo = _restore_the_earliest(app)
    _post(app, "/save", id=app.ids[MEETING_TITLE], summary="Written after the restore")
    undo.click()
    dialog = app.page.locator("[data-app-dialog]")
    dialog.get_by_text(en("versionHistory.newerTitle")).wait_for()
    assert app.page.evaluate("() => document.activeElement.hasAttribute('data-app-dialog-cancel')")
    app.shot("version-history-undo-asks")
    app.page.keyboard.press("Enter")
    dialog.wait_for(state="detached")
    assert app.record(MEETING_TITLE)["summary"] == "Written after the restore"


def test_a_change_of_the_times_is_shown(app):
    segments = json.loads(app.record(MEETING_TITLE)["transcription"])
    _delete_history(app)
    segments[1]["start_time"] += 0.25
    _post(app, f"/recording/{app.ids[MEETING_TITLE]}/update_transcription", transcription=json.dumps(segments))
    app.open()
    _open(app)
    assert en("versionHistory.kinds.times") in app.page.locator(f"{PANEL} [data-vh-version]").first.inner_text()
    found = _changes(app)
    assert len(found["del"]) == len(found["ins"]) == 1 and found["del"] != found["ins"]
    app.shot("version-history-times")
    app.page.locator(f"{PANEL} [data-vh-version]").last.click()
    app.page.locator("[data-vh-restore]:enabled").wait_for()


def test_the_history_can_be_deleted(app):
    _open(app)
    app.page.locator("[data-vh-delete]").click()
    app.page.locator("[data-app-dialog]").get_by_role("button", name=en("versionHistory.delete")).click()
    app.page.locator("[data-vh-empty]").wait_for()
    app.page.locator('[data-vh-field="summary"]').click()
    app.page.locator("[data-vh-empty]").wait_for()
    assert not app.page.locator("[data-vh-delete], .vh-count").count()
    app.shot("version-history-empty")


def test_every_theme_on_a_computer_and_a_phone(browser, app):
    for theme in THEMES:
        app.set_prefs(ui_theme=theme)
        for dark in (False, True) if theme in ("default", "workspace") else (False,):
            wide = _session(browser, dark=dark)
            _open(wide, "transcript")
            found = _changes(wide)
            assert "Leigh" in found["ins"], (theme, found)
            assert en("versionHistory.kinds.speakers") in wide.page.locator("[data-vh-version]").first.inner_text()
            wide.page.locator("[data-vh-version]").last.click()
            wide.page.locator("[data-vh-restore]:enabled").wait_for()
            assert "Leigh" in _changes(wide)["del"], theme
            footer = wide.page.locator("[data-vh-restore]").bounding_box()
            assert footer["y"] + footer["height"] <= 800, theme
            wide.shot(f"version-history-{theme}{'-dark' if dark else ''}")
            wide.page.keyboard.press("Escape")
            wide.page.locator(PANEL).wait_for(state="detached")
            wide.close()
        phone = _session(browser, viewport=PHONE)
        _open(phone, "transcript")
        assert not phone.page.locator("[data-vh-restore]").count()
        phone.shot(f"version-history-{theme}-phone-list")
        phone.page.locator("[data-vh-version]").last.click()
        _changes(phone)
        assert not phone.page.locator("[data-vh-version]:visible").count(), theme
        assert phone.page.evaluate("() => document.documentElement.scrollWidth") <= PHONE["width"], theme
        phone.shot(f"version-history-{theme}-phone-one")
        phone.page.locator("[data-vh-back]").click()
        phone.page.locator("[data-vh-version]:visible").first.wait_for()
        phone.close()


def test_a_change_made_elsewhere_is_shown_on_return(app):
    app.page.wait_for_timeout(300)
    _post(app, "/save", id=app.ids[MEETING_TITLE], summary="Changed in another tab")
    app.page.evaluate("() => window.dispatchEvent(new Event('focus'))")
    app.page.get_by_text("Changed in another tab").first.wait_for()
    app.page.get_by_text(en("textChanged.updated")).first.wait_for()


def test_the_account_setting_asks_before_it_deletes(browser, app):
    app.open_page("/account#preferences")
    box = app.page.locator("#prefKeepVersionHistory")
    box.wait_for(state="attached")
    assert box.is_checked()
    app.page.evaluate("() => { const e = document.querySelector('#prefKeepVersionHistory'); e.checked = false; e.dispatchEvent(new Event('change', { bubbles: true })); }")
    dialog = app.page.locator("[data-app-dialog]")
    dialog.wait_for()
    app.shot("version-history-account")
    dialog.get_by_text(en("common.cancel")).click()
    assert box.is_checked()


def test_nothing_is_shown_while_the_history_is_off(browser, app):
    _allow(app, False)
    try:
        off = _session(browser)
        off.page.locator("[data-header-more-menu] > button:visible").first.click()
        assert off.page.locator("[data-open-version-history]").count() == 0
        off.open_page("/account")
        assert off.page.locator("#prefKeepVersionHistory").count() == 0
        off.close()
    finally:
        _allow(app, True)
