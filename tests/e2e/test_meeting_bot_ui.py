"""Browser test of the meeting bot in the interface (#796).

The server tests cover the routes, the permission, the limits and the
providers; this test covers the pages, with the answers of the server
replaced in the browser (page.route) by a fake meeting bot service:

- the "Record a meeting" tab of the New recording dialog: shown only when
  the config says the feature is on, the platform of a typed link, the rule
  of the bot name (empty, recorder word, the characters of Teams), the chat
  notice where the platform supports it, the refusals of the server in
  words, and what Start sends;
- the meeting card in the queue panel: the states, the elapsed time, Leave
  meeting with its confirmation, the link to the new recording, and the
  polling (every 5 s while a bot is active, paused while the tab is hidden);
- the meeting view: opened by Start and by a live card, the state, the live
  dot and the time since the recording started, the notes saved as they are
  typed, Back, Leave meeting and Open recording;
- the request for the recording of a bot another person sent: asking,
  waiting, withdrawing, the declined request, and Accept and Decline in the
  queue panel and in the meeting view, also after the meeting;
- the phone layout (the form is a sheet) and the dark theme;
- the Meeting bot section of the account page, and on the admin page the
  permission toggle, Test connection and the warning that more bots are
  needed than allowed; the words of a refused bot in the audit log.

Each step fails on a JavaScript error, a same-origin response of 400 or
higher that the step does not expect, and template text left in the page
(tests/e2e/browser_checks.py). It runs only with SPEAKR_BROWSER_SMOKE=1
against a running Speakr at SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set,
screenshots are saved in that directory. The file puts the account's look
back when it ends.
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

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

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
WAIT = 15000
FORM = "[data-meeting-form]"
CARD = "[data-queue-panel] [data-meeting-card]"
ZOOM_LINK = "https://us02web.zoom.us/j/81234567890?pwd=abcDEF123"
TEAMS_LINK = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
WEBEX_LINK = "https://acme.webex.com/meet/ana"


def _iso(seconds_ago):
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def stub_config(enabled=True):
    return {"enabled": enabled, "provider": "attendee" if enabled else None,
            "platforms": ["teams", "zoom", "google_meet", "webex"], "default_name": "Speakr recorder",
            "notice_supported": {"teams": True, "zoom": True, "google_meet": True, "webex": False},
            "max_minutes": 180}


class FakeService:
    """The /api/meeting-bots answers of a fake provider, kept in memory."""

    def __init__(self, page, enabled=True):
        self.page = page
        self.config = stub_config(enabled)
        self.bots = []
        self.posts = []
        self.leaves = []
        self.notes = {}
        self.lists = 0
        self.refuse = None  # (status, code) for the next POST /api/meeting-bots
        self.taken = False  # another user's bot is in the meeting
        self.stranger = False  # and this user has no invitation in common with that one
        self.answers = []
        self.one_bot = False  # the provider refuses a second bot in the meeting
        page.route(re.compile(r"/api/meeting-bots/config$"), lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(self.config)))
        page.route(re.compile(r"/api/meeting-bots/detect$"), self._detect)
        page.route(re.compile(r"/api/meeting-bots/\d+/leave$"), self._leave)
        page.route(re.compile(r"/api/meeting-bots/\d+/notes$"), self._notes)
        page.route(re.compile(r"/api/meeting-bots/\d+/answer$"), self._answer)
        page.route(re.compile(r"/api/meeting-bots$"), self._bots)

    def _json(self, route, status, body):
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    def _detect(self, route):
        url = json.loads(route.request.post_data or "{}").get("url", "")
        for host, platform in (("zoom.us", "zoom"), ("teams.microsoft.com", "teams"),
                               ("meet.google.com", "google_meet"), ("webex.com", "webex")):
            if host in url:
                return self._json(route, 200, {"platform": platform})
        if url.startswith("https://"):
            return self._json(route, 400, {"error": "Unsupported host", "code": "unsupported_host"})
        return self._json(route, 400, {"error": "Invalid URL", "code": "invalid_url"})

    def _bots(self, route):
        if route.request.method == "GET":
            self.lists += 1
            return self._json(route, 200, {"bots": self.bots})
        body = json.loads(route.request.post_data or "{}")
        self.posts.append(body)
        if self.refuse:
            status, code = self.refuse
            self.refuse = None
            return self._json(route, status, {"error": f"Refused: {code}", "code": code})
        if self.taken and not body.get("join") and not body.get("separate"):
            return self._json(route, 409, {"error": "Taken",
                                           "code": "bot_ask_first" if self.stranger else "bot_in_meeting"})
        if self.stranger and body.get("separate"):
            if self.one_bot:
                return self._json(route, 409, {"error": "One", "code": "provider_one_bot"})
        elif self.stranger:
            bot = self.bot(len(self.posts) + 40, "asked", title=body.get("title") or None, bot_name=None,
                           can_send_separate=True)
            self.bots.insert(0, bot)
            return self._json(route, 201, {"bot": bot, "joined": False})
        bot = self.bot(len(self.posts) + 40, "joining", title=body.get("title") or None,
                       held_by_others=self.taken and not self.stranger,
                       platform="zoom" if "zoom" in body["url"] else "teams")
        self.bots.insert(0, bot)
        return self._json(route, 201, {"bot": bot, "joined": self.taken})

    def _leave(self, route):
        bot_id = int(route.request.url.rstrip("/").split("/")[-2])
        self.leaves.append(bot_id)
        bot = self.find(bot_id)
        if bot["state"] == "asked":
            self.bots.remove(bot)
            return self._json(route, 200, {"bot": None})
        if bot["held_by_others"]:
            bot["released"] = True
        else:
            bot["state"] = "leaving"
        return self._json(route, 200, {"bot": bot})

    def _answer(self, route):
        body = json.loads(route.request.post_data or "{}")
        self.answers.append(body)
        bot = self.find(int(route.request.url.rstrip("/").split("/")[-2]))
        for person in bot["people"]:
            if person["request_id"] == body["request_id"]:
                person["status"] = "accepted" if body["accept"] else "declined"
        return self._json(route, 200, {"bot": bot})

    def _notes(self, route):
        bot_id = int(route.request.url.rstrip("/").split("/")[-2])
        text = json.loads(route.request.post_data or "{}").get("notes")
        self.notes[bot_id] = text
        bot = self.find(bot_id)
        bot["notes"] = text
        return self._json(route, 200, {"bot": bot})

    def bot(self, bot_id, state, **extra):
        bot = {"id": bot_id, "platform": "zoom", "title": None, "bot_name": "Speakr recorder", "state": state,
               "failure_reason": None, "created_at": _iso(120), "recording_started_at": None, "ended_at": None,
               "recording_id": None, "notes": "", "released": False, "held_by_others": False, "shared": False,
               "people": [], "can_answer": False, "can_send_separate": False}
        bot.update(extra)
        return bot

    def find(self, bot_id):
        return next(bot for bot in self.bots if bot["id"] == bot_id)


class Session:
    """The seeded admin in one browser context."""

    def __init__(self, browser, viewport=DESKTOP, enabled=True):
        self.context = browser.new_context(viewport=viewport, locale="en-US", service_workers="block")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.service = FakeService(self.page, enabled=enabled)
        self.problems.reset()

    def csrf(self):
        return self.page.locator("meta[name=csrf-token]").get_attribute("content")

    def api(self, method, path, data=None):
        headers = {"X-CSRFToken": self.csrf(), "Content-Type": "application/json"}
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers,
                                       data=json.dumps(data) if data is not None else None)

    def open(self, path="/"):
        open_page(self.page, self.problems, BASE, path, settle_ms=1500)

    def open_dialog(self):
        page = self.page
        if self.page.viewport_size["width"] < 768:
            page.locator("[data-phone-new]").click()
        else:
            page.locator("#app > header").get_by_role("button", name=en("nav.newRecording")).first.click()
        page.locator(".upload-dialog").wait_for(state="visible", timeout=WAIT)

    def open_meeting_tab(self):
        self.open_dialog()
        self.page.locator("[data-meeting-tab]").click()
        self.page.locator(FORM).wait_for(state="visible", timeout=WAIT)

    def type_link(self, link):
        field = self.page.locator(f"{FORM} [data-meeting-url]")
        field.fill(link)
        self.page.wait_for_function(
            "() => !document.querySelector('[data-meeting-url-hint] .fa-spinner')", timeout=WAIT)

    def platform(self):
        chip = self.page.locator(f"{FORM} [data-meeting-platform]")
        return chip.inner_text().strip() if chip.count() else None

    def name_error(self):
        error = self.page.locator(f"{FORM} [data-meeting-name-error]")
        return error.inner_text().strip() if error.count() else None

    def check(self, step):
        check_common(self.page, self.problems, f"meeting bot ({step})")

    def no_sideways_scroll(self, step):
        wide = self.page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert wide <= 1, f"{step}: the page scrolls sideways by {wide}px"

    def fills_main(self, step):
        """The meeting view is the only surface in the main pane, fills it, and is on top."""
        found = self.page.evaluate("""() => {
            const main = document.querySelector('main');
            const view = main.querySelector('[data-meeting-view]');
            const others = [...main.children].filter(el => el !== view && el.getClientRects().length
                && el.getBoundingClientRect().height > 0);
            const m = main.getBoundingClientRect();
            const v = view ? view.getBoundingClientRect() : null;
            let covered = null;
            if (v) {
                const hit = document.elementFromPoint(v.left + v.width / 2, v.top + v.height / 2);
                if (!hit || !view.contains(hit)) covered = hit ? hit.outerHTML.slice(0, 120) : 'nothing';
            }
            return {others: others.map(el => el.outerHTML.slice(0, 120)), covered,
                    gapTop: v ? Math.round(v.top - m.top) : null,
                    gapBottom: v ? Math.round(m.bottom - v.bottom) : null};
        }""")
        assert not found["others"], f"{step}: other surfaces share the main pane: {found['others']}"
        assert not found["covered"], f"{step}: the meeting view is covered by {found['covered']}"
        assert found["gapTop"] is not None and found["gapTop"] <= 2 and found["gapBottom"] <= 2, \
            f"{step}: the meeting view does not fill the main pane ({found})"

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(350)
            self.page.screenshot(path=os.path.join(SHOTS, f"meeting-bot-{name}.png"))

    def close(self):
        self.context.close()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture(scope="module")
def look(browser):
    """The account's theme and mode as this file found them, put back when it ends."""
    session = Session(browser)
    session.open()
    saved = session.page.evaluate(
        "() => [document.documentElement.dataset.uiTheme || 'default', document.documentElement.classList.contains('dark')]")
    session.api("POST", "/api/user/preferences", {"ui_theme": "default", "dark_mode": False})
    session.close()
    yield saved
    session = Session(browser)
    session.open()
    session.api("POST", "/api/user/preferences", {"ui_theme": saved[0], "dark_mode": saved[1]})
    session.close()


