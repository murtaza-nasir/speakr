"""Browser test of the files of a recording (recording attachments).

The files are a fold of the Notes tab, headed "Files" and docked at the bottom
edge of the pane (or at the top edge). What is checked, on the seeded meeting
of the admin and with a second account the recording is shared with:

- attachments are off until an administrator turns them on, and while they
  are off the recording page and the account page have no file control;
- an owner without files has no Files fold, only the "Attach files" button
  in the row of buttons of the Notes tab, beside Copy, Download and Edit,
  which stay in the bar and are not folded into the More menu;
- the fold is closed until it is opened, and the browser keeps whether it is
  open; its title row has the number of files and, for the owner, the add
  button; a file is downloaded by its name;
- the fold is at the same place of the pane whatever the length of the notes:
  at the bottom edge, or at the top edge when the account asks for that under
  Account, Preferences; opened, it takes its height from the notes, which
  scroll on their own, and a long list scrolls inside the fold;
- the fold stays docked while the notes are edited;
- a person the recording is shared with sees the list with downloads only,
  and nothing while the recording has no files;
- a public link shows the files in its Notes tab, open, only when the link
  includes them; a link with files and without notes has a "Files" tab;
- on a phone the first file is attached from the row of buttons of the notes,
  the fold is docked under the notes, and a file is removed after the
  confirmation dialog.

    SPEAKR_BROWSER_SMOKE=1 python -m pytest tests/e2e/test_attachments_ui.py -v --noconftest

With SPEAKR_E2E_SHOTS=<dir> the states are saved as screenshots.
"""

import json
import os
import secrets
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="set SPEAKR_BROWSER_SMOKE=1 with Speakr running")
playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
ADMIN = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)

DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 375, "height": 812}
WAIT = 30000
NOTES = "### Follow-up\n\n- Review the budget slides\n- Confirm the timeline with the team"
LONG_NOTES = NOTES + "\n\n" + "\n\n".join(f"Paragraph {n}: the figures are reviewed again after the fees are confirmed." for n in range(1, 61))
HTTPS = {"X-Forwarded-Proto": "https", "Referer": BASE.replace("http://", "https://") + "/"}
SECTION = "[data-recording-files]:visible"
ATTACH = "[data-attach-files]:visible"
PDF = {"name": "Budget review.pdf", "mimeType": "application/pdf", "buffer": b"slides" * 1024}
AGENDA = {"name": "会议日程.txt", "mimeType": "text/plain", "buffer": b"agenda"}
MORE = [{"name": f"appendix-{n}.csv", "mimeType": "text/csv", "buffer": b"a,b\n" * n} for n in (1, 2, 3)]
MANY = [{"name": f"table-{n:02}.csv", "mimeType": "text/csv", "buffer": b"a,b\n"} for n in range(1, 16)]

NOTE_BUTTONS = [en("buttons.copyNotes"), en("buttons.downloadNotes"), en("buttons.editNotes")]

# The right pane's bar of tabs: its tabs, and the buttons of the open tab that are on the bar and not behind More
BAR = """() => {
    const bar = [...document.querySelectorAll('#mainContentColumns .tabs-bar')][1];
    const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
    const box = bar.getBoundingClientRect();
    const actions = bar.querySelector('.tabs-bar__actions');
    const buttons = [...actions.querySelectorAll('.tabs-bar__inline > button')].filter(shown);
    return {
        tabs: [...bar.querySelectorAll('.tab')].map((t) => t.querySelector('span').textContent.trim()),
        buttons: buttons.map((b) => b.getAttribute('aria-label') || b.title),
        width: Math.round(box.width),
        inside: buttons.every((b) => { const r = b.getBoundingClientRect(); return r.left >= box.left - 1 && r.right <= box.right + 1; }),
        more: [...bar.querySelectorAll('.tabs-bar__more')].filter(shown).length,
        files: bar.querySelector('[data-tab-files]')?.textContent.trim() ?? null,
    };
}"""

# The docked fold of the files and the region of the notes beside it. The pane
# is their parent: the Notes pane on a desktop, the recording between the top
# bar and the player on a phone.
DOCK = """() => {
    const dock = [...document.querySelectorAll('[data-recording-files]')].find((el) => el.getClientRects().length);
    if (!dock) return null;
    const main = [...dock.parentElement.children].find((el) => el.matches('.pane-split__main, .ph-scroll'));
    const body = dock.querySelector('.pane-dock__body');
    // The box of an element with its margins: a theme may draw the notes and the fold as cards with a gap around them
    const outer = (el) => {
        const r = el.getBoundingClientRect(), c = getComputedStyle(el);
        const top = r.top - parseFloat(c.marginTop), bottom = r.bottom + parseFloat(c.marginBottom);
        return { top, bottom, height: bottom - top };
    };
    const d = outer(dock), m = outer(main);
    const px = (n) => Math.round(n * 10) / 10;
    // The pane on a desktop; on a phone the notes and the fold share the space between the top bar and the player
    const split = dock.parentElement.matches('.pane-split') ? dock.parentElement.getBoundingClientRect() : null;
    const edges = split ? [split.top, split.bottom] : [Math.min(d.top, m.top), Math.max(d.bottom, m.bottom)];
    return {
        place: dock.dataset.recordingFiles, open: dock.open, shown: body.checkVisibility(),
        top: px(d.top), bottom: px(d.bottom), height: px(d.height),
        paneTop: px(edges[0]), paneBottom: px(edges[1]),
        mainTop: px(m.top), mainBottom: px(m.bottom), mainHeight: px(m.height),
        mainScrolls: main.scrollHeight > main.clientHeight + 1, mainScrollTop: Math.round(main.scrollTop),
        bodyHeight: px(body.getBoundingClientRect().height), bodyScrolls: body.scrollHeight > body.clientHeight + 1,
        pageScroll: Math.round(document.scrollingElement.scrollHeight - innerHeight),
        stored: localStorage.getItem('filesExpanded'),
        text: main.textContent.includes('Review the budget slides'),
    };
}"""


