"""Browser tests of saving an Ambrose recording chat as a note.

The chat answers are given by the test through the recording chat's event
stream, so no language model is needed. The recordings come from
seed_recordings.py. Each test starts from the seeded notes and removes what
it created; every step fails on a JavaScript error, an unexpected same-origin
response of 400 or higher and template text left in the page.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import json
import os
import re
import secrets
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_app_support import BASE, DESKTOP, MEETING_TITLE, App  # noqa: E402
from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402

WAIT = 30000
PANEL = ".note-export-panel"
PREVIEW = ".ne-preview"
APP_DIALOG = "[data-app-dialog]"
EDITOR = ".CodeMirror"
TITLE = MEETING_TITLE


def _post(session, path, **body):
    token = getattr(session, "_csrf_token", None) or session.csrf()
    reply = session.page.request.post(
        f"{BASE}{path}",
        headers={"X-CSRFToken": token, "Content-Type": "application/json"},
        data=json.dumps(body),
    )
    assert reply.ok, f"POST {path}: HTTP {reply.status} {reply.text()}"
    return reply


def _delete(session, path):
    token = getattr(session, "_csrf_token", None) or session.csrf()
    return session.page.request.delete(f"{BASE}{path}", headers={"X-CSRFToken": token})


def _save(session, title, **fields):
    _post(session, "/save", id=session.ids[title], **fields)


def _sse(events):
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


def _chat_route(page, *responses):
    """Answer the recording chat with the given event lists in order."""
    queue = list(responses)
    sent = []

    def handler(route):
        sent.append(json.loads(route.request.post_data or "{}"))
        events = queue.pop(0) if queue else [{"delta": "Done.", "end_of_stream": True}]
        route.fulfill(status=200, content_type="text/event-stream", body=_sse(events))

    page.route(re.compile(r"/chat$"), handler)
    return sent


def _answer(text, thinking=None, truncated=False):
    events = []
    if thinking:
        events.append({"thinking": thinking})
    events.append({"delta": text})
    end = {"end_of_stream": True}
    if truncated:
        end["truncated"] = True
    events.append(end)
    return events


def _open_chat(page, phone=False):
    if phone:
        page.locator('[data-phone-tab="chat"]').click()
        pane = page.locator('[data-phone-pane="chat"]')
        pane.wait_for(state="visible", timeout=WAIT)
        return pane, '[data-phone-pane="chat"]'
    panel = page.locator(".floating-chat-panel")
    if not panel.is_visible():
        fab = page.locator(".floating-chat-fab")
        fab.wait_for(state="visible", timeout=WAIT)
        fab.click()
        panel.wait_for(state="visible", timeout=WAIT)
    return panel, ".floating-chat-panel"


def _ask(page, root, root_selector, question, count):
    composer = root.locator("textarea.field").first
    composer.fill(question)
    composer.press("Enter")
    page.wait_for_function(
        """([selector, n]) => {
            const root = document.querySelector(selector);
            if (!root) return false;
            if (root.querySelectorAll('.user-message').length < n) return false;
            return !!root.querySelector('.assistant-composer button .fa-paper-plane');
        }""",
        arg=[root_selector, count],
        timeout=WAIT,
    )


def _open_dialog(page, root):
    button = root.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']")
    button.click()
    dialog = page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)
    return dialog


def _preview(dialog):
    """The Markdown that Save stores: the notes with the added text."""
    return dialog.page.evaluate("() => document.querySelector('#app')._vnode.component.setupState.noteExport.result")


def _shown(dialog):
    return dialog.locator(PREVIEW).inner_text()


def _choose(dialog, field, value):
    dialog.locator(f"[data-note-{field}='{value}']").click()


def _chosen(dialog, field):
    return dialog.locator(f"[data-note-{field}][aria-checked='true']").get_attribute(f"data-note-{field}")


def _cancel_dialog(dialog):
    dialog.locator("[data-note-cancel]").click()
    dialog.wait_for(state="detached", timeout=WAIT)


def _save_dialog(page, dialog, status=200):
    with page.expect_response(lambda r: r.url.endswith("/save") and r.request.method == "POST", timeout=WAIT) as reply:
        dialog.locator("[data-note-save]").click()
    assert reply.value.status == status, f"save status {reply.value.status}, expected {status}"
    if status == 200:
        assert reply.value.ok
        dialog.wait_for(state="detached", timeout=WAIT)
    return reply.value


def _notes_tab(page, phone=False):
    if phone:
        page.locator('[data-phone-tab="notes"]').click()
        pane = page.locator('[data-phone-pane="notes"]')
        pane.wait_for(state="visible", timeout=WAIT)
        return pane
    page.locator("#rightMainColumn .tabs .tab", has_text=en("notes.title")).first.click()
    pane = page.locator("#rightMainColumn .pane-split__main")
    pane.wait_for(state="visible", timeout=WAIT)
    return pane


def _edit_notes(page):
    label = en("buttons.editNotes")
    inline = page.locator(f'#rightMainColumn button[title="{label}"]:visible')
    more = page.locator("#rightMainColumn .tabs-bar__more:visible")
    inline.or_(more).first.wait_for(timeout=WAIT)
    if inline.count():
        inline.first.click()
    else:
        more.locator("summary").click()
        more.locator("button", has_text=label).click()
    page.locator(EDITOR).wait_for(timeout=WAIT)


def _close_chat(page):
    panel = page.locator(".floating-chat-panel")
    if panel.is_visible():
        panel.locator(".floating-chat-header-actions button").last.click()
        panel.wait_for(state="detached", timeout=WAIT)


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        App.signed_in = None
        instance = p.chromium.launch()
        yield instance
        instance.close()


def _fresh(browser, viewport=None):
    session = App(browser, viewport=viewport or DESKTOP)
    session.open(TITLE)
    if TITLE not in session.ids:
        session.close()
        precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
    return session


@pytest.fixture()
def app(browser):
    session = _fresh(browser)
    before = {title: session.record(title).get("notes") or "" for title in TITLES if title in session.ids}
    token = session.csrf()
    yield session
    session.leave()
    session._csrf_token = token
    try:
        for title, notes in before.items():
            _save(session, title, notes=notes)
    finally:
        session._csrf_token = None
        session.close()


@pytest.fixture()
def phone_app(browser):
    session = _fresh(browser, {"width": 390, "height": 844})
    before = session.record(TITLE).get("notes") or ""
    token = session.csrf()
    yield session
    session.leave()
    session._csrf_token = token
    try:
        _save(session, TITLE, notes=before)
    finally:
        session._csrf_token = None
        session.close()


def _basic_chat(app, question="What was decided?", answer="The **budget** was approved."):
    sent = _chat_route(app.page, _answer(answer))
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, question, 1)
    return sent


def test_whole_chat_export_and_open_notes_action(app):
    _save(app, TITLE, notes="Existing note.")
    _basic_chat(app)
    panel = app.page.locator(".floating-chat-panel")

    dialog = _open_dialog(app.page, panel)
    assert dialog.get_attribute("role") == "dialog"
    assert dialog.get_attribute("aria-modal") == "true"

    # The name of the dialog and the recording are on one line
    parts = dialog.locator("#note-export-title > span")
    assert parts.all_inner_texts() == [en("chatExport.dialogTitleChat"), TITLE]
    name, recording = parts.nth(0).bounding_box(), parts.nth(1).bounding_box()
    assert recording["x"] > name["x"] + name["width"]
    assert abs((name["y"] + name["height"]) - (recording["y"] + recording["height"])) < 6
    assert dialog.locator("[data-note-scope]").count() == 0
    assert _chosen(dialog, "mode") == "append"
    assert dialog.locator("[data-note-public]").count() == 0

    preview = _preview(dialog)
    assert preview.startswith("Existing note.\n\n## Ambrose chat - ")
    assert preview.endswith("\n\n> What was decided?\n\nThe **budget** was approved.")
    # Shown as the note will look, without the notes that are there already
    shown = _shown(dialog)
    assert "The budget was approved." in shown and "What was decided?" in shown
    assert "**" not in shown and "Existing note." not in shown

    response = _save_dialog(app.page, dialog)
    assert response.ok
    saved = app.record(TITLE)["notes"]
    assert saved == preview
    expected_toast = en("chatExport.savedToast").replace("{{title}}", TITLE)
    toast = app.page.locator("#toastContainer").get_by_text(expected_toast, exact=False).first
    toast.wait_for(timeout=WAIT)
    action = app.page.locator("#toastContainer .toast__action", has_text=en("chatExport.openNotes"))
    action.click()
    app.page.locator("#rightMainColumn .tabs .tab.is-active", has_text=en("notes.title")).wait_for(timeout=WAIT)
    # The floating chat covers the notes, so it closes; the chat is kept
    app.page.locator(".floating-chat-panel").wait_for(state="detached", timeout=WAIT)
    _open_chat(app.page)
    assert app.page.locator(".floating-chat-panel .user-message").count() == 1
    _close_chat(app.page)
    rendered = _notes_tab(app.page)
    app.page.get_by_text("The budget was approved.").first.wait_for(timeout=WAIT)
    assert "Existing note." in rendered.inner_text()

    # The saved note survives a reload and is shown in the Notes tab.
    app.open(TITLE)
    notes = _notes_tab(app.page)
    app.page.get_by_text("The budget was approved.").first.wait_for(timeout=WAIT)
    assert "Existing note." in notes.inner_text()
    app.check("whole chat export")


def test_per_answer_export_modes_and_empty_notes(app):
    _save(app, TITLE, notes="Existing note.")
    sent = _chat_route(
        app.page,
        _answer("First answer."),
        _answer("Second answer."),
    )
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, "First question?", 1)
    _ask(app.page, root, selector, "Second question?", 2)
    assert len(sent) == 2
    panel = app.page.locator(".floating-chat-panel")
    assert panel.locator(".assistant-answer-actions").count() == 2

    second = panel.locator(".ai-message", has_text="Second answer.")
    second_actions = second.locator(".assistant-answer-actions")
    second_actions.locator(f"button[aria-label='{en('chatExport.saveAnswerAsNote')}']").click()
    dialog = app.page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)

    assert en("chatExport.dialogTitleAnswer") in dialog.inner_text()
    assert _chosen(dialog, "scope") == "selected"
    preview = _preview(dialog)
    assert "Second answer." in preview and "First answer." not in preview
    assert "Second question" in preview and "First question" not in preview

    # Switching to the whole chat keeps the timestamp and adds the other exchange.
    _choose(dialog, "scope", "whole")
    assert en("chatExport.dialogTitleChat") in dialog.inner_text()
    whole_preview = _preview(dialog)
    assert "First answer." in whole_preview and "Second answer." in whole_preview
    assert whole_preview.count("## Ambrose chat - ") == 1
    assert whole_preview.count("\n> ") == 2

    # Prepend places the export before the existing notes and announces the update.
    _choose(dialog, "mode", "prepend")
    prepend = _preview(dialog)
    assert prepend.endswith("Existing note.")
    assert prepend.index("## Ambrose chat - ") < prepend.index("Existing note.")
    status = dialog.locator(".ne-sr").inner_text()
    assert status == en("chatExport.previewUpdated")

    # Replace asks first; Cancel writes nothing and leaves the dialog open.
    _choose(dialog, "mode", "replace")
    assert dialog.locator("[data-note-save]").inner_text().strip() == en("chatExport.replace")
    assert "Existing note." not in _preview(dialog)
    dialog.locator("[data-note-save]").click()
    confirm = app.page.locator(APP_DIALOG)
    confirm.wait_for(timeout=WAIT)
    assert en("chatExport.replaceConfirmTitle") in confirm.inner_text()
    assert en("chatExport.replaceConfirmMessage") in confirm.inner_text()
    assert en("chatExport.replaceNoHistoryHint") in confirm.inner_text()
    assert confirm.locator("[data-app-dialog-cancel]").evaluate("el => document.activeElement === el")
    confirm.locator("[data-app-dialog-cancel]").click()
    confirm.wait_for(state="detached", timeout=WAIT)
    dialog.wait_for(state="visible")
    assert app.record(TITLE)["notes"] == "Existing note."

    # Save the selected answer in append mode.
    _choose(dialog, "scope", "selected")
    _choose(dialog, "mode", "append")
    selected_preview = _preview(dialog)
    _save_dialog(app.page, dialog)
    assert app.record(TITLE)["notes"] == selected_preview

    # Empty notes: there is no place to choose, and nothing to confirm.
    _save(app, TITLE, notes="")
    app.open(TITLE)
    sent = _chat_route(app.page, _answer("Fresh answer."))
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, "Fresh question?", 1)
    panel = app.page.locator(".floating-chat-panel")
    dialog = _open_dialog(app.page, panel)
    assert dialog.locator("[data-note-mode]").count() == 0
    block = _preview(dialog)
    assert "Fresh answer." in block
    # The tab kept the earlier chat turns on the reload.
    exchanges = block.count("\n> ")
    assert exchanges == 3
    _save_dialog(app.page, dialog)
    assert app.record(TITLE)["notes"] == block
    assert app.page.locator(APP_DIALOG).count() == 0

    # A second export in the same chat appends a second block.
    dialog = _open_dialog(app.page, panel)
    second_result = _preview(dialog)
    assert second_result.startswith(block + "\n\n")
    assert second_result.count("## Ambrose chat - ") == 2
    _save_dialog(app.page, dialog)
    notes = app.record(TITLE)["notes"]
    assert notes == second_result
    assert notes.count("\n> ") == 2 * exchanges
    app.check("per-answer export and modes")


def test_editor_gate_keep_and_save_notes(app):
    _save(app, TITLE, notes="Initial notes.")
    app.open(TITLE)
    _basic_chat(app)
    panel = app.page.locator(".floating-chat-panel")
    _close_chat(app.page)
    _notes_tab(app.page)
    _edit_notes(app.page)

    app.page.evaluate(
        "([css, text]) => document.querySelector(css).CodeMirror.setValue(text)",
        [EDITOR, "Draft in the editor."],
    )
    panel, selector = _open_chat(app.page)
    dialog = app.page.locator(PANEL)
    panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").click()
    confirm = app.page.locator(APP_DIALOG)
    confirm.wait_for(timeout=WAIT)
    assert en("chatExport.editorOpenTitle") in confirm.inner_text()
    assert en("chatExport.editorOpenMessage") in confirm.inner_text()

    confirm.locator("[data-app-dialog-cancel]", has_text=en("chatExport.keepEditing")).click()
    confirm.wait_for(state="detached", timeout=WAIT)
    assert dialog.count() == 0
    assert app.page.locator(EDITOR).is_visible()
    assert app.page.evaluate("() => document.querySelector('.CodeMirror').CodeMirror.getValue()") == "Draft in the editor."

    panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").click()
    confirm = app.page.locator(APP_DIALOG)
    confirm.wait_for(timeout=WAIT)
    with app.page.expect_response(lambda r: r.url.endswith("/save") and r.request.method == "POST", timeout=WAIT) as reply:
        confirm.locator("[data-app-dialog-confirm]", has_text=en("chatExport.saveNotesAndContinue")).click()
    assert reply.value.ok, f"notes editor save: HTTP {reply.value.status} {reply.value.text()}"
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)
    assert app.page.locator(EDITOR).count() == 0
    assert app.record(TITLE)["notes"] == "Draft in the editor."
    assert "Draft in the editor." in _preview(dialog)
    _cancel_dialog(dialog)
    app.check("notes editor gate")


def test_editor_save_failure_aborts_export(app):
    _save(app, TITLE, notes="Before failure.")
    app.open(TITLE)
    _basic_chat(app)
    _close_chat(app.page)
    _notes_tab(app.page)
    _edit_notes(app.page)
    app.page.evaluate(
        "([css, text]) => document.querySelector(css).CodeMirror.setValue(text)",
        [EDITOR, "Unsaved because the server fails."],
    )
    app.problems.expect(500, "/save")

    def failing(route):
        route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "save failed"}))

    app.page.route(re.compile(r"/save$"), failing)
    panel, _ = _open_chat(app.page)
    panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").click()
    confirm = app.page.locator(APP_DIALOG)
    confirm.wait_for(timeout=WAIT)
    with app.page.expect_response(lambda r: r.url.endswith("/save") and r.request.method == "POST", timeout=WAIT):
        confirm.locator("[data-app-dialog-confirm]", has_text=en("chatExport.saveNotesAndContinue")).click()
    confirm.wait_for(state="detached", timeout=WAIT)
    assert app.page.locator(PANEL).count() == 0
    assert app.page.locator(EDITOR).is_visible()
    assert app.record(TITLE)["notes"] == "Before failure."
    assert app.problems.unseen() == []
    app.page.unroute(re.compile(r"/save$"))
    app.check("failed notes editor save aborts export")


def test_conflict_reloads_preview_and_requires_second_save(app):
    _save(app, TITLE, notes="Initial note.")
    _basic_chat(app)
    panel = app.page.locator(".floating-chat-panel")
    dialog = _open_dialog(app.page, panel)
    assert "Initial note." in _preview(dialog)

    _save(app, TITLE, notes="Changed elsewhere.")
    app.problems.expect(409, "/save")
    with app.page.expect_response(lambda r: r.url.endswith("/save"), timeout=WAIT) as first:
        dialog.locator("[data-note-save]").click()
    assert first.value.status == 409
    dialog.locator("[data-note-conflict]", has_text=en("chatExport.notesChangedUpdated")).wait_for(timeout=WAIT)
    preview = _preview(dialog)
    assert "Changed elsewhere." in preview and "Initial note." not in preview
    assert _chosen(dialog, "mode") == "append"
    app.page.wait_for_function("() => !document.querySelector('.note-export-panel [data-note-save]').disabled")
    assert app.record(TITLE)["notes"] == "Changed elsewhere."

    _save_dialog(app.page, dialog)
    assert app.record(TITLE)["notes"] == preview
    assert app.problems.unseen() == []

    # Replace mode asks again after a conflict reload.
    dialog = _open_dialog(app.page, panel)
    _choose(dialog, "mode", "replace")
    _save(app, TITLE, notes="Changed again.")
    app.problems.expect(409, "/save")
    dialog.locator("[data-note-save]").click()
    first_confirm = app.page.locator(APP_DIALOG)
    first_confirm.wait_for(timeout=WAIT)
    with app.page.expect_response(lambda r: r.url.endswith("/save"), timeout=WAIT) as first:
        first_confirm.locator("[data-app-dialog-confirm]").click()
    first_confirm.wait_for(state="detached", timeout=WAIT)
    assert first.value.status == 409
    dialog.locator("[data-note-conflict]", has_text=en("chatExport.notesChangedUpdated")).wait_for(timeout=WAIT)
    assert _chosen(dialog, "mode") == "replace"
    assert _preview(dialog).startswith("## Ambrose chat - ")
    assert "Changed again." not in _preview(dialog)
    app.page.wait_for_function("() => !document.querySelector('.note-export-panel [data-note-save]').disabled")

    # The second Save asks to replace again; Cancel stops it.
    dialog.locator("[data-note-save]").click()
    second_confirm = app.page.locator(APP_DIALOG)
    second_confirm.wait_for(timeout=WAIT)
    assert en("chatExport.replaceConfirmTitle") in second_confirm.inner_text()
    second_confirm.locator("[data-app-dialog-cancel]").click()
    second_confirm.wait_for(state="detached", timeout=WAIT)
    assert app.record(TITLE)["notes"] == "Changed again."
    assert dialog.is_visible()

    dialog.locator("[data-note-save]").click()
    third_confirm = app.page.locator(APP_DIALOG)
    third_confirm.wait_for(timeout=WAIT)
    with app.page.expect_response(lambda r: r.url.endswith("/save") and r.request.method == "POST", timeout=WAIT) as reply:
        third_confirm.locator("[data-app-dialog-confirm]").click()
    assert reply.value.ok
    dialog.wait_for(state="detached", timeout=WAIT)
    replaced = app.record(TITLE)["notes"]
    assert "Changed again." not in replaced
    assert replaced.startswith("## Ambrose chat - ")
    assert app.problems.unseen() == []
    app.check("conflict reload")


def test_replace_with_version_history_and_restore(app):
    rid = app.ids[TITLE]
    _delete(app, f"/api/recordings/{rid}/versions")
    _post(app, "/admin/settings", key="enable_version_history", value="true", setting_type="boolean")
    try:
        # Written just before the export: autosaves of one session are one version
        _save(app, TITLE, notes="Original")
        _save(app, TITLE, notes="Original note before export.")
        app.open(TITLE)
        _basic_chat(app, answer="History answer.")
        panel = app.page.locator(".floating-chat-panel")
        dialog = _open_dialog(app.page, panel)
        _choose(dialog, "mode", "replace")
        dialog.locator("[data-note-save]").click()
        confirm = app.page.locator(APP_DIALOG)
        confirm.wait_for(timeout=WAIT)
        assert en("chatExport.replaceHistoryHint") in confirm.inner_text()
        with app.page.expect_response(lambda r: r.url.endswith("/save") and r.request.method == "POST", timeout=WAIT) as reply:
            confirm.locator("[data-app-dialog-confirm]").click()
        assert reply.value.ok
        dialog.wait_for(state="detached", timeout=WAIT)
        replaced = app.record(TITLE)["notes"]
        assert "Original note before export." not in replaced
        assert "History answer." in replaced

        # Version history keeps the replaced owner note and can restore it.
        app.page.locator("[data-header-more-menu] > button:visible").first.click()
        app.page.locator("[data-open-version-history]:visible").first.click()
        vh = app.page.locator("[data-version-history]")
        vh.wait_for(timeout=WAIT)
        vh.locator('[data-vh-field="notes"]').click()
        row = vh.locator("[data-vh-version]").nth(1)
        row.wait_for(timeout=WAIT)
        row.click()
        restore = vh.locator("[data-vh-restore]:enabled")
        restore.wait_for(timeout=WAIT)
        restore.click()
        vh.wait_for(state="detached", timeout=WAIT)
        assert app.record(TITLE)["notes"] == "Original note before export."
        app.check("version history export")
    finally:
        token = app.csrf()
        app.leave()
        app._csrf_token = token
        try:
            _delete(app, f"/api/recordings/{rid}/versions")
            _post(app, "/admin/settings", key="enable_version_history", value="false", setting_type="boolean")
        finally:
            app._csrf_token = None


def test_shared_recipient_saves_personal_notes_only(browser, app):
    _save(app, TITLE, notes="Owner notes stay private.")
    rid = app.ids[TITLE]
    settings = app.page.request.get(f"{BASE}/admin/settings").json()
    history_setting = next(s["value"] for s in settings if s["key"] == "enable_version_history")
    history_on = str(history_setting).lower() in ("true", "1")
    _post(app, "/admin/settings", key="enable_version_history", value="true", setting_type="boolean")
    _post(app, "/admin/settings", key="enable_internal_sharing", value="true", setting_type="boolean")
    username = f"ne{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(16) + "!Aa1"
    email = f"{username}@example.com"
    user_id = None
    share_id = None
    recipient = None
    try:
        created = _post(app, "/admin/users", username=username, email=email, password=password)
        user_id = created.json()["id"]
        shared = _post(app, f"/api/recordings/{rid}/share-internal",
                       user_id=user_id, can_edit=False, can_reshare=False)
        shares = app.page.request.get(f"{BASE}/api/recordings/{rid}/shares-internal").json().get("shares", [])
        matching = [s for s in shares if s.get("user_id") == user_id]
        share_id = matching[0]["id"] if matching else None
        assert shared.ok

        recipient = browser.new_context(viewport=DESKTOP, locale="en-US", timezone_id="UTC")
        page = recipient.new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, email, password)
        problems.reset()
        page.goto(f"{BASE}/recordings/{rid}")
        page.locator("#mainContentColumns").wait_for(state="visible", timeout=60000)
        page.locator("[data-tv-list]").first.wait_for(state="attached", timeout=60000)

        sent = _chat_route(page, _answer("Recipient answer."))
        root, selector = _open_chat(page)
        _ask(page, root, selector, "Recipient question?", 1)
        assert len(sent) == 1
        panel = page.locator(".floating-chat-panel")
        dialog = _open_dialog(page, panel)
        # The notes of the recipient are empty: the owner's are not shown.
        first_preview = _preview(dialog)
        _save_dialog(page, dialog)
        recipient_record = page.request.get(f"{BASE}/api/recordings/{rid}").json()
        assert recipient_record["notes"] == first_preview
        assert recipient_record["is_owner"] is False
        assert app.record(TITLE)["notes"] == "Owner notes stay private."

        # With personal notes present, Replace warns about no history.
        dialog = _open_dialog(page, panel)
        _choose(dialog, "mode", "replace")
        dialog.locator("[data-note-save]").click()
        confirm = page.locator(APP_DIALOG)
        confirm.wait_for(timeout=WAIT)
        assert en("chatExport.replaceNoHistoryHint") in confirm.inner_text()
        confirm.locator("[data-app-dialog-cancel]").click()
        confirm.wait_for(state="detached", timeout=WAIT)
        assert page.request.get(f"{BASE}/api/recordings/{rid}").json()["notes"] == first_preview

        _choose(dialog, "mode", "append")
        preview = _preview(dialog)
        assert preview.startswith(first_preview + "\n\n")
        _save_dialog(page, dialog)
        recipient_record = page.request.get(f"{BASE}/api/recordings/{rid}").json()
        assert recipient_record["notes"] == preview
        assert recipient_record["is_owner"] is False
        assert app.record(TITLE)["notes"] == "Owner notes stay private."
        # Even with instance version history on, a recipient has no history control.
        assert page.locator("[data-open-version-history]").count() == 0
        check_common(page, problems, "shared recipient export")
    finally:
        if recipient is not None:
            recipient.close()
        if share_id is not None:
            _delete(app, f"/api/internal-shares/{share_id}")
        if user_id is not None:
            _delete(app, f"/admin/users/{user_id}")
        _post(app, "/admin/settings", key="enable_version_history", value="true" if history_on else "false", setting_type="boolean")
        _post(app, "/admin/settings", key="enable_internal_sharing", value="", setting_type="boolean")


def test_warnings_partials_thinking_and_preview_safety(app):
    _save(app, TITLE, notes="")
    remote_requests = []

    def remote(route):
        remote_requests.append(route.request.url)
        route.abort()

    app.page.route(re.compile(r"^http://remote\.invalid/.*"), remote)
    answer_text = (
        "Visit [site](https://example.invalid/x) and ![img](http://remote.invalid/a.png)\n\n"
        '<img src="http://remote.invalid/raw.png" onerror="window.__xss=1">\n\n'
        "The **budget** was approved."
    )
    _chat_route(
        app.page,
        _answer(answer_text, thinking="SECRET_CHAIN_OF_THOUGHT"),
        [{"error": "boom"}],
        _answer("Partial answer.", truncated=True),
    )
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, "First question?", 1)
    _ask(app.page, root, selector, "Second question?", 2)
    _ask(app.page, root, selector, "Third question?", 3)
    panel = app.page.locator(".floating-chat-panel")
    # The failed answer has no action; the other two do.
    assert panel.locator(".assistant-answer-actions").count() == 2
    app.page.wait_for_timeout(300)
    remote_requests.clear()
    # The chat itself renders the answer: the CSP blocks its two remote images
    # and logs that. That belongs to the chat, not to the export preview.
    blocked = [e for e in app.problems.errors if "remote.invalid" in e and "Content Security Policy" in e]
    assert len(blocked) == 2, app.problems.errors
    app.problems.errors[:] = [e for e in app.problems.errors if e not in blocked]

    dialog = _open_dialog(app.page, panel)
    preview = _preview(dialog)
    assert "SECRET_CHAIN_OF_THOUGHT" not in preview
    assert "The **budget** was approved." in preview
    assert "Partial answer." in preview
    assert en("chatExport.noticeTruncated") in preview
    assert "![img](http://remote.invalid/a.png)" in preview
    assert "boom" not in preview
    # The preview is sanitized like the chat, and the CSP blocks the remote images
    app.page.wait_for_timeout(300)
    assert remote_requests == [], f"preview loaded remote content: {remote_requests}"
    assert dialog.locator(f"{PREVIEW} [onerror]").count() == 0
    assert app.page.evaluate("() => window.__xss") is None
    app.problems.errors[:] = [e for e in app.problems.errors if not ("remote.invalid" in e and "Content Security Policy" in e)]
    assert dialog.locator("[data-note-excluded]").inner_text() == en("chatExport.excluded").replace("{{count}}", "1")

    # Failed answer is omitted from the result.
    assert "Second question" not in preview
    expected_questions = preview.count("\n> ")
    assert expected_questions == 2
    _save_dialog(app.page, dialog)
    saved = app.record(TITLE)["notes"]
    assert saved == preview
    record = app.record(TITLE)
    assert "onerror" not in (record.get("notes_html") or "")
    assert "The <strong>budget</strong> was approved." in (record.get("notes_html") or "")
    app.check("partial answers and preview safety")


def test_limits_and_server_validation_message(app):
    _save(app, TITLE, notes="")
    _basic_chat(app, answer="Limit answer.")
    panel = app.page.locator(".floating-chat-panel")
    dialog = _open_dialog(app.page, panel)
    block = _preview(dialog)
    _cancel_dialog(dialog)

    # A result of exactly 200,000 code points can be saved.
    padding = 200000 - len(block) - 2
    assert padding > 0
    _save(app, TITLE, notes="A" * padding)
    dialog = _open_dialog(app.page, panel)
    preview = _preview(dialog)
    assert len(preview) == 200000
    assert dialog.locator("[data-note-limit]").count() == 0
    assert dialog.locator("[data-note-save]").is_enabled()
    _save_dialog(app.page, dialog)
    assert len(app.record(TITLE)["notes"]) == 200000

    # One code point more disables Save with the visible reason, without any request.
    _save(app, TITLE, notes="A" * 200000)
    dialog = _open_dialog(app.page, panel)
    over_preview = _preview(dialog)
    assert len(over_preview) == 200000 + 2 + len(block)
    reason = dialog.locator("#note-export-disabled-reason")
    assert reason.get_attribute("role") == "alert"
    assert en("chatExport.tooLong").replace("{{count}}", f"{len(over_preview):,}").replace("{{limit}}", "200,000") in reason.inner_text()
    save_button = dialog.locator("[data-note-save]")
    assert save_button.is_disabled()
    assert save_button.get_attribute("aria-describedby") == "note-export-disabled-reason"
    _cancel_dialog(dialog)

    # Astral characters count as one code point each, matching the server.
    _save(app, TITLE, notes="\U0001F600" * 5)
    dialog = _open_dialog(app.page, panel)
    astral_preview = _preview(dialog)
    assert len(astral_preview) == 5 + 2 + len(block)
    _cancel_dialog(dialog)

    # A server refusal is shown in the dialog, which stays open for correction.
    _save(app, TITLE, notes="")
    dialog = _open_dialog(app.page, panel)
    app.problems.expect(400, "/save")

    def refuse(route):
        route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "notes rejected by server"}))

    app.page.route(re.compile(r"/save$"), refuse)
    response = _save_dialog(app.page, dialog, status=400)
    assert response.status == 400
    alert = dialog.locator("[data-note-error]")
    alert.wait_for(timeout=WAIT)
    expected = en("chatExport.invalidSave").replace("{{error}}", "notes rejected by server")
    assert expected in alert.inner_text()
    assert dialog.is_visible()
    assert dialog.locator("[data-note-save]").is_enabled()
    assert app.problems.unseen() == []
    app.page.unroute(re.compile(r"/save$"))
    _cancel_dialog(dialog)
    app.check("note limits and server refusal")


def test_incognito_hides_actions_and_blocks_opener(app):
    def config(route):
        response = route.fetch()
        body = response.json()
        body.update({"enable_incognito_mode": True})
        route.fulfill(response=response, body=json.dumps(body),
                      headers={**response.headers, "content-type": "application/json"})

    app.page.route(re.compile(r"/api/config$"), config)
    recording = {
        "id": "incognito", "incognito": True, "title": "Incognito export check",
        "status": "COMPLETED",
        "transcription": json.dumps([{"start": 0, "end": 2, "sentence": "Hello there.", "speaker": "SPEAKER_00"}]),
        "summary": "A summary kept in this tab only.", "notes": "", "participants": "",
        "audio_duration_seconds": 2, "created_at": "2026-03-05T09:15:00",
        "meeting_date": "2026-03-05T09:15:00", "tags": [],
    }
    app.leave()
    app.page.goto(f"{BASE}/")
    app.page.evaluate(
        """(data) => { localStorage.removeItem('lastSelectedRecordingId');
            sessionStorage.setItem('speakr_incognito_recording', JSON.stringify(data)); }""",
        recording,
    )
    app.leave()
    app.page.goto(f"{BASE}/")
    card = app.page.locator("aside.sidebar").get_by_text("Incognito export check", exact=True)
    card.first.wait_for(state="attached", timeout=60000)
    card.first.click()
    app.page.locator(".floating-chat-fab").wait_for(state="visible", timeout=WAIT)

    _chat_route(app.page, _answer("Incognito answer."))
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, "Incognito question?", 1)
    panel = app.page.locator(".floating-chat-panel")
    panel.locator(".assistant-answer-actions").wait_for(timeout=WAIT)
    assert panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").count() == 0
    assert panel.locator(f"button[aria-label='{en('chatExport.saveAnswerAsNote')}']").count() == 0

    save_requests = []
    app.page.on("request", lambda req: save_requests.append(req.url) if req.url.endswith("/save") else None)
    result = app.page.evaluate(
        """async () => {
            const root = document.querySelector('#app');
            const state = root._vnode.component.setupState;
            const chat = await state.openChatAsNote();
            const answer = await state.openAnswerAsNote(1);
            return { chat, answer };
        }"""
    )
    assert result["chat"] is False
    assert result["answer"] is False
    app.page.wait_for_timeout(300)
    assert app.page.locator(PANEL).count() == 0
    assert save_requests == []
    app.page.evaluate("() => sessionStorage.removeItem('speakr_incognito_recording')")
    app.check("incognito chat export hidden")


def test_dialog_accessibility_focus_and_escape(app):
    _basic_chat(app)
    panel = app.page.locator(".floating-chat-panel")
    opener = panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']")
    opener.click()
    dialog = app.page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)

    assert dialog.get_attribute("role") == "dialog"
    assert dialog.get_attribute("aria-modal") == "true"
    title_id = dialog.get_attribute("aria-labelledby")
    assert title_id and app.page.locator(f"#{title_id}").inner_text().startswith(en("chatExport.dialogTitleChat"))
    assert dialog.evaluate("el => el.contains(document.activeElement)")
    # Focus stays inside the modal with Tab and Shift+Tab.
    app.page.keyboard.press("Shift+Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)")
    for _ in range(8):
        app.page.keyboard.press("Tab")
        assert dialog.evaluate("el => el.contains(document.activeElement)")

    # Escape closes it and puts focus back on the button that opened it.
    app.page.keyboard.press("Escape")
    dialog.wait_for(state="detached", timeout=WAIT)
    app.page.wait_for_function(
        "(label) => document.activeElement && document.activeElement.getAttribute('aria-label') === label",
        arg=en("chatExport.saveChatAsNote"),
        timeout=WAIT,
    )
    app.check("note export dialog accessibility")


def test_unavailable_target_drops_thread_and_selects_neighbour(app):
    _basic_chat(app, answer="Answer before it disappears.")
    panel = app.page.locator(".floating-chat-panel")
    rid = app.ids[TITLE]
    has_chat = """(id) => {
        const state = document.querySelector('#app')._vnode.component.setupState;
        return state.chatThreads.hasChat(id);
    }"""
    assert app.page.evaluate(has_chat, rid) is True
    path = f"/api/recordings/{rid}"
    app.problems.expect(404, path)
    app.page.route(
        f"{BASE}{path}",
        lambda route: route.fulfill(status=404, content_type="application/json",
                                    body=json.dumps({"error": "not found"})),
    )
    panel.locator(f"button[aria-label='{en('chatExport.saveChatAsNote')}']").click()
    dialog = app.page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    error = dialog.locator(".banner--danger")
    error.wait_for(state="visible", timeout=WAIT)
    assert en("chatExport.recordingUnavailable") in error.inner_text()
    assert dialog.locator("[data-note-save]").count() == 0
    app.page.unroute(f"{BASE}{path}")

    assert app.page.evaluate(has_chat, rid) is False
    selected = app.page.evaluate(
        "() => document.querySelector('#app')._vnode.component.setupState.selectedRecording?.id"
    )
    assert selected is not None and int(selected) != rid
    assert rid not in app.row_ids()
    _cancel_dialog(dialog)
    app.check("unavailable note export target")


def test_phone_chat_action_row_and_full_sheet(phone_app):
    app = phone_app
    _save(app, TITLE, notes="Phone existing note.")
    _chat_route(app.page, _answer("Phone answer."))
    root, selector = _open_chat(app.page, phone=True)
    _ask(app.page, root, selector, "Phone question?", 1)
    page = app.page

    actions = page.locator('[data-phone-acts="chat"]')
    actions.wait_for(state="visible", timeout=WAIT)
    note_button = actions.locator('[data-phone-note="chat"]')
    assert note_button.is_visible()
    assert note_button.get_attribute("aria-label") == en("chatExport.saveChatAsNote")
    buttons = actions.locator("button")
    sizes = buttons.evaluate_all(
        "els => els.map((el) => { const r = el.getBoundingClientRect(); return [r.width, r.height, r.top]; })"
    )
    assert len(sizes) == 3
    clear = actions.locator("[data-phone-clear-chat]")
    assert clear.inner_text().strip() == en("tooltips.clearChat")
    assert all(width >= 44 and height >= 44 for width, height, _ in sizes), sizes
    assert max(top for *_, top in sizes) - min(top for *_, top in sizes) < 2, f"the action row wrapped: {sizes}"
    overflow = page.evaluate("() => { const el = document.querySelector('[data-phone-acts=\"chat\"]'); return [el.scrollWidth, el.clientWidth]; }")
    assert overflow[0] <= overflow[1] + 1, f"the chat action row overflows: {overflow}"

    answer_button = root.locator(f"button[aria-label='{en('chatExport.saveAnswerAsNote')}']")
    assert answer_button.is_visible()
    assert answer_button.bounding_box()["width"] >= 44 and answer_button.bounding_box()["height"] >= 44

    note_button.click()
    dialog = page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)
    page.wait_for_function(
        "(selector) => { const el = document.querySelector(selector); return el && el.getAnimations().every((a) => a.playState === 'finished'); }",
        arg=PANEL,
        timeout=WAIT,
    )
    sheet = dialog.bounding_box()
    viewport = page.viewport_size
    assert sheet["width"] >= viewport["width"] - 1 and sheet["height"] >= viewport["height"] - 1, sheet
    assert "Phone existing note." in _preview(dialog)
    radio_heights = dialog.locator(".seg__item").evaluate_all("els => els.map((el) => el.getBoundingClientRect().height)")
    assert radio_heights and all(height >= 44 for height in radio_heights), radio_heights
    save_button = dialog.locator("[data-note-save]")
    save_box = save_button.bounding_box()
    assert save_box["y"] + save_box["height"] <= viewport["height"] + 1
    assert save_box["width"] >= 44 and save_box["height"] >= 44

    preview = _preview(dialog)
    _save_dialog(page, dialog)
    assert app.record(TITLE)["notes"] == preview

    # The narrowest phone layout keeps the action row on one line and the
    # dialog as a full sheet with its footer inside the viewport.
    page.set_viewport_size({"width": 320, "height": 568})
    page.wait_for_timeout(200)
    actions = page.locator('[data-phone-acts="chat"]')
    actions.wait_for(state="visible", timeout=WAIT)
    narrow_sizes = actions.locator("button").evaluate_all(
        "els => els.map((el) => { const r = el.getBoundingClientRect(); return [r.width, r.height, r.top]; })"
    )
    assert len(narrow_sizes) == 3
    assert all(width >= 44 and height >= 44 for width, height, _ in narrow_sizes), narrow_sizes
    assert max(top for *_, top in narrow_sizes) - min(top for *_, top in narrow_sizes) < 2, (
        f"the 320px action row wrapped: {narrow_sizes}")
    narrow_overflow = page.evaluate(
        "() => { const el = document.querySelector('[data-phone-acts=\"chat\"]');"
        " return [el.scrollWidth, el.clientWidth]; }"
    )
    assert narrow_overflow[0] <= narrow_overflow[1] + 1, (
        f"the 320px action row overflows: {narrow_overflow}")

    actions.locator('[data-phone-note="chat"]').click()
    dialog = page.locator(PANEL)
    dialog.wait_for(state="visible", timeout=WAIT)
    dialog.locator(PREVIEW).wait_for(state="visible", timeout=WAIT)
    page.wait_for_function(
        "(selector) => { const el = document.querySelector(selector);"
        " return el && el.getAnimations().every((a) => a.playState === 'finished'); }",
        arg=PANEL,
        timeout=WAIT,
    )
    narrow_sheet = dialog.bounding_box()
    assert narrow_sheet["width"] >= 320 - 1 and narrow_sheet["height"] >= 568 - 1, narrow_sheet
    narrow_footer = dialog.locator("[data-note-save]").bounding_box()
    assert narrow_footer["y"] + narrow_footer["height"] <= 568 + 1, narrow_footer
    assert narrow_footer["width"] >= 44 and narrow_footer["height"] >= 44
    page_overflow = page.evaluate(
        "() => [document.documentElement.scrollWidth, window.innerWidth]"
    )
    assert page_overflow[0] <= page_overflow[1] + 1, f"the 320px page overflows: {page_overflow}"
    _cancel_dialog(dialog)
    app.check("phone chat note export")


def test_public_link_with_notes_is_named_in_the_dialog(app):
    """A link shows the notes unless Share notes is off for it."""
    _save(app, TITLE, notes="Agenda.")
    _basic_chat(app)
    panel = app.page.locator(".floating-chat-panel")
    rid = app.ids[TITLE]
    headers = {"X-CSRFToken": app.csrf(), "Content-Type": "application/json",
               "X-Forwarded-Proto": "https", "Referer": BASE.replace("http:", "https:") + "/"}
    created = app.page.request.post(f"{BASE}/api/recording/{rid}/share", headers=headers, data="{}")
    assert created.ok, created.text()
    share = created.json()["share"]
    try:
        dialog = _open_dialog(app.page, panel)
        assert dialog.locator("[data-note-public]").inner_text().strip() == en("chatExport.notesArePublic")
        app.shot("save as note with a public link")
        _cancel_dialog(dialog)
        changed = app.page.request.put(f"{BASE}/api/share/{share['id']}", data=json.dumps({"share_notes": False}),
                                       headers={"X-CSRFToken": app.csrf(), "Content-Type": "application/json"})
        assert changed.ok, changed.text()
        dialog = _open_dialog(app.page, panel)
        assert dialog.locator("[data-note-public]").count() == 0
        _cancel_dialog(dialog)
    finally:
        _delete(app, f"/api/share/{share['id']}")
    app.check("public link warning")


def test_a_link_in_the_preview_does_not_leave_the_dialog(app):
    _basic_chat(app, answer="See [Budget review](/recordings/987654).")
    dialog = _open_dialog(app.page, app.page.locator(".floating-chat-panel"))
    url = app.page.url
    dialog.locator(f"{PREVIEW} a").first.click()
    app.page.wait_for_timeout(300)
    assert app.page.url == url and dialog.is_visible()
    _cancel_dialog(dialog)


@pytest.mark.parametrize("state, stays", [("floating", 0), ("dock-right", 0), ("dock-full", 0), ("dock-left", 1)])
def test_open_notes_shows_the_notes(app, state, stays):
    _save(app, TITLE, notes="")
    _basic_chat(app)
    app.page.evaluate("state => { document.querySelector('#app')._vnode.component.setupState.chatPanelState = state; }", state)
    chat = app.page.locator(".floating-chat-panel")
    _save_dialog(app.page, _open_dialog(app.page, chat))
    app.page.locator("#toastContainer .toast__action", has_text=en("chatExport.openNotes")).click()
    app.page.wait_for_timeout(400)
    assert chat.count() == stays
    # A click on the notes meets the notes, not a window over them
    app.page.locator("#rightMainColumn h2", has_text="Ambrose chat").first.click(timeout=WAIT)


def test_open_notes_keeps_a_window_opened_since_the_save(app):
    _save(app, TITLE, notes="")
    _basic_chat(app)
    _save_dialog(app.page, _open_dialog(app.page, app.page.locator(".floating-chat-panel")))
    app.page.evaluate("() => document.querySelector('#app')._vnode.component.setupState.openTextEditorModal()")
    text = app.page.locator("[data-shortcut-scope='editor'] textarea").first
    text.wait_for(timeout=WAIT)
    text.fill("An edit that is not saved yet")
    app.page.locator("#toastContainer .toast__action", has_text=en("chatExport.openNotes")).click()
    app.page.wait_for_timeout(300)
    assert text.input_value() == "An edit that is not saved yet"


@pytest.mark.parametrize("size", [(1280, 800), (1366, 768)])
def test_the_preview_is_readable_on_a_laptop(app, size):
    _chat_route(app.page, _answer("A line of the answer.\n\n" * 40), _answer("Second answer."))
    root, selector = _open_chat(app.page)
    _ask(app.page, root, selector, "Is it the follow-up, e.g. for team-A (Q3)?", 1)
    _ask(app.page, root, selector, "And then?", 2)
    app.page.set_viewport_size({"width": size[0], "height": size[1]})
    app.page.locator(".floating-chat-panel .assistant-answer-actions").first.locator(
        f"button[aria-label='{en('chatExport.saveAnswerAsNote')}']").click()
    dialog = app.page.locator(PANEL)
    dialog.locator(PREVIEW).wait_for(timeout=WAIT)
    assert dialog.locator(PREVIEW).bounding_box()["height"] >= 250
    # Only the preview scrolls, not the dialog around it
    assert dialog.locator(".ne-body").evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    # Plain punctuation is not escaped, so the notes are found by the search
    assert "> Is it the follow-up, e.g. for team-A (Q3)?" in _preview(dialog)
    app.shot(f"save as note {size[0]}")
    _cancel_dialog(dialog)