@pytest.fixture
def session(browser, look):
    current = Session(browser)
    yield current
    current.close()


# ---- the form -------------------------------------------------------------------

def test_without_the_feature_there_is_no_meeting_tab(browser, look):
    current = Session(browser, enabled=False)
    try:
        current.open()
        current.open_dialog()
        assert current.page.locator("[data-meeting-tab]").count() == 0
        assert current.page.locator(FORM).count() == 0
        # No list is asked for without the feature
        assert current.service.lists == 0
        current.check("feature off")
    finally:
        current.close()


def test_the_form_detects_the_platform_and_checks_the_name(session):
    page = session.page
    session.open()
    session.open_meeting_tab()
    tab = page.locator("[data-meeting-tab]")
    assert tab.inner_text().strip() == en("meetingBot.tab")
    assert tab.get_attribute("aria-selected") == "true"
    name = page.locator(f"{FORM} [data-meeting-name]")
    assert name.input_value() == "Speakr recorder"
    hint = page.locator(f"{FORM} [data-meeting-url-hint]").inner_text()
    assert "Microsoft Teams, Zoom, Google Meet, Webex" in hint

    # A Zoom link: the platform, and the notice Zoom supports, on by default
    session.type_link(ZOOM_LINK)
    assert session.platform() == "Zoom"
    notice = page.locator(f"{FORM} [data-meeting-notice] input[type=checkbox]")
    assert notice.is_checked()
    assert en("meetingBot.noticePreview").split("{{name}}")[0] in page.locator(f"{FORM} [data-meeting-notice]").inner_text()

    # Webex: the provider cannot post the notice there
    session.type_link(WEBEX_LINK)
    assert session.platform() == "Webex"
    assert page.locator(f"{FORM} [data-meeting-notice]").count() == 0

    # A host the service does not know, and text that is no link
    session.problems.expect(400, "/api/meeting-bots/detect")
    session.type_link("https://example.com/room/1")
    assert session.platform() is None
    assert page.locator(f"{FORM} [data-meeting-url-error]").inner_text().strip() == en("meetingBot.errors.unsupported_host")
    assert page.locator(f"{FORM} [data-meeting-url]").get_attribute("aria-invalid") == "true"
    session.type_link("not a link")
    assert page.locator(f"{FORM} [data-meeting-url-error]").inner_text().strip() == en("meetingBot.errors.invalid_url")

    # The name: empty, without a recorder word, and the characters of Teams
    session.type_link(TEAMS_LINK)
    assert session.platform() == "Microsoft Teams"
    name.fill("")
    assert session.name_error() == en("meetingBot.name.empty")
    name.fill("Ana")
    assert session.name_error() == en("meetingBot.name.recorderWord")
    name.fill("Ana (recorder)")
    assert session.name_error() == en("meetingBot.name.teamsCharacters")
    assert name.get_attribute("aria-invalid") == "true"
    name.fill("Ana's recorder")
    assert session.name_error() is None
    # A name in another language passes
    name.fill("Speakr-Aufnahme")
    assert session.name_error() is None

    # Start with a name refused sends nothing
    name.fill("Ana")
    page.locator("[data-meeting-start]").click()
    page.wait_for_timeout(300)
    assert session.service.posts == []
    session.shot("01-form")
    session.check("form")