def near(a, b, slack=1.0):
    return abs(a - b) <= slack


def docked(state, place="below"):
    """The fold is at its edge of the pane, the notes fill the rest, and the page does not scroll."""
    assert state and state["place"] == place, state
    if place == "below":
        assert near(state["bottom"], state["paneBottom"]) and near(state["mainBottom"], state["top"]), f"the fold is not at the bottom edge: {state}"
        assert near(state["mainTop"], state["paneTop"]), state
    else:
        assert near(state["top"], state["paneTop"]) and near(state["mainTop"], state["bottom"]), f"the fold is not at the top edge: {state}"
        assert near(state["mainBottom"], state["paneBottom"]), state
    assert state["pageScroll"] <= 0, f"the page scrolls: {state}"


class Session:
    """One signed-in account in a browser context of its own."""

    def __init__(self, browser, email, password, viewport=DESKTOP):
        self.phone = viewport["width"] < 768
        self.context = browser.new_context(viewport=viewport, locale="en-US", is_mobile=self.phone, has_touch=self.phone)
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, email, password)
        self.problems.reset()

    def api(self, method, path, data=None, headers=None, multipart=None, check=True):
        token = self.page.locator('meta[name="csrf-token"]').first.get_attribute("content")
        response = self.page.request.fetch(f"{BASE}{path}", method=method, headers={"X-CSRFToken": token, **(headers or {})},
                                           data=data, multipart=multipart)
        if check:
            assert response.status < 400, f"{method} {path}: HTTP {response.status} {response.text()[:200]}"
        return response

    def open(self, recording_id, tab="notes"):
        """Open the recording and show a tab of the right pane (of the bottom bar on a phone)."""
        page = self.page
        page.goto("about:blank")
        self.problems.reset()
        page.goto(f"{BASE}/recordings/{recording_id}")
        if self.phone:
            page.locator('[data-phone-bar="recording"]').wait_for(state="visible", timeout=60000)
            page.wait_for_function("() => document.querySelector('[data-phone-detail]')?.dataset.phoneRecord === 'full'", timeout=120000)
            page.locator(f'[data-phone-tab="{tab}"]').click()
            page.locator(f'[data-phone-pane="{tab}"]').wait_for(state="visible", timeout=WAIT)
        else:
            page.locator("[data-tv-list]").first.wait_for(state="attached", timeout=60000)
            label = en("notes.title") if tab == "notes" else en("summary.title")
            page.locator("#rightMainColumn .tabs-bar .tab", has_text=label).first.click()
        self.rendered()

    def rendered(self):
        self.page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 80))))")

    def check(self, label):
        check_common(self.page, self.problems, label)
        assert self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{label}: the page scrolls sideways"

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(300)
            self.page.screenshot(path=os.path.join(SHOTS, f"files-{name}.png"), animations="disabled")

    def set_files_position(self, value):
        """Choose the place of the files under Account, Preferences, and save."""
        page = self.page
        page.goto(f"{BASE}/account")
        page.locator('button:has([data-i18n="accountTabs.preferences"]), a:has([data-i18n="accountTabs.preferences"])').first.click()
        radio = page.locator(f'input[name="files_position"][value="{value}"]')
        radio.wait_for(state="visible", timeout=WAIT)
        radio.scroll_into_view_if_needed()
        radio.check()
        with page.expect_response(lambda r: r.url.rstrip("/").endswith("/account") and r.request.method == "POST", timeout=WAIT) as saved:
            page.locator('button[type="submit"][form="preferencesForm"]').click()
        assert saved.value.status < 400, f"the preferences were not saved: HTTP {saved.value.status}"
        page.wait_for_load_state("load")

    def dock(self):
        self.rendered()
        return self.page.evaluate(DOCK)

    def fold(self, open_):
        """Open or close the fold of the files with its title row."""
        section = self.page.locator(SECTION)
        if section.evaluate("(el) => el.open") != open_:
            section.locator("summary").click()
            self.page.wait_for_function("(want) => localStorage.getItem('filesExpanded') === want", arg="true" if open_ else "false")
        self.rendered()
        return section

    def close(self):
        self.context.close()


