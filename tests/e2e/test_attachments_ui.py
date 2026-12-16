"""Browser test of the files of a recording (recording attachments).

The files are a section of the Notes tab, headed "Files". What is checked, on
the seeded meeting of the admin and with a second account the recording is
shared with:

- attachments are off until an administrator turns them on, and while they
  are off the recording page and the account page have no file control;
- an owner without files has no Files section, only the "Attach files" button
  in the row of buttons of the Notes tab, beside Copy, Download and Edit,
  which stay in the bar and are not folded into the More menu;
- attached files are listed below the notes, or above them when the account
  asks for that under Account, Preferences; a file is downloaded by its name;
- more than three files are folded behind "Show all N files";
- the section is not shown while the notes are edited;
- a person the recording is shared with sees the list with downloads only,
  and nothing while the recording has no files;
- a public link shows the files in its Notes tab only when the link includes
  them; a link with files and without notes has a "Files" tab;
- on a phone the first file is attached from the row of buttons of the notes,
  and a file is removed after the confirmation dialog.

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
HTTPS = {"X-Forwarded-Proto": "https", "Referer": BASE.replace("http://", "https://") + "/"}
SECTION = "[data-recording-files]:visible"
ATTACH = "[data-attach-files]:visible"
PDF = {"name": "Budget review.pdf", "mimeType": "application/pdf", "buffer": b"slides" * 1024}
AGENDA = {"name": "会议日程.txt", "mimeType": "text/plain", "buffer": b"agenda"}
MORE = [{"name": f"appendix-{n}.csv", "mimeType": "text/csv", "buffer": b"a,b\n" * n} for n in (1, 2, 3)]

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

# Where the Files section is, against the text of the notes (the element after or before it)
PLACE = """() => {
    const section = [...document.querySelectorAll('[data-recording-files]')].find((el) => el.getClientRects().length);
    if (!section) return null;
    const other = section.dataset.recordingFiles === 'above' ? section.nextElementSibling : section.previousElementSibling;
    const a = section.getBoundingClientRect(), b = other.getBoundingClientRect();
    return { place: section.dataset.recordingFiles, below: a.top >= b.bottom - 1, above: a.bottom <= b.top + 1,
             text: other.textContent.includes('Review the budget slides') };
}"""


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
            w.user = {"username": name, "email": f"{name}@example.com", "password": secrets.token_urlsafe(16)}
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
                      multipart={"preferences_form": "1", "ui_language": "en", "files_position": "default"})
            if w.viewer:
                w.viewer.close()
            admin.close()
            browser.close()


def expect(target):
    return playwright_api.expect(target)


def rows(scope):
    return scope.locator(".file-row")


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
    assert page.locator("[data-recording-files]").count() == 0, "a Files section is drawn for a recording without files"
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
    assert section.locator(".files__title").inner_text().split() == [en("attachments.title"), "2"]
    place = page.evaluate(PLACE)
    assert place == {"place": "below", "below": True, "above": False, "text": True}, place
    # Now the files are added from their section: the paperclip has left the bar
    bar = page.evaluate(BAR)
    assert bar["buttons"] == NOTE_BUTTONS, bar
    assert bar["inside"] and bar["more"] == 0, bar
    assert section.locator(ATTACH).count() == 1 and page.locator(ATTACH).count() == 1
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


def test_the_section_is_hidden_while_the_notes_are_edited(world):
    admin = world.admin
    if len(world.detail()["attachments"]) < 1:
        world.attach(PDF)
    admin.open(world.rid)
    page = admin.page
    section = page.locator(SECTION)
    expect(section).to_have_count(1)
    # A click in the section is not a click on the notes: the editor stays closed
    section.locator(".files__head").click()
    admin.rendered()
    assert page.locator("#rightMainColumn .CodeMirror").count() == 0, "a click on the Files heading opened the notes editor"
    page.locator(f'#rightMainColumn .tabs-bar .tabs-bar__inline button[title="{en("buttons.editNotes")}"]:visible').click()
    page.locator("#rightMainColumn .CodeMirror").wait_for(state="visible", timeout=WAIT)
    expect(page.locator(SECTION)).to_have_count(0)
    assert page.locator("[data-attach-files]:visible").count() == 0
    page.locator("#rightMainColumn .tabs-bar__actions button", has_text=en("buttons.cancel")).click()
    expect(page.locator(SECTION)).to_have_count(1)
    admin.check("notes edited")


def test_more_than_three_files_are_folded(world):
    admin = world.admin
    world.clear_files()
    world.attach(PDF, AGENDA, *MORE)
    admin.open(world.rid)
    page = admin.page
    section = page.locator(SECTION)
    expect(rows(section)).to_have_count(3)
    more = section.locator("[data-files-more]")
    assert more.inner_text().strip() == en("attachments.showAll").replace("{{count}}", "5")
    assert more.get_attribute("aria-expanded") == "false"
    assert section.locator(".files__title").inner_text().split() == [en("attachments.title"), "5"]
    assert [r.locator(".file-row__name").inner_text() for r in rows(section).all()] == ["Budget review.pdf", "会议日程.txt", "appendix-1.csv"]
    admin.shot("owner-five-folded-desktop")
    more.click()
    expect(rows(section)).to_have_count(5)
    assert more.inner_text().strip() == en("attachments.showFewer")
    assert more.get_attribute("aria-expanded") == "true"
    more.click()
    expect(rows(section)).to_have_count(3)
    # Three files need no fold
    for item in world.detail()["attachments"][3:]:
        admin.api("DELETE", f"/api/recordings/{world.rid}/attachments/{item['id']}")
    admin.open(world.rid)
    expect(rows(page.locator(SECTION))).to_have_count(3)
    assert page.locator("[data-files-more]").count() == 0
    admin.check("folded list")


def test_the_account_chooses_above_or_below_the_notes(world):
    admin = world.admin
    if not world.detail()["attachments"]:
        world.attach(PDF, AGENDA)
    page = admin.page
    try:
        admin.set_files_position("above")
        assert page.locator('input[name="files_position"][value="above"]').is_checked()
        admin.open(world.rid)
        place = page.evaluate(PLACE)
        assert place == {"place": "above", "below": False, "above": True, "text": True}, place
        assert page.locator(SECTION).count() == 1
        bar = page.evaluate(BAR)
        assert bar["buttons"] == NOTE_BUTTONS and bar["more"] == 0, bar
        admin.shot("owner-above-desktop")
        admin.check("files above")
        # The choice is the account's: the viewer keeps the default
        world.viewer.open(world.rid)
        assert world.viewer.page.locator(SECTION).get_attribute("data-recording-files") == "below"
    finally:
        admin.set_files_position("below")
    admin.open(world.rid)
    place = page.evaluate(PLACE)
    assert place == {"place": "below", "below": True, "above": False, "text": True}, place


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
    assert section.get_by_role("button").count() == 0, "a viewer has a button in the Files section"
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
            assert section.get_by_role("button").count() == 0
            layout = page.evaluate("""() => {
                const notes = document.querySelector('.notes-box').getBoundingClientRect();
                const files = document.querySelector('[data-recording-files]').getBoundingClientRect();
                return { below: files.top >= notes.bottom - 1, wide: document.documentElement.scrollWidth <= innerWidth };
            }""")
            assert layout == {"below": True, "wide": True}, layout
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

        context, visitor, problems = world.visitor(PHONE)
        visitor.goto(f"{BASE}/share/{link['public_id']}")
        visitor.locator("[data-share-notes-tab]").click()
        expect(rows(visitor.locator(SECTION))).to_have_count(2)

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
        section = pane.locator(SECTION)
        expect(rows(section)).to_have_count(2)
        assert section.get_attribute("data-recording-files") == "below"
        expect(page.locator('[data-phone-tab="notes"] [data-tab-files]')).to_have_text("2")
        assert pane.locator(ATTACH).count() == 1 and section.locator(ATTACH).count() == 1
        heights = [r.bounding_box()["height"] for r in rows(section).all()]
        assert min(heights) >= 44, f"rows too low for a finger: {heights}"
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
        # The last file removed: the section goes and the paperclip is back in the row of buttons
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