def test_start_sends_the_form_and_the_card_follows_the_bot(session):
    page = session.page
    service = session.service
    session.open()
    session.open_meeting_tab()
    session.type_link(ZOOM_LINK)
    page.locator(f"{FORM} [data-meeting-title]").fill("Budget review")
    page.locator(f"{FORM} [data-meeting-notice] input[type=checkbox]").uncheck()
    # Enter in a field sends the form
    page.locator(f"{FORM} [data-meeting-name]").press("Enter")
    page.locator(".upload-dialog").wait_for(state="detached", timeout=WAIT)
    assert service.posts == [{"url": ZOOM_LINK, "bot_name": "Speakr recorder", "notice": False,
                              "title": "Budget review", "tag_ids": [], "folder_id": None}]

    # Start opens the meeting view of the new bot
    view = page.locator("[data-meeting-view]")
    view.wait_for(state="visible", timeout=WAIT)
    assert view.locator("[data-meeting-view-title]").inner_text().strip() == "Budget review"
    assert view.locator("[data-meeting-view-hint]").inner_text().strip() == en("meetingBot.view.joiningHint")

    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    card = page.locator(CARD).first
    card.wait_for(state="visible", timeout=WAIT)
    assert card.locator(".queue-row__title").inner_text().strip() == "Budget review"
    assert card.locator("[data-meeting-state-label]").inner_text().strip() == en("meetingBot.state.joining")
    assert "Zoom" in card.locator("[data-meeting-platform-label]").inner_text()
    assert card.locator("[data-meeting-leave]").is_visible()
    summary = page.locator("[data-queue-part='meetings']")
    assert summary.count() == 0 or summary.first.inner_text().strip() == en("meetingBot.queueCount").replace("{{count}}", "1")

    # The poll brings the next states
    bot = service.bots[0]
    bot["state"] = "waiting_room"
    page.wait_for_function("""(label) => [...document.querySelectorAll('[data-queue-panel] [data-meeting-state-label]')]
        .some(el => el.textContent.trim() === label)""", arg=en("meetingBot.state.waiting_room"), timeout=WAIT)
    bot.update(state="recording", recording_started_at=_iso(65))
    page.wait_for_function("""() => {
        const el = document.querySelector('[data-queue-panel] [data-meeting-elapsed]');
        return el && /^1:[0-5]\\d$/.test(el.textContent.trim());
    }""", timeout=WAIT)
    assert card.get_attribute("data-tone") == "proc"
    session.shot("02-card-recording")
    session.check("card")