class World:
    def __init__(self, browser):
        self.browser = browser
        self.admin = Session(browser, ADMIN, PASSWORD)
        self.viewer = None
        self.user = None
        self.rid = None
        self.shares = []

    def setting(self, key, value):
        self.admin.api("POST", "/admin/settings", {"key": key, "value": value})

    def detail(self):
        return self.admin.api("GET", f"/api/recordings/{self.rid}").json()

    def attach(self, *files):
        for file in files:
            self.admin.api("POST", f"/api/recordings/{self.rid}/attachments", multipart={"file": file})

    def clear_files(self):
        for item in self.detail().get("attachments", []):
            self.admin.api("DELETE", f"/api/recordings/{self.rid}/attachments/{item['id']}")

    def link(self, notes=True, files=True):
        """A new public link of the recording; returns its path."""
        response = self.admin.api("POST", f"/api/recording/{self.rid}/share", headers={**HTTPS, "Content-Type": "application/json"},
                                  data=json.dumps({"share_summary": True, "share_notes": notes, "share_attachments": files, "force_new": True}),
                                  check=False)
        if response.status == 403 and "public_attachments_disabled" not in response.text():
            precondition_unmet(f"public links cannot be made on this instance: {response.text()[:200]}")
        assert response.ok, f"could not share: HTTP {response.status} {response.text()[:200]}"
        body = response.json()
        self.shares.append(body["share"]["id"])
        return "/share/" + body["share_url"].rsplit("/share/", 1)[1]

    def visitor(self, viewport=DESKTOP):
        """A page that is not signed in."""
        phone = viewport["width"] < 768
        context = self.browser.new_context(viewport=viewport, locale="en-US", is_mobile=phone, has_touch=phone)
        page = context.new_page()
        return context, page, PageProblems(page, BASE)


@pytest.fixture(scope="module")
def world():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        w = World(browser)
        admin = w.admin
        admin.page.goto(f"{BASE}/admin")
        listing = admin.api("GET", "/api/recordings?per_page=50", check=False)
        ids = {r["title"]: r["id"] for r in (listing.json().get("recordings", []) if listing.ok else [])}
        if TITLES[1] not in ids:
            admin.close()
            browser.close()
            precondition_unmet("the seeded meeting is missing (tests/e2e/seed_recordings.py)")
        w.rid = ids[TITLES[1]]
        notes_before = w.detail().get("notes") or ""
        try:
            w.setting("enable_attachments", True)
            w.setting("enable_internal_sharing", True)
            w.clear_files()
            admin.api("POST", "/save", {"id": w.rid, "notes": NOTES})
            name = f"files{secrets.token_hex(3)}"
            w.user = {"username": name, "email": f"{name}@example.com", "password": secrets.token_urlsafe(16) + "!Aa1"}
            created = admin.api("POST", "/admin/users", w.user)
            w.user["id"] = created.json()["id"]
            admin.api("POST", f"/api/recordings/{w.rid}/share-internal", {"user_id": w.user["id"], "can_edit": False, "can_reshare": False})
            w.viewer = Session(browser, w.user["email"], w.user["password"])
            yield w
        finally:
            admin.page.goto(f"{BASE}/admin")
            w.setting("enable_attachments", True)
            w.clear_files()
            for share_id in w.shares:
                admin.api("DELETE", f"/api/share/{share_id}", check=False)
            admin.api("POST", "/save", {"id": w.rid, "notes": notes_before}, check=False)
            if w.user and w.user.get("id"):
                admin.api("DELETE", f"/admin/users/{w.user['id']}", check=False)
            # An empty value lets the .env value apply again
            for key in ("enable_attachments", "allow_public_attachments", "enable_internal_sharing", "max_attachments_per_recording"):
                admin.api("POST", "/admin/settings", {"key": key, "value": ""}, check=False)
            admin.api("POST", "/account", check=False,
                      multipart={"preferences_form": "1", "ui_language": "en", "files_position": "default", "stats_position": "default"})
            if w.viewer:
                w.viewer.close()
            admin.close()
            browser.close()


def expect(target):
    return playwright_api.expect(target)


def rows(scope):
    return scope.locator(".file-row")


def heading(section):
    """The words of the title row of the fold: the title and the number of files."""
    return section.locator("summary > span").evaluate_all("(els) => els.map((el) => el.textContent.trim())")


def same_place(world, session, place):
    """The fold is at the same edge of the pane with no notes, short notes and long notes."""
    states = {}
    for name, text in (("none", ""), ("short", NOTES), ("long", LONG_NOTES)):
        world.admin.api("POST", "/save", {"id": world.rid, "notes": text})
        session.open(world.rid)
        states[name] = session.dock()
        docked(states[name], place)
    edges = {(s["top"], s["bottom"], s["paneTop"], s["paneBottom"]) for s in states.values()}
    assert len(edges) == 1, f"the fold moves with the length of the notes: {states}"
    assert not states["none"]["mainScrolls"] and not states["short"]["mainScrolls"] and states["long"]["mainScrolls"], states
    return states


# --- off until an administrator turns them on ----------------------------------

