"""Browser test of edits that meet a newer text: the same recording changed
elsewhere while its summary, notes or transcript is edited, an editor that is
open when another recording is chosen, and Cancel after an autosave.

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
from seed_recordings import TITLES  # noqa: E402

OTHER = TITLES[0]

EDITOR = ".CodeMirror"
VIEWPORT = {"width": int(os.environ.get("SPEAKR_E2E_WIDTH", "1280")), "height": 800}
DIALOG = "[data-app-dialog]"


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        App.signed_in = None
        instance = p.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture()
def app(browser):
    session = App(browser, viewport=VIEWPORT)
    session.open()
    before = {title: session.record(title) for title in (MEETING_TITLE, OTHER)}
    yield session
    for title, record in before.items():
        _save(session, title, summary=record["summary"] or "", notes=record["notes"] or "")
    _post(session, f"/recording/{session.ids[MEETING_TITLE]}/update_transcription",
          transcription=before[MEETING_TITLE]["transcription"])
    session.close()


def _post(app, path, **body):
    reply = app.page.request.post(f"{BASE}{path}", headers={"X-CSRFToken": app.csrf(), "Content-Type": "application/json"},
                                  data=json.dumps(body))
    assert reply.ok, reply.text()


def _save(app, title, **fields):
    """A change made elsewhere."""
    _post(app, "/save", id=app.ids[title], **fields)


def _tab(app, name):
    app.page.locator(f'[role="tab"]:has-text("{name}"):visible, button:has-text("{name}"):visible').first.click()


def _edit(app, field):
    if field == "notes":
        _tab(app, "Notes")
    label = en("buttons.editSummary" if field == "summary" else "buttons.editNotes")
    # With wide fonts or in a narrow panel the buttons are in the menu of the tab bar
    inline = app.page.locator(f'button[title="{label}"]:visible')
    more = app.page.locator("#rightMainColumn .tabs-bar__more:visible")
    inline.or_(more).first.wait_for()
    if inline.count():
        inline.first.click()
    else:
        more.locator("summary").click()
        more.locator("button", has_text=label).click()
    app.page.locator(EDITOR).wait_for()


def _type(app, text):
    app.page.evaluate("([css, text]) => document.querySelector(css).CodeMirror.setValue(text)", [EDITOR, text])


def _press(app, key):
    app.page.locator(f'button:has-text("{en(key)}"):visible').last.click()


def _dialog(app):
    dialog = app.page.locator(DIALOG).filter(has_text=en("textChanged.title"))
    dialog.wait_for()
    return dialog


@pytest.mark.parametrize("field", ["summary", "notes"])
def test_the_user_is_asked_before_a_newer_text_is_replaced(app, field):
    _edit(app, field)
    _save(app, MEETING_TITLE, **{field: "Newer from elsewhere"})
    _type(app, "Mine")
    # The autosave finds the newer text
    dialog = _dialog(app)
    app.shot(f"text-changed-{field}")
    dialog.get_by_text(en("textChanged.keepEditing")).click()
    assert app.record(MEETING_TITLE)[field] == "Newer from elsewhere"
    # No second question from the autosave
    _type(app, "Mine and more")
    app.page.wait_for_timeout(2600)
    assert app.page.locator(DIALOG).filter(has_text=en("textChanged.title")).count() == 0
    _press(app, "buttons.save")
    _dialog(app).get_by_text(en("textChanged.replace")).click()
    app.page.locator(EDITOR).wait_for(state="detached")
    assert app.record(MEETING_TITLE)[field] == "Mine and more"
    # The next edit starts from what was saved
    _edit(app, field)
    _type(app, "And again")
    _press(app, "buttons.save")
    app.page.locator(EDITOR).wait_for(state="detached")
    assert app.record(MEETING_TITLE)[field] == "And again"


def test_the_newer_summary_can_be_loaded(app):
    _edit(app, "summary")
    _save(app, MEETING_TITLE, summary="Newer from elsewhere")
    _type(app, "Mine")
    _dialog(app).get_by_text(en("textChanged.load")).click()
    app.page.locator(EDITOR).wait_for(state="detached")
    app.page.get_by_text("Newer from elsewhere").first.wait_for()
    assert app.record(MEETING_TITLE)["summary"] == "Newer from elsewhere"


def test_a_note_does_not_bring_back_an_older_summary(app):
    _save(app, MEETING_TITLE, summary="Newer from elsewhere")
    _edit(app, "notes")
    _type(app, "A note")
    _press(app, "buttons.save")
    app.page.locator(EDITOR).wait_for(state="detached")
    record = app.record(MEETING_TITLE)
    assert (record["notes"], record["summary"]) == ("A note", "Newer from elsewhere")


def test_an_open_editor_stays_with_its_recording(app):
    other = app.record(OTHER)["notes"]
    _edit(app, "notes")
    _type(app, "Typed in the meeting")
    app.page.locator("aside.sidebar").get_by_text(OTHER).first.click()
    app.wait("(id) => location.pathname.endsWith('/' + id)", app.ids[OTHER])
    app.page.wait_for_timeout(2600)
    assert app.record(OTHER)["notes"] == other
    assert app.record(MEETING_TITLE)["notes"] == "Typed in the meeting"
    assert app.page.locator(EDITOR).count() == 0


def test_cancel_after_an_autosave_restores_the_text(app):
    before = app.record(MEETING_TITLE)["summary"]
    _edit(app, "summary")
    with app.page.expect_response(lambda r: r.url.endswith("/save")):
        _type(app, "Not wanted")
    with app.page.expect_response(lambda r: r.url.endswith("/save")):
        _press(app, "buttons.cancel")
    app.page.wait_for_timeout(200)
    assert app.record(MEETING_TITLE)["summary"] == before
    app.page.get_by_text(before).first.wait_for()


def test_the_user_is_asked_before_a_newer_transcript_is_replaced(app):
    record = app.record(MEETING_TITLE)
    newer = json.loads(record["transcription"])
    newer[0]["sentence"] = "Newer from elsewhere."
    app.page.locator(f'button[title="{en("tooltips.editTranscript")}"]:visible').first.click()
    save = app.page.locator('[data-asr-action="save-close"]')
    row = app.page.locator(".asr-editor-modal textarea").first
    row.wait_for()
    _post(app, f"/recording/{app.ids[MEETING_TITLE]}/update_transcription", transcription=json.dumps(newer))
    row.click()
    app.page.keyboard.type("Mine ")
    save.click()
    dialog = _dialog(app)
    app.shot("text-changed-transcript")
    dialog.get_by_text(en("textChanged.load")).click()
    save.wait_for(state="detached")
    app.page.get_by_text("Newer from elsewhere.").first.wait_for()
    assert json.loads(app.record(MEETING_TITLE)["transcription"])[0]["sentence"] == "Newer from elsewhere."