def test_refusals_are_shown_in_words(session):
    page = session.page
    session.open()
    session.open_meeting_tab()
    session.type_link(ZOOM_LINK)
    for status, code in ((409, "limit_user"), (403, "not_allowed"), (507, "quota"), (502, "provider_error")):
        session.service.refuse = (status, code)
        session.problems.expect(status, "/api/meeting-bots")
        page.locator("[data-meeting-start]").click()
        error = page.locator(f"{FORM} [data-meeting-error]")
        error.wait_for(state="visible", timeout=WAIT)
        assert error.inner_text().strip() == en(f"meetingBot.errors.{code}"), code
        assert error.get_attribute("role") == "alert"
    # The dialog stays open with what was typed
    assert page.locator(f"{FORM} [data-meeting-url]").input_value() == ZOOM_LINK
    assert session.problems.unseen() == []
    session.check("refusals")


def test_a_second_user_joins_the_request_and_leaves_alone(session):
    page = session.page
    service = session.service
    service.taken = True
    session.open()
    session.open_meeting_tab()
    session.type_link(ZOOM_LINK)
    start = page.locator("[data-meeting-start]")
    session.problems.expect(409, "/api/meeting-bots")
    start.click()
    offer = page.locator(f"{FORM} [data-meeting-join-offer]")
    offer.wait_for(state="visible", timeout=WAIT)
    assert en("meetingBot.errors.bot_in_meeting") in offer.inner_text() and en("meetingBot.joinHelp") in offer.inner_text()
    assert start.inner_text().strip() == en("meetingBot.join")
    session.shot("06-join-offer")
    # Another link takes the offer back
    session.type_link(ZOOM_LINK + "9")
    offer.wait_for(state="detached", timeout=WAIT)
    assert start.inner_text().strip() == en("meetingBot.start")
    session.problems.expect(409, "/api/meeting-bots")
    start.click()
    offer.wait_for(state="visible", timeout=WAIT)
    start.click()
    page.locator(".upload-dialog").wait_for(state="detached", timeout=WAIT)
    assert [bool(post.get("join")) for post in service.posts] == [False, False, True]

    view = page.locator("[data-meeting-view]")
    view.wait_for(state="visible", timeout=WAIT)
    service.bots[0].update(state="recording", recording_started_at=_iso(30))
    view.locator("[data-meeting-view-elapsed]").wait_for(state="visible", timeout=WAIT)
    view.locator("[data-meeting-view-leave]").click()
    dialog = page.locator("[data-app-dialog]")
    dialog.wait_for(state="visible", timeout=WAIT)
    title = view.locator("[data-meeting-view-title]").inner_text().strip()
    assert en("meetingBot.leaveConfirm.messageShared").replace("{{title}}", title) in dialog.inner_text()
    dialog.locator("[data-app-dialog-confirm]").click()
    page.wait_for_function("(text) => (document.querySelector('[data-meeting-view-hint]') || {}).textContent === text",
                           arg=en("meetingBot.view.releasedHint"), timeout=WAIT)
    # The bot still records; this user has nothing left to leave
    assert view.get_attribute("data-meeting-state") == "recording"
    assert view.locator("[data-meeting-view-leave]").count() == 0
    session.shot("07-left-alone")
    session.check("join")