def test_without_the_setting_the_recording_has_no_file_control(world):
    admin = world.admin
    # An empty value removes the saved row: the default of a new installation applies
    world.setting("enable_attachments", "")
    try:
        assert admin.api("GET", "/api/config").json()["enable_attachments"] is False, "attachments are on by default"
        assert "attachments" not in world.detail()
        admin.open(world.rid)
        page = admin.page
        bar = page.evaluate(BAR)
        assert bar["tabs"] == [en("summary.title"), en("notes.title")]
        assert bar["buttons"] == NOTE_BUTTONS, bar
        assert bar["files"] is None
        for selector in ("[data-recording-files]", "[data-attach-files]", "[data-attachment-input]", "[data-tab-files]"):
            assert page.locator(selector).count() == 0, f"{selector} is on the page while attachments are off"
        assert en("attachments.title") not in page.locator("#rightMainColumn").inner_text()
        admin.shot("off-desktop")
        admin.check("attachments off")

        # The account page offers no place for files that cannot exist
        page.goto(f"{BASE}/account")
        assert page.locator('input[name="files_position"]').count() == 0
        assert page.locator("#prefShowSpeakerStats").count() == 1

        phone = Session(world.browser, ADMIN, PASSWORD, PHONE)
        try:
            phone.open(world.rid)
            for selector in ("[data-recording-files]", "[data-attach-files]", "[data-attachment-input]", "[data-tab-files]"):
                assert phone.page.locator(selector).count() == 0, f"{selector} is on the phone page while attachments are off"
            phone.shot("off-phone")
            phone.check("attachments off, phone")
        finally:
            phone.close()
    finally:
        world.setting("enable_attachments", True)


# --- the owner -----------------------------------------------------------------

def test_an_owner_without_files_has_one_button_and_no_section(world):
    admin, viewer = world.admin, world.viewer
    world.clear_files()
    admin.open(world.rid)
    page = admin.page
    assert page.locator("[data-recording-files]").count() == 0, "a Files fold is drawn for a recording without files"
    bar = page.evaluate(BAR)
    # Copy, Download and Edit stay on the bar at the default width, with the paperclip beside them
    assert bar["buttons"] == NOTE_BUTTONS + [en("attachments.add")], bar
    assert bar["inside"] and bar["more"] == 0, bar
    assert bar["files"] is None
    button = page.locator(f"#rightMainColumn .tabs-bar {ATTACH}")
    assert button.count() == 1
    assert en("attachments.add") in button.get_attribute("title")
    assert button.locator("i.fa-paperclip").count() == 1
    admin.shot("owner-none-desktop")
    admin.check("owner without files")

    # A person the recording is shared with has nothing about files to see
    viewer.open(world.rid)
    for selector in ("[data-recording-files]", "[data-attach-files]", "[data-attachment-input]", "[data-tab-files]"):
        assert viewer.page.locator(selector).count() == 0, f"{selector} is shown to a viewer of a recording without files"
    viewer.check("viewer without files")

    # The first files are attached with the paperclip
    with page.expect_file_chooser() as picker:
        button.click()
    with page.expect_response(lambda r: r.url.endswith(f"/api/recordings/{world.rid}/attachments") and r.status == 201):
        picker.value.set_files([PDF, AGENDA])
    section = page.locator(SECTION)
    expect(rows(section)).to_have_count(2)
    assert section.get_attribute("data-recording-files") == "below"
    assert heading(section) == [en("attachments.title"), "2"]
    # The fold is docked under the notes, closed in a browser that has not opened it
    state = admin.dock()
    docked(state)
    assert state["open"] is False and state["shown"] is False and state["stored"] is None and state["text"], state
    # Now the files are added from the title row of the fold: the paperclip has left the bar
    bar = page.evaluate(BAR)
    assert bar["buttons"] == NOTE_BUTTONS, bar
    assert bar["inside"] and bar["more"] == 0, bar
    assert section.locator(ATTACH).count() == 1 and page.locator(ATTACH).count() == 1
    # The add button of a closed fold opens the file picker and leaves the fold closed
    with page.expect_file_chooser():
        section.locator(ATTACH).click()
    assert admin.dock()["open"] is False, "the add button opened the fold"
    admin.fold(True)
    assert admin.dock()["shown"] is True
    # Each row: the name, the size, a download and, for the owner, a remove button
    first, second = rows(section).nth(0), rows(section).nth(1)
    assert first.locator(".file-row__name").inner_text() == "Budget review.pdf"
    assert first.locator(".file-row__name").get_attribute("title") == "Budget review.pdf"
    assert first.locator(".file-row__size").inner_text() == "6 KB"
    assert first.locator("i.fa-file-pdf").count() == 1
    assert second.locator(".file-row__size").inner_text() == "6 B"
    assert section.get_by_role("button", name=f"{en('common.delete')} 会议日程.txt").count() == 1
    # The recording is shared with the viewer, who can download them: the heading says so
    assert section.locator("[data-files-shared]").get_attribute("title") == en("attachments.sharedAccess")
    with page.expect_download() as result:
        section.get_by_role("link", name=f"{en('common.download')} 会议日程.txt").click()
    assert result.value.suggested_filename == "会议日程.txt"
    with open(result.value.path(), "rb") as handle:
        assert handle.read() == b"agenda"
    admin.shot("owner-two-desktop")
    admin.check("owner with two files")


def test_the_fold_stays_docked_while_the_notes_are_edited(world):
    admin = world.admin
    if len(world.detail()["attachments"]) < 1:
        world.attach(PDF)
    admin.api("POST", "/save", {"id": world.rid, "notes": NOTES})
    admin.open(world.rid)
    page = admin.page
    section = page.locator(SECTION)
    expect(section).to_have_count(1)
    admin.fold(False)
    # A click on the title row is not a click on the notes: the fold opens and the editor stays closed
    section.locator("summary").click()
    admin.rendered()
    assert page.locator("#rightMainColumn .CodeMirror").count() == 0, "a click on the Files heading opened the notes editor"
    assert admin.dock()["open"] is True
    admin.fold(False)
    reading = admin.dock()
    page.locator(f'#rightMainColumn .tabs-bar .tabs-bar__inline button[title="{en("buttons.editNotes")}"]:visible').click()
    page.locator("#rightMainColumn .CodeMirror").wait_for(state="visible", timeout=WAIT)
    # The fold keeps its place and its state, and the owner can still add a file
    expect(page.locator(SECTION)).to_have_count(1)
    editing = admin.dock()
    docked(editing)
    assert editing["open"] is False and (editing["top"], editing["bottom"]) == (reading["top"], reading["bottom"]), (reading, editing)
    assert page.locator(f"{SECTION} {ATTACH}").count() == 1
    admin.fold(True)
    opened = admin.dock()
    docked(opened)
    assert opened["shown"] and near(opened["bottom"], reading["bottom"]) and opened["mainHeight"] < editing["mainHeight"], opened
    assert page.locator("#rightMainColumn .CodeMirror").is_visible()
    admin.fold(False)
    page.locator("#rightMainColumn .tabs-bar__actions button", has_text=en("buttons.cancel")).click()
    expect(page.locator(SECTION)).to_have_count(1)
    docked(admin.dock())
    admin.check("notes edited")


def test_the_files_are_a_fold_that_the_browser_keeps_open_or_closed(world):
    admin = world.admin
    world.clear_files()
    world.attach(PDF, AGENDA, *MORE)
    admin.api("POST", "/save", {"id": world.rid, "notes": NOTES})
    admin.open(world.rid)
    page = admin.page
    section = admin.fold(False)
    # Closed: the title row with the number of files, no row of the list
    state = admin.dock()
    assert state["open"] is False and state["shown"] is False, state
    assert heading(section) == [en("attachments.title"), "5"]
    assert not rows(section).first.is_visible()
    assert page.locator("[data-files-more]").count() == 0, "the list is cut short behind a button"
    admin.shot("owner-five-closed-desktop")
    # Open: every file, in the order they were attached
    admin.fold(True)
    expect(rows(section)).to_have_count(5)
    assert all(row.is_visible() for row in rows(section).all())
    assert [r.locator(".file-row__name").inner_text() for r in rows(section).all()] == [
        "Budget review.pdf", "会议日程.txt", "appendix-1.csv", "appendix-2.csv", "appendix-3.csv"]
    assert admin.dock()["stored"] == "true"
    admin.shot("owner-five-open-desktop")
    # The browser keeps it open after a reload
    admin.open(world.rid)
    state = admin.dock()
    assert state["open"] is True and state["shown"] is True, state
    assert rows(page.locator(SECTION)).first.is_visible()
    # Closed again, it stays closed
    admin.fold(False)
    admin.open(world.rid)
    state = admin.dock()
    assert state["open"] is False and state["shown"] is False and state["stored"] == "false", state
    admin.check("fold of the files")


def test_the_fold_is_docked_whatever_the_length_of_the_notes(world):
    admin = world.admin
    world.clear_files()
    world.attach(PDF, AGENDA, *MORE)
    page = admin.page
    try:
        admin.open(world.rid)
        admin.fold(False)
        closed = same_place(world, admin, "below")["long"]
        admin.shot("docked-long-closed-desktop")

        # The long notes scroll on their own: the fold and the page stay where they are
        main = page.locator("#rightMainColumn .pane-split__main")
        main.evaluate("(el) => { el.scrollTop = 300; }")
        scrolled = admin.dock()
        assert scrolled["mainScrollTop"] == 300, scrolled
        assert (scrolled["top"], scrolled["bottom"]) == (closed["top"], closed["bottom"]), (closed, scrolled)
        docked(scrolled)

        # Opened, the fold grows up from the bottom edge and the notes give the height
        admin.fold(True)
        opened = admin.dock()
        docked(opened)
        grown = opened["height"] - closed["height"]
        assert opened["shown"] and grown > 100, opened
        assert near(opened["bottom"], closed["bottom"]), f"the bottom edge of the fold moved: {closed} {opened}"
        assert near(closed["mainHeight"] - opened["mainHeight"], grown), f"the notes did not give the height: {closed} {opened}"
        assert opened["mainScrolls"] and not opened["bodyScrolls"], opened
        admin.shot("docked-long-open-desktop")

        # Many files: the list scrolls inside the fold, which takes no more than half of the pane
        world.attach(*MANY)
        admin.open(world.rid)
        many = admin.dock()
        docked(many)
        pane = many["paneBottom"] - many["paneTop"]
        assert many["open"] and many["bodyScrolls"], many
        assert many["height"] <= pane * 0.55 and many["mainHeight"] >= pane * 0.45, f"the fold takes the pane: {many}"
        assert near(many["bottom"], closed["bottom"]), many
        last = rows(page.locator(SECTION)).last
        last.scroll_into_view_if_needed()
        assert last.is_visible() and admin.dock()["pageScroll"] <= 0
        admin.shot("docked-many-open-desktop")
        # With no notes the open fold is at the same place
        admin.api("POST", "/save", {"id": world.rid, "notes": ""})
        admin.open(world.rid)
        empty = admin.dock()
        docked(empty)
        assert (empty["top"], empty["bottom"]) == (many["top"], many["bottom"]), (many, empty)
        admin.check("docked fold")
    finally:
        admin.api("POST", "/save", {"id": world.rid, "notes": NOTES})
        for item in world.detail()["attachments"][5:]:
            admin.api("DELETE", f"/api/recordings/{world.rid}/attachments/{item['id']}")
        admin.open(world.rid)
        admin.fold(False)