def test_a_user_with_only_the_link_asks_and_waits(session):
    page = session.page
    service = session.service
    service.taken = service.stranger = True
    session.open()
    session.open_meeting_tab()
    session.type_link(ZOOM_LINK)
    session.problems.expect(409, "/api/meeting-bots")
    start = page.locator("[data-meeting-start]")
    start.click()
    offer = page.locator(f"{FORM} [data-meeting-join-offer]")
    offer.wait_for(state="visible", timeout=WAIT)
    assert en("meetingBot.askHelp") in offer.inner_text() and start.inner_text().strip() == en("meetingBot.ask")
    start.click()
    view = page.locator("[data-meeting-view]")
    view.wait_for(state="visible", timeout=WAIT)
    assert view.locator("[data-meeting-view-state]").inner_text().strip() == en("meetingBot.state.asked")
    assert view.locator("[data-meeting-view-hint]").inner_text().strip() == en("meetingBot.view.askedHint")
    # Nothing to write or to leave while there is no answer
    assert view.locator("[data-meeting-notes]").count() == 0 and view.locator("[data-meeting-view-leave]").count() == 0
    session.check("asked")

    # A bot of one's own instead, with the link typed before
    view.locator("[data-meeting-view-separate]").click()
    offer.wait_for(state="visible", timeout=WAIT)
    assert start.inner_text().strip() == en("meetingBot.separate") and en("meetingBot.separateHelp") in offer.inner_text()
    assert page.locator(f"{FORM} [data-meeting-url]").input_value() == ZOOM_LINK
    page.locator(f"{FORM} [data-meeting-platform]").wait_for(state="visible", timeout=WAIT)
    service.one_bot = True
    session.problems.expect(409, "/api/meeting-bots")
    start.click()
    error = page.locator(f"{FORM} [data-meeting-error]")
    error.wait_for(state="visible", timeout=WAIT)
    assert error.inner_text().strip() == en("meetingBot.errors.provider_one_bot")
    service.one_bot = False
    start.click()
    page.locator(".upload-dialog").wait_for(state="detached", timeout=WAIT)
    assert service.posts[-1]["separate"] is True and view.get_attribute("data-meeting-state") == "joining"
    session.check("separate bot")
    # Back to the request, in the queue panel
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    asked = page.locator(f"{CARD}[data-meeting-state=asked]")
    asked.wait_for(state="visible", timeout=WAIT)
    assert asked.locator("[data-meeting-separate]").count() == 1
    asked.locator(".queue-row__title").click()
    view.locator("[data-meeting-view-withdraw]").wait_for(state="visible", timeout=WAIT)
    view.locator("[data-meeting-view-withdraw]").click()
    view.wait_for(state="detached", timeout=WAIT)
    assert [bot["state"] for bot in service.bots] == ["joining"]
    assert page.locator(f"{CARD}[data-meeting-state=asked]").count() == 0
    session.check("withdrawn")


def test_a_request_is_answered_in_the_queue_and_in_the_view(session):
    page = session.page
    service = session.service
    people = [{"request_id": 7, "name": "Ben Ode", "status": "asked"}, {"request_id": 8, "name": "Cleo", "status": "asked"},
              {"request_id": 9, "name": "Dora", "status": "accepted"}]
    # The meeting ended a day ago: the questions are shown all the same
    service.bots = [service.bot(3, "done", title="Weekly sync", ended_at=_iso(86400), recording_id=44, can_answer=True,
                                people=people),
                    service.bot(4, "declined", title="Other meeting", created_at=_iso(60))]
    session.open()
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    rows = page.locator("[data-queue-panel] [data-meeting-question]")
    rows.first.wait_for(state="visible", timeout=WAIT)
    assert rows.count() == 2 and "Ben Ode" in rows.first.inner_text() and "Weekly sync" in rows.first.inner_text()
    declined = page.locator(f"{CARD}[data-meeting-state=declined]")
    assert en("meetingBot.state.declined") in declined.inner_text()
    rows.first.locator("[data-meeting-accept]").click()
    page.wait_for_function("() => document.querySelectorAll('[data-meeting-question]').length === 1", timeout=WAIT)
    rows.first.locator(".queue-row__title").click()
    view = page.locator("[data-meeting-view]")
    view.wait_for(state="visible", timeout=WAIT)
    assert view.locator("[data-meeting-person]").count() == 3
    view.locator("[data-meeting-view-decline]").click()
    view.locator("[data-meeting-person=declined]").wait_for(state="visible", timeout=WAIT)
    assert service.answers == [{"request_id": 7, "accept": True}, {"request_id": 8, "accept": False}]
    assert page.locator("[data-meeting-question]").count() == 0
    session.no_sideways_scroll("answers")
    session.check("answers")


def test_leave_is_confirmed_and_the_ended_card_opens_the_recording(session):
    page = session.page
    service = session.service
    service.bots = [service.bot(7, "recording", title="Weekly sync", recording_started_at=_iso(30))]
    session.open()
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    card = page.locator(f'{CARD}[data-meeting-card="7"]')
    card.wait_for(state="visible", timeout=WAIT)

    # Stay: nothing is sent
    card.locator("[data-meeting-leave]").click()
    page.locator("[data-app-dialog]").wait_for(state="visible", timeout=WAIT)
    assert "Weekly sync" in page.locator("[data-app-dialog]").inner_text()
    page.locator("[data-app-dialog] [data-app-dialog-cancel]").click()
    page.wait_for_timeout(300)
    assert service.leaves == []

    # Leave meeting
    card.locator("[data-meeting-leave]").click()
    page.locator("[data-app-dialog] [data-app-dialog-confirm]").click()
    page.wait_for_function("""() => {
        const card = document.querySelector('[data-queue-panel] [data-meeting-card="7"]');
        return card && card.dataset.meetingState === 'leaving';
    }""", timeout=WAIT)
    assert service.leaves == [7]
    assert card.locator("[data-meeting-leave]").count() == 0

    # Done: the card leaves the group Meetings, and the meeting is a row of
    # Recently finished that opens the new recording and can be removed
    service.find(7).update(state="done", ended_at=_iso(0), recording_id=987654)
    card.wait_for(state="detached", timeout=WAIT)
    row = page.locator('[data-queue-panel] [data-queue-group="done"] [data-meeting-row="7"]')
    row.wait_for(state="visible", timeout=WAIT)
    assert row.locator("[data-queue-open]").count() == 1
    session.shot("03-card-done")
    row.locator("[data-queue-remove]").click()
    row.wait_for(state="detached", timeout=WAIT)
    session.check("leave")


def test_a_failed_bot_says_why(session):
    page = session.page
    service = session.service
    service.bots = [service.bot(8, "failed", title="Client call", failure_reason="not_admitted", ended_at=_iso(60))]
    session.open()
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    # A failed bot is a row of Failed with the reason, not a card of Meetings
    row = page.locator('[data-queue-panel] [data-queue-group="failed"] [data-meeting-row="8"]')
    row.wait_for(state="visible", timeout=WAIT)
    assert row.locator("[data-queue-error]").inner_text().strip() == en("meetingBot.failure.notAdmitted")
    assert page.locator(CARD).count() == 0
    # An old ended bot of the history is not on the panel
    assert page.locator("[data-queue-panel] [data-meeting-row]").count() == 1
    session.check("failed")


def test_polling_runs_only_while_a_bot_is_active_and_the_tab_is_in_front(session):
    page = session.page
    service = session.service
    service.bots = [service.bot(9, "recording", recording_started_at=_iso(10))]
    session.open()
    page.wait_for_timeout(5600)
    assert service.lists >= 2, service.lists

    # A hidden tab asks nothing; back in front it asks at once
    page.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    hidden_at = service.lists
    page.wait_for_timeout(6000)
    assert service.lists == hidden_at
    page.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(500)
    assert service.lists == hidden_at + 1

    # Once no bot is active, the list is no longer asked for
    service.find(9).update(state="done", ended_at=_iso(0), recording_id=None)
    page.wait_for_timeout(5600)
    settled = service.lists
    page.wait_for_timeout(6000)
    assert service.lists == settled
    session.check("polling")


# ---- phone and dark ---------------------------------------------------------------

def test_the_form_is_a_sheet_on_a_phone(browser, look):
    current = Session(browser, viewport=PHONE)
    try:
        page = current.page
        current.open()
        current.open_meeting_tab()
        current.type_link(TEAMS_LINK)
        panel = page.locator(".upload-dialog").bounding_box()
        assert abs(panel["y"] + panel["height"] - PHONE["height"]) <= 2, panel
        assert panel["width"] >= PHONE["width"] - 2, panel
        tabs = page.locator(".upload-tabs").bounding_box()
        assert tabs["x"] >= 0 and tabs["x"] + tabs["width"] <= PHONE["width"] + 1
        current.no_sideways_scroll("phone sheet")
        page.locator("[data-meeting-start]").scroll_into_view_if_needed()
        assert page.locator("[data-meeting-start]").is_visible()
        current.shot("04-phone")
        current.check("phone")
    finally:
        current.close()