def test_the_account_chooses_the_top_or_the_bottom_of_the_notes_tab(world):
    admin = world.admin
    if not world.detail()["attachments"]:
        world.attach(PDF, AGENDA)
    page = admin.page
    try:
        admin.set_files_position("above")
        assert page.locator('input[name="files_position"][value="above"]').is_checked()
        labels = page.locator("[data-files-position] label .font-medium").all_inner_texts()
        assert labels == [en("display.filesPositionBelow"), en("display.filesPositionAbove")], labels
        admin.open(world.rid)
        assert page.locator(SECTION).count() == 1
        admin.fold(False)
        # At the top edge, with no notes, short notes and long notes
        closed = same_place(world, admin, "above")["long"]
        assert closed["text"], closed
        bar = page.evaluate(BAR)
        assert bar["buttons"] == NOTE_BUTTONS and bar["more"] == 0, bar
        admin.shot("owner-above-desktop")
        # Opened, the fold grows down from the top edge and the notes give the height
        admin.fold(True)
        opened = admin.dock()
        docked(opened, "above")
        grown = opened["height"] - closed["height"]
        assert grown > 30 and near(opened["top"], closed["top"]), (closed, opened)
        assert near(closed["mainHeight"] - opened["mainHeight"], grown), (closed, opened)
        admin.fold(False)
        admin.check("files above")
        # The choice is the account's: the viewer keeps the default
        world.viewer.open(world.rid)
        assert world.viewer.page.locator(SECTION).get_attribute("data-recording-files") == "below"
    finally:
        admin.api("POST", "/save", {"id": world.rid, "notes": NOTES})
        admin.set_files_position("below")
    admin.open(world.rid)
    state = admin.dock()
    docked(state, "below")
    assert state["text"], state


# --- other people --------------------------------------------------------------

def test_a_viewer_downloads_and_changes_nothing(world):
    viewer = world.viewer
    world.clear_files()
    world.attach(PDF, AGENDA)
    viewer.open(world.rid)
    page = viewer.page
    section = page.locator(SECTION)
    expect(rows(section)).to_have_count(2)
    assert section.get_attribute("data-recording-files") == "below"
    # The same docked fold, closed until it is opened, with downloads only
    state = viewer.dock()
    docked(state)
    assert state["open"] is False and state["shown"] is False, state
    assert heading(section) == [en("attachments.title"), "2"]
    viewer.fold(True)
    assert section.locator("button").count() == 0, "a viewer has a button in the Files fold"
    assert page.locator("[data-attach-files]").count() == 0 and page.locator("[data-attachment-input]").count() == 0
    assert section.locator("[data-files-shared]").count() == 0
    with page.expect_download() as result:
        section.get_by_role("link", name=f"{en('common.download')} Budget review.pdf").click()
    assert result.value.suggested_filename == "Budget review.pdf"
    with open(result.value.path(), "rb") as handle:
        assert handle.read() == b"slides" * 1024
    viewer.shot("viewer-desktop")
    viewer.check("viewer with files")