def test_the_dark_theme(session):
    page = session.page
    try:
        session.open()
        assert session.api("POST", "/api/user/preferences", {"dark_mode": True}).ok
        page.evaluate("() => localStorage.setItem('darkMode', 'true')")
        session.open()
        assert "dark" in (page.locator("html").get_attribute("class") or "").split()
        session.open_meeting_tab()
        session.type_link(ZOOM_LINK)
        contrast = page.evaluate("""(selector) => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const ctx = canvas.getContext('2d', {willReadFrequently: true});
            const rgba = (color) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
                                      return [...ctx.getImageData(0, 0, 1, 1).data]; };
            const lum = ([r, g, b]) => { const [x, y, z] = [r, g, b].map(v => { v /= 255;
                return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
                return 0.2126 * x + 0.7152 * y + 0.0722 * z; };
            const ratio = (el) => {
                let node = el, bg = [0, 0, 0, 0];
                while (node && bg[3] < 255) { bg = rgba(getComputedStyle(node).backgroundColor); node = node.parentElement; }
                const a = lum(rgba(getComputedStyle(el).color)), b = lum(bg);
                return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
            };
            return [...document.querySelectorAll(selector)].map(ratio);
        }""", f"{FORM} .option-label, {FORM} [data-meeting-platform], {FORM} [data-meeting-name]")
        assert contrast and min(contrast) >= 4.5, f"contrast in the dark theme: {contrast}"
        session.shot("05-dark")
        session.check("dark")
    finally:
        session.api("POST", "/api/user/preferences", {"dark_mode": False})
        page.evaluate("() => localStorage.removeItem('darkMode')")


# ---- account and admin ------------------------------------------------------------

def test_the_account_section(session):
    page = session.page
    session.open("/account")
    page.locator("#tab-preferences").click()
    section = page.locator("[data-meeting-bot-prefs]")
    section.wait_for(state="visible", timeout=WAIT)
    assert section.evaluate("el => el.disabled") is False
    assert en("preferences.meetingBotSection").lower() in section.inner_text().lower()
    field = page.locator("#meeting_bot_name")
    assert field.get_attribute("placeholder") == "Speakr recorder"
    field.fill("Ana")
    error = page.locator("#meetingBotNameError")
    assert error.is_visible() and error.inner_text().strip() == en("meetingBot.name.recorderWord")
    assert field.evaluate("el => el.validity.valid") is False
    # Empty means the administrator's name
    field.fill("")
    assert not error.is_visible()
    assert field.evaluate("el => el.validity.valid") is True
    session.shot("06-account")
    session.check("account")


def test_the_account_section_is_hidden_without_the_feature(browser, look):
    current = Session(browser, enabled=False)
    try:
        current.open("/account")
        section = current.page.locator("[data-meeting-bot-prefs]")
        assert not section.is_visible()
        assert section.evaluate("el => el.disabled") is True
        current.check("account off")
    finally:
        current.close()


def test_admin_permission_and_test_connection(session):
    page = session.page
    puts = []
    tests = []

    def put_user(route):
        if route.request.method != "PUT":
            return route.fallback()
        puts.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))

    def test_route(route):
        tests.append(route.request.method)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"success": True, "message": "Connected to Attendee"}))

    page.route(re.compile(r"/admin/users/\d+$"), put_user)
    page.route(re.compile(r"/admin/meeting-bots/test$"), test_route)
    session.service.config["forecast"] = {"instance": {"needed": 6, "allowed": 2, "at": "2026-12-24T10:00:00Z"}, "user": None}
    session.open("/admin")

    # User management: the permission in the edit dialog, sent with the user
    page.locator(f'.user-row button[title="{en("buttons.editUser")}"]').first.click()
    toggle = page.locator("[data-meeting-bot-permission]")
    toggle.wait_for(state="visible", timeout=WAIT)
    assert en("adminDashboard.meetingBot.canUse") in toggle.inner_text()
    checkbox = page.locator("[data-meeting-bot-permission-toggle]")
    was = checkbox.is_checked()
    toggle.locator("label").click()
    page.get_by_role("button", name=en("adminDashboard.updateUser")).click()
    page.wait_for_timeout(500)
    assert puts and puts[-1]["can_use_meeting_bot"] is (not was)

    # System settings: the service and Test connection
    page.get_by_role("button", name=en("adminDashboard.systemSettings")).first.click()
    panel = page.locator("[data-meeting-bot-admin]")
    panel.wait_for(state="visible", timeout=WAIT)
    assert "attendee" in panel.locator("[data-meeting-bot-provider]").inner_text()
    warning = panel.locator("[data-meeting-bot-forecast]")
    assert warning.count() == 1 and "6 meetings need a bot at the same time, and the limit is 2." in warning.inner_text()
    panel.locator("[data-meeting-bot-test]").click()
    result = panel.locator("[data-meeting-bot-test-result]")
    result.wait_for(state="visible", timeout=WAIT)
    assert result.inner_text().strip() == "Connected to Attendee"
    assert tests == ["POST"]
    session.shot("07-admin")
    session.check("admin")