def test_a_public_link_lists_the_files_only_when_it_includes_them(world):
    world.clear_files()
    world.attach(PDF, AGENDA)
    with_files = world.link(notes=True, files=True)
    without = world.link(notes=True, files=False)
    only_files = world.link(notes=False, files=True)
    neither = world.link(notes=False, files=False)
    for viewport, kind in ((DESKTOP, "desktop"), (PHONE, "phone")):
        context, page, problems = world.visitor(viewport)
        try:
            # Notes and files: the Notes tab, with the files below the notes
            page.goto(f"{BASE}{with_files}")
            tab = page.locator("[data-share-notes-tab]")
            assert tab.inner_text().strip() == en("notes.title")
            tab.click()
            section = page.locator(SECTION)
            expect(rows(section)).to_have_count(2)
            assert section.locator("button").count() == 0
            # A visitor does not have to open anything: the list is open under the notes
            layout = page.evaluate("""() => {
                const notes = document.querySelector('.notes-box').getBoundingClientRect();
                const fold = document.querySelector('[data-recording-files]');
                const files = fold.getBoundingClientRect();
                const rows = [...fold.querySelectorAll('.file-row')];
                return { below: files.top >= notes.bottom - 1, wide: document.documentElement.scrollWidth <= innerWidth,
                         open: fold.open, rows: rows.filter((row) => row.checkVisibility()).length,
                         inView: rows.every((row) => { const r = row.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }) };
            }""")
            assert layout == {"below": True, "wide": True, "open": True, "rows": 2, "inView": True}, layout
            assert "Follow-up" in page.locator(".notes-box").inner_text()
            with page.expect_download() as result:
                section.get_by_role("link", name=f"{en('common.download')} 会议日程.txt").click()
            with open(result.value.path(), "rb") as handle:
                assert handle.read() == b"agenda"
            if SHOTS:
                os.makedirs(SHOTS, exist_ok=True)
                page.screenshot(path=os.path.join(SHOTS, f"files-public-{kind}.png"), animations="disabled")
            check_common(page, problems, f"public link with files, {kind}")

            # Notes without files: the Notes tab as before attachments
            page.goto(f"{BASE}{without}")
            page.locator("[data-share-notes-tab]").click()
            assert page.locator("[data-recording-files]").count() == 0
            assert "Budget review.pdf" not in page.content() and "会议日程.txt" not in page.content()
            assert "Follow-up" in page.locator(".notes-box").inner_text()

            # Files without notes: the tab is named for what it holds
            page.goto(f"{BASE}{only_files}")
            tab = page.locator("[data-share-notes-tab]")
            assert tab.inner_text().strip() == en("attachments.title")
            tab.click()
            expect(rows(page.locator(SECTION))).to_have_count(2)
            assert all(row.is_visible() for row in rows(page.locator(SECTION)).all())
            assert page.locator(".notes-box").count() == 0 and "Follow-up" not in page.content()
            check_common(page, problems, f"public link with files only, {kind}")

            # Neither: no third tab
            page.goto(f"{BASE}{neither}")
            page.wait_for_load_state("load")
            assert page.locator("[data-share-notes-tab]").count() == 0
            assert page.locator("[data-recording-files]").count() == 0
        finally:
            context.close()

    # The administrator's switch for public links hides the files of a link that includes them
    world.setting("allow_public_attachments", False)
    context, page, problems = world.visitor()
    try:
        page.goto(f"{BASE}{with_files}")
        page.locator("[data-share-notes-tab]").click()
        assert page.locator("[data-recording-files]").count() == 0
        assert "Budget review.pdf" not in page.content()
        page.goto(f"{BASE}{only_files}")
        page.wait_for_load_state("load")
        assert page.locator("[data-share-notes-tab]").count() == 0
    finally:
        context.close()
        world.setting("allow_public_attachments", True)


def test_the_owner_includes_the_files_in_a_link_from_the_share_window(world):
    """The option of the share window, the mark in the Files heading, and the switch on the account page."""
    admin = world.admin
    world.clear_files()
    world.attach(PDF, AGENDA)
    for share_id in world.shares:
        admin.api("DELETE", f"/api/share/{share_id}", check=False)
    world.shares.clear()
    admin.open(world.rid)
    page = admin.page
    endpoint = f"{BASE}/api/recording/{world.rid}/share"

    # A link is made only over https, which a proxy reports this way
    def via_https(route):
        route.fulfill(response=route.fetch(headers={**route.request.headers, **HTTPS}))

    page.route(endpoint, via_https)
    context = None
    try:
        page.locator(f"button[title='{en('buttons.shareRecording')}']:visible").first.click()
        window = page.locator("[data-public-share-section]")
        toggle = window.locator("[data-share-attachments]")
        expect(toggle).not_to_be_checked()
        assert en("attachments.share") in window.inner_text()
        toggle.check()
        admin.shot("share-window")
        with page.expect_response(endpoint) as created:
            window.locator("[data-create-public-link]").click()
        assert created.value.ok, created.value.status
        link = created.value.json()["share"]
        world.shares.append(link["id"])
        url = f"{BASE}/api/share/{link['id']}"
        mark = page.locator(f"{SECTION} [data-files-shared]")
        expect(mark).to_have_count(1)
        assert mark.get_attribute("title") == en("attachments.sharedAccess")
        assert mark.is_visible(), "the mark is not in the title row of the fold"

        context, visitor, problems = world.visitor(PHONE)
        visitor.goto(f"{BASE}/share/{link['public_id']}")
        visitor.locator("[data-share-notes-tab]").click()
        expect(rows(visitor.locator(SECTION))).to_have_count(2)
        assert rows(visitor.locator(SECTION)).first.is_visible()

        account = page.context.new_page()
        account.goto(f"{BASE}/account")
        account.locator("#tab-shares").click()
        control = account.locator(f'[data-share-id="{link["id"]}"][data-share-prop="share_attachments"]')
        expect(control).to_be_checked()
        with account.expect_response(url) as updated:
            control.uncheck()
        assert updated.value.ok
        visitor.reload()
        visitor.locator("[data-share-notes-tab]").click()
        assert visitor.locator("[data-recording-files]").count() == 0
        assert "会议日程.txt" not in visitor.content()
        with account.expect_response(url) as updated:
            control.check()
        assert updated.value.ok
        with account.expect_response(url) as updated:
            account.locator(f'[data-share-id="{link["id"]}"][data-share-prop="share_notes"]').uncheck()
        assert updated.value.ok
        visitor.reload()
        tab = visitor.locator("[data-share-notes-tab]")
        assert tab.inner_text().strip() == en("attachments.title")
        tab.click()
        expect(rows(visitor.locator(SECTION))).to_have_count(2)
        assert visitor.locator(".notes-box").count() == 0 and "Follow-up" not in visitor.content()
        check_common(visitor, problems, "public link changed on the account page")
        account.close()
    finally:
        if context:
            context.close()
        page.unroute(endpoint, via_https)


# --- the phone -----------------------------------------------------------------

def test_files_on_a_phone(world):
    world.clear_files()
    phone = Session(world.browser, ADMIN, PASSWORD, PHONE)
    try:
        phone.open(world.rid)
        page = phone.page
        pane = page.locator('[data-phone-pane="notes"]')
        assert page.locator("[data-recording-files]").count() == 0
        assert page.locator('[data-phone-tab="notes"] [data-tab-files]').count() == 0
        button = pane.locator(ATTACH)
        assert button.count() == 1 and button.get_attribute("aria-label") == en("attachments.add")
        box = button.bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44, f"the paperclip is a small touch target: {box}"
        phone.shot("owner-none-phone")
        with page.expect_file_chooser() as picker:
            button.click()
        with page.expect_response(lambda r: r.url.endswith(f"/api/recordings/{world.rid}/attachments") and r.status == 201):
            picker.value.set_files([PDF, AGENDA])
        # The fold is docked under the scrolling area of the recording, over the player, and closed
        section = page.locator(SECTION)
        expect(rows(section)).to_have_count(2)
        assert section.get_attribute("data-recording-files") == "below"
        expect(page.locator('[data-phone-tab="notes"] [data-tab-files]')).to_have_text("2")
        assert page.locator(ATTACH).count() == 1 and section.locator(ATTACH).count() == 1
        closed = phone.dock()
        docked(closed)
        assert closed["open"] is False and closed["shown"] is False, closed
        player = page.locator("[data-phone-detail] > .pane-dock ~ *:visible").first.bounding_box()
        assert near(closed["bottom"], player["y"]), f"the fold is not over the player: {closed} {player}"
        box = section.locator(ATTACH).bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44, f"the add button is a small touch target: {box}"
        assert section.locator("summary").bounding_box()["height"] >= 44
        phone.shot("owner-two-closed-phone")
        # At the same place with long notes, which scroll on their own
        world.admin.api("POST", "/save", {"id": world.rid, "notes": LONG_NOTES})
        phone.open(world.rid)
        long = phone.dock()
        docked(long)
        assert (long["top"], long["bottom"]) == (closed["top"], closed["bottom"]) and long["mainScrolls"], (closed, long)
        phone.fold(True)
        opened = phone.dock()
        docked(opened)
        assert opened["shown"] and near(opened["bottom"], closed["bottom"]) and opened["mainHeight"] < long["mainHeight"], opened
        world.admin.api("POST", "/save", {"id": world.rid, "notes": NOTES})
        phone.open(world.rid)
        assert phone.dock()["open"] is True, "the fold did not stay open after a reload"
        heights = [r.bounding_box()["height"] for r in rows(section).all()]
        assert min(heights) >= 44, f"rows too low for a finger: {heights}"
        # Not on another tab
        page.locator('[data-phone-tab="summary"]').click()
        expect(page.locator(SECTION)).to_have_count(0)
        page.locator('[data-phone-tab="notes"]').click()
        expect(page.locator(SECTION)).to_have_count(1)
        phone.shot("owner-two-phone")
        phone.check("files on a phone")

        remove = section.get_by_role("button", name=f"{en('common.delete')} 会议日程.txt")
        remove.click()
        dialog = page.locator("[data-app-dialog]")
        assert "会议日程.txt" in dialog.inner_text()
        page.locator("[data-app-dialog-cancel]").click()
        expect(rows(section)).to_have_count(2)
        remove.click()
        page.locator("[data-app-dialog-confirm]").click()
        expect(rows(section)).to_have_count(1)
        expect(page.locator('[data-phone-tab="notes"] [data-tab-files]')).to_have_text("1")
        assert [a["filename"] for a in world.detail()["attachments"]] == ["Budget review.pdf"]
        # The last file removed: the fold goes and the paperclip is back in the row of buttons
        section.get_by_role("button", name=f"{en('common.delete')} Budget review.pdf").click()
        page.locator("[data-app-dialog-confirm]").click()
        expect(page.locator("[data-recording-files]")).to_have_count(0)
        expect(pane.locator(ATTACH)).to_have_count(1)
        phone.check("files removed on a phone")
    finally:
        phone.close()


def test_the_limit_of_files_closes_the_add_button(world):
    admin = world.admin
    world.clear_files()
    world.attach(PDF, AGENDA)
    world.setting("max_attachments_per_recording", 2)
    try:
        admin.open(world.rid)
        page = admin.page
        button = page.locator(f"{SECTION} {ATTACH}")
        expect(button).to_be_disabled()
        assert button.get_attribute("title") == en("attachments.full").replace("{{count}}", "2")
        # The server refuses a third file whatever the page does
        refused = admin.api("POST", f"/api/recordings/{world.rid}/attachments", multipart={"file": MORE[0]}, check=False)
        assert refused.status == 409 and refused.json()["code"] == "too_many_attachments"
        admin.problems.reset()
    finally:
        world.setting("max_attachments_per_recording", "")
    admin.open(world.rid)
    expect(admin.page.locator(f"{SECTION} {ATTACH}")).to_be_enabled()