def test_a_refused_bot_has_words_in_the_audit_log(session):
    page = session.page
    row = {"id": 1, "created_at": _iso(60), "event": "meeting_bot.refused", "event_group": "change", "actor_kind": "system",
           "actor_user_id": None, "actor_token_id": None, "ip": None, "user_agent": None, "recording_id": None,
           "recording_owner_id": None, "target_user_id": None, "group_id": None, "outcome": "denied",
           "details": {"reason": "limit_instance", "origin": "calendar", "platform": "teams"}}
    page.route(re.compile(r"/admin/audit-log\?"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(
            {"events": [row, {**row, "id": 2, "event": "auth.logout", "details": None}], "users": {}, "enabled": True,
             "retention_days": 365, "store_ip": "full"})))
    session.open("/admin")
    page.locator("[data-audit-tab]").click()
    texts = page.locator("[data-audit-text]")
    texts.first.wait_for(state="visible", timeout=WAIT)
    assert texts.count() == 1
    assert texts.inner_text().strip() == en("auditLog.names.meeting_bot_refused").replace(
        "{{reason}}", en("auditLog.reasons.limit_instance"))
    session.check("audit log")


def test_the_meeting_view_follows_the_bot_and_keeps_the_notes(session):
    page = session.page
    service = session.service
    service.bots = [service.bot(9, "waiting_room", title="Design review")]
    session.open()
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    page.locator(f'{CARD}[data-meeting-card="9"]').click()
    view = page.locator("[data-meeting-view]")
    view.wait_for(state="visible", timeout=WAIT)
    hint = en("meetingBot.view.waitingHint").replace("{{name}}", "Speakr recorder")
    assert view.locator("[data-meeting-view-hint]").inner_text().strip() == hint

    # Recording: the live dot and the time since the recording started
    service.find(9).update(state="recording", recording_started_at=_iso(65))
    page.wait_for_function("""() => {
        const el = document.querySelector('[data-meeting-view-elapsed]');
        return el && /^1:[0-5]\\d$/.test(el.textContent.trim());
    }""", timeout=WAIT)
    assert view.locator(".meeting-live-dot").is_visible()
    assert view.locator("[data-meeting-view-leave]").is_visible()

    # The notes are saved after a pause in typing
    notes = view.locator("[data-meeting-notes]")
    notes.fill("- decisions\n- owners")
    page.wait_for_function(
        "() => document.querySelector('[data-meeting-notes-state]')?.dataset.state === 'saved'", timeout=WAIT)
    assert service.notes == {9: "- decisions\n- owners"}
    session.shot("06-meeting-view")
    session.fills_main("meeting view")
    session.check("meeting view")

    # Back leaves the view; the card opens it again with the notes
    view.locator("[data-meeting-view-back]").click()
    view.wait_for(state="detached", timeout=WAIT)
    if not page.locator("[data-queue-panel]").count():
        page.locator("[data-queue-indicator]:visible").first.click()
    page.locator(f'{CARD}[data-meeting-card="9"]').click()
    view.wait_for(state="visible", timeout=WAIT)
    assert notes.input_value() == "- decisions\n- owners"

    # Leave meeting from the view, then the recording opens from it
    view.locator("[data-meeting-view-leave]").click()
    page.locator("[data-app-dialog] [data-app-dialog-confirm]").click()
    page.wait_for_function(
        "() => document.querySelector('[data-meeting-view]')?.dataset.meetingState === 'leaving'", timeout=WAIT)
    assert service.leaves == [9]
    service.find(9).update(state="done", ended_at=_iso(0), recording_id=987655)
    view.locator("[data-meeting-view-open]").wait_for(state="visible", timeout=WAIT)
    assert view.locator("[data-meeting-notes]").get_attribute("readonly") is not None
    session.check("meeting view ended")


def test_the_meeting_view_on_a_phone(browser, look):
    current = Session(browser, viewport=PHONE)
    try:
        page = current.page
        current.service.bots = [current.service.bot(11, "recording", title="Client call",
                                                    recording_started_at=_iso(30))]
        current.open()
        page.locator("[data-queue-indicator]:visible").first.click()
        page.locator('[data-meeting-card="11"]:visible').first.click()
        view = page.locator("[data-meeting-view]")
        view.wait_for(state="visible", timeout=WAIT)
        current.no_sideways_scroll("meeting view on a phone")
        current.fills_main("meeting view on a phone")
        assert view.locator("[data-meeting-view-leave]").is_visible()
        current.shot("07-meeting-view-phone")
        current.check("meeting view on a phone")
    finally:
        current.close()
