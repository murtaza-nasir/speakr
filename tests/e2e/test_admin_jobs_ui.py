"""Browser test of the Jobs tab of the admin page.

The server tests (tests/test_admin_jobs.py, tests/test_job_actions_paths.py)
cover the routes, the filters, the counts and the rules; this test covers the
page, in two ways:

- With the instance itself: an upload of the admin fails (no transcription
  service runs here), the tab lists it, filters reach the server and the
  address, the failed job is retried, and while it waits for its next attempt
  it is canceled.
- With the answers of the server replaced in the browser (page.route) by a
  list that holds every state, so that the overview, the states, the
  details, the confirmations, the bulk bar, the phone layout and the dark
  theme are checked the same way on every run.

Each step fails on a JavaScript error, a same-origin response of 400 or
higher that the step does not expect, and template text left in the page
(tests/e2e/browser_checks.py). It runs only with SPEAKR_BROWSER_SMOKE=1
against a running Speakr at SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set,
screenshots are saved in that directory. The file removes what it uploaded
and puts the account's look back.
"""

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, en, login, open_page  # noqa: E402
from seed_recordings import write_tone  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")

TAB = "[data-admin-jobs]"
ROWS = f"{TAB} [data-jobs-row]"
DRAWER = f"{TAB} [data-jobs-drawer]"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
LIST = re.compile(r"/admin/jobs\?")
WAIT = 15000


# ---- the answers of the server, for the steps with a fixed list ------------------------

def _iso(seconds_ago):
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def _row(job_id, state, job_type, queue, username, recording_id, **extra):
    status = {"running": "processing", "canceling": "processing", "waiting": "queued",
              "retrying": "queued"}.get(state, state)
    ended = status in ("completed", "failed")
    row = {
        "id": job_id, "recording_id": recording_id, "user_id": 10 + len(username), "username": username,
        "job_type": job_type, "queue": queue, "status": status, "state": state, "is_new_upload": False,
        "stage": None, "stage_detail": None, "progress": None, "progress_kind": None, "position": None,
        "attempts": 0, "max_attempts": 3, "next_attempt_at": None, "cancel_requested_at": None,
        "created_at": _iso(900), "started_at": None, "completed_at": None, "age_seconds": 900,
        "wait_seconds": 0, "run_seconds": None, "total_seconds": None, "stuck": False,
        "stuck_after_seconds": 1800 if queue == "transcription" else 1800, "error_kind": None, "error": None,
        "actions": {"retry": status == "failed", "retry_now": False,
                    "cancel": status in ("queued", "processing") and state != "canceling" and job_type not in ("stitch", "merge"),
                    "delete": ended},
    }
    row.update(extra)
    if ended and row["completed_at"]:
        # Queued before it ended: the total time before the end.
        done = datetime.strptime(row["completed_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        queued = done - timedelta(seconds=row["total_seconds"] or 0)
        row["created_at"] = queued.strftime("%Y-%m-%dT%H:%M:%S") + "Z"
        if row["run_seconds"]:
            row["started_at"] = (done - timedelta(seconds=row["run_seconds"])).strftime("%Y-%m-%dT%H:%M:%S") + "Z"
    return row


def stub_jobs():
    return [
        _row(4182, "running", "transcribe", "transcription", "maria.lopez", 1290, stage="transcribing",
             stage_detail="diarizing", progress={"fraction": 0.64}, progress_kind="fraction",
             started_at=_iso(512), run_seconds=512, is_new_upload=True),
        _row(4177, "running", "reprocess_transcription", "transcription", "j.chen", 1268, stage="transcribing",
             started_at=_iso(2410), run_seconds=2410, stuck=True),
        _row(4185, "canceling", "summarize", "summary", "maria.lopez", 1287, stage="summarizing",
             started_at=_iso(40), run_seconds=40, cancel_requested_at=_iso(5)),
        _row(4186, "waiting", "transcribe", "transcription", "a.okafor", 1293, position=1, age_seconds=380,
             is_new_upload=True),
        _row(4187, "retrying", "translate_transcription", "summary", "j.chen", 1270, attempts=1,
             next_attempt_at=_iso(-38), age_seconds=95,
             error="Connection to the language model server timed out",
             actions={"retry": False, "retry_now": True, "cancel": True, "delete": False}),
        _row(4188, "waiting", "index_chunks", "index", "a.okafor", 1281, position=2, age_seconds=60),
        _row(4171, "failed", "transcribe", "transcription", "s.novak", 1262, is_new_upload=True, attempts=3,
             error_kind="temporary", completed_at=_iso(1500), total_seconds=1380, run_seconds=21,
             error="ASR service unavailable: HTTP 503 from http://<host>/asr after 3 attempts"),
        _row(4169, "failed", "reprocess_summary", "summary", "maria.lopez", 1240, attempts=1, error_kind="permanent",
             completed_at=_iso(3600), total_seconds=12, run_seconds=9,
             error="Error code: 401 - Incorrect API key provided: sk-pr****[REDACTED]. You can find your API key in your account settings."),
        _row(4180, "completed", "summarize", "summary", "a.okafor", 1284, completed_at=_iso(300), total_seconds=74,
             run_seconds=31),
        _row(4176, "completed", "convert", "convert", "j.chen", 1279, completed_at=_iso(1900), total_seconds=18,
             run_seconds=11),
        _row(4170, "completed", "trim", "convert", "s.novak", 1262, completed_at=_iso(5400), total_seconds=6,
             run_seconds=4),
    ]


def stub_overview():
    cards = [
        {"name": "transcription", "job_types": ["transcribe", "reprocess_transcription", "stitch", "merge"],
         "workers": 2, "running": 2, "canceling": 0, "waiting": 1, "retrying": 0, "failed_24h": 1,
         "completed_24h": 14, "stuck": 1, "stuck_after_seconds": 1800, "oldest_waiting_seconds": 380,
         "state": "working"},
        {"name": "summary", "job_types": ["summarize", "reprocess_summary", "translate_transcription"],
         "workers": 2, "running": 1, "canceling": 1, "waiting": 1, "retrying": 1, "failed_24h": 1,
         "completed_24h": 22, "stuck": 0, "stuck_after_seconds": 1800, "oldest_waiting_seconds": 95,
         "state": "working"},
        {"name": "index", "job_types": ["index_chunks"], "workers": 1, "running": 0, "canceling": 0, "waiting": 1,
         "retrying": 0, "failed_24h": 0, "completed_24h": 9, "stuck": 0, "stuck_after_seconds": 1800,
         "oldest_waiting_seconds": 720, "state": "stalled"},
        {"name": "convert", "job_types": ["convert", "trim"], "workers": 2, "running": 0, "canceling": 0, "waiting": 0,
         "retrying": 0, "failed_24h": 0, "completed_24h": 31, "stuck": 0, "stuck_after_seconds": 1800,
         "oldest_waiting_seconds": None, "state": "idle"},
    ]
    totals = {key: sum(card[key] for card in cards) for key in ("running", "waiting", "failed_24h", "completed_24h")}
    return {"queues": cards, "totals": totals, "stalled": True, "server_time": _iso(0)}


class Stub:
    """The /admin/jobs answers of a fixed list, filtered by status and queue as the server would."""

    def __init__(self, page):
        self.page = page
        self.jobs = stub_jobs()
        self.requests = []
        self.posts = []
        page.route(re.compile(r"/admin/jobs/overview$"), lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(stub_overview())))
        page.route(re.compile(r"/admin/jobs\?"), self._list)
        page.route(re.compile(r"/admin/jobs/\d+$"), self._one)
        page.route(re.compile(r"/admin/jobs/bulk$"), self._bulk)

    def _list(self, route):
        query = parse_qs(urlparse(route.request.url).query)
        self.requests.append(query)
        rows = self.jobs
        status = (query.get("status") or [""])[0]
        queue = (query.get("queue") or [""])[0]
        if queue:
            rows = [row for row in rows if row["queue"] == queue]
        counts = {name: 0 for name in ("running", "waiting", "retrying", "failed", "completed")}
        for row in rows:
            counts["running" if row["state"] == "canceling" else row["state"]] += 1
        counts["all"] = len(rows)
        counts["temporary_failed"] = sum(1 for row in rows if row["error_kind"] == "temporary")
        if status:
            rows = [row for row in rows if (row["state"] == "canceling" and status == "running") or row["state"] == status]
        body = {"jobs": rows, "counts": counts, "server_time": _iso(0),
                "pagination": {"page": 1, "per_page": 25, "total": len(rows), "pages": 1, "has_prev": False,
                               "has_next": False}}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def _one(self, route):
        if route.request.method != "GET":
            self.posts.append((route.request.method, route.request.url))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"success": True, "result": "deleted", "message": "Job deleted", "job": None}))
            return
        job_id = int(route.request.url.rsplit("/", 1)[1])
        row = dict(next(row for row in self.jobs if row["id"] == job_id))
        # The rule of admin_jobs.serialize and timeline: the attempt the job is on or ended with.
        attempt = max(row["attempts"], 1) if row["status"] == "failed" else row["attempts"] + 1
        row["attempt"] = attempt
        timeline = [{"event": "queued", "at": row["created_at"]}]
        if attempt > 1:
            timeline.append({"event": "attempts_failed", "count": attempt - 1, "at": None})
        if row["started_at"]:
            timeline.append({"event": "started", "at": row["started_at"], "attempt": attempt})
        if row["next_attempt_at"]:
            timeline.append({"event": "next_attempt", "at": row["next_attempt_at"], "attempt": attempt})
        if row["completed_at"]:
            timeline.append({"event": row["status"], "at": row["completed_at"]})
        row["timeline"] = timeline
        row["other_jobs"] = [{"id": other["id"], "job_type": other["job_type"], "state": other["state"],
                              "created_at": other["created_at"], "completed_at": other["completed_at"]}
                             for other in self.jobs if other["recording_id"] == row["recording_id"] and other["id"] != job_id]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"job": row}))

    def _bulk(self, route):
        body = json.loads(route.request.post_data or "{}")
        self.posts.append(("bulk", body))
        done = body["ids"][:-1]
        skipped = [{"id": body["ids"][-1], "code": "recording_already_processing",
                    "error": "A job of this type is already running for this recording"}]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"success": True, "action": body["action"], "done": done, "skipped": skipped}))


class Admin:
    """The seeded admin in one browser context."""

    def __init__(self, browser, viewport=DESKTOP):
        self.context = browser.new_context(viewport=viewport, locale="en-US", service_workers="block")
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.dialogs = []
        self.page.on("dialog", lambda dialog: (self.dialogs.append(dialog.message), dialog.dismiss()))
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.problems.reset()

    def csrf(self):
        return self.page.locator("meta[name=csrf-token]").get_attribute("content")

    def api(self, method, path, data=None, multipart=None):
        headers = {"X-CSRFToken": self.csrf()}
        if multipart is not None:
            return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers, multipart=multipart)
        headers["Content-Type"] = "application/json"
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers,
                                       data=json.dumps(data) if data is not None else None)

    def open_admin(self, hash_part=""):
        open_page(self.page, self.problems, BASE, "/admin" + hash_part, settle_ms=1200)

    def open_tab(self):
        page = self.page
        if page.locator(f"{TAB}:not(.hidden)").count() == 0:
            page.locator("[data-jobs-tab]").click()
        page.locator(f"{TAB} [data-jobs-overview] [data-jobs-queue]").first.wait_for(state="visible", timeout=WAIT)
        self.settled()

    def settled(self):
        self.page.wait_for_function(
            "() => !document.querySelector('[data-admin-jobs] [aria-busy=\"true\"]')", timeout=WAIT)
        self.page.wait_for_timeout(200)

    def rows(self):
        return self.page.evaluate("""(selector) => [...document.querySelectorAll(selector)].map(row => ({
            id: Number(row.dataset.jobsRow), state: row.dataset.state, text: row.innerText.trim()}))""", ROWS)

    def check(self, step, utilities=True):
        path = f"/admin jobs ({step})"
        if utilities:
            check_common(self.page, self.problems, path)
            return
        body = self.page.inner_text("body")
        assert "${" not in body and "{{" not in body, f"{path}: template text left in the page"
        assert not self.problems.failed, f"{path}: failed requests: {self.problems.failed}"
        assert not self.problems.errors, f"{path}: JavaScript errors: {self.problems.errors}"

    def no_sideways_scroll(self, step):
        wide = self.page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert wide <= 1, f"{step}: the page scrolls sideways by {wide}px"

    def shot(self, name, full_page=False):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(350)
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"), full_page=full_page)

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
    session = Admin(browser)
    session.open_admin()
    saved = session.page.evaluate(
        "() => [document.documentElement.dataset.uiTheme || 'default', document.documentElement.classList.contains('dark')]")
    session.api("POST", "/api/user/preferences", {"ui_theme": "default", "dark_mode": False})
    session.close()
    yield saved
    session = Admin(browser)
    session.open_admin()
    session.api("POST", "/api/user/preferences", {"ui_theme": saved[0], "dark_mode": saved[1]})
    session.close()


@pytest.fixture
def stubbed(browser, look):
    session = Admin(browser)
    session.stub = Stub(session.page)
    yield session
    session.close()


# ---- with a fixed list --------------------------------------------------------------

def test_the_overview_and_the_states(stubbed):
    page = stubbed.page
    stubbed.open_admin()
    # The tab label carries the failures of the last 24 hours and the stalled queue.
    tab = page.locator("[data-jobs-tab]")
    assert tab.locator("[data-jobs-tab-failed]").inner_text().strip() == "2"
    assert tab.locator("[data-jobs-tab-stalled]").count() == 1
    stubbed.open_tab()
    assert [el.get_attribute("data-jobs-queue") for el in page.locator(f"{TAB} [data-jobs-queue]").all()] == \
        ["transcription", "summary", "index", "convert"]
    index_card = page.locator(f'{TAB} [data-jobs-queue="index"]')
    assert en("adminJobs.queueStates.stalled") in index_card.inner_text()
    assert "oldest 12 min" in index_card.inner_text()
    transcription = page.locator(f'{TAB} [data-jobs-queue="transcription"]').inner_text()
    assert "Workers in use: 2 of 2" in transcription and "Stuck: 1" in transcription
    rows = stubbed.rows()
    assert [row["state"] for row in rows] == ["running", "running", "canceling", "waiting", "retrying", "waiting",
                                              "failed", "failed", "completed", "completed", "completed"]
    texts = {row["id"]: row["text"] for row in rows}
    assert "Transcribing · identifying speakers" in texts[4182] and "new upload" in texts[4182]
    assert "#1 in the queue" in texts[4186]
    assert re.search(r"Attempt 2, next in 3\d s", texts[4187])
    assert "Temporary" in texts[4171] and "Permanent" in texts[4169]
    # The running time past the stuck threshold is marked.
    assert page.locator(f'{ROWS}[data-jobs-row="4177"] .jobs-stuck').count() >= 1
    # No title of a recording, only its number.
    assert "#1290" in texts[4182]
    chips = {el.get_attribute("data-jobs-chip"): el.inner_text().split() for el in page.locator(f"{TAB} [data-jobs-chip]").all()}
    assert chips["all"][-1] == "11" and chips["failed"][-1] == "2" and chips["running"][-1] == "3"
    stubbed.check("overview")
    stubbed.no_sideways_scroll("overview")
    stubbed.shot("01-overview", full_page=True)


def test_the_status_chips_and_the_queue_cards_filter_the_list(stubbed):
    page = stubbed.page
    stubbed.open_admin()
    stubbed.open_tab()
    with page.expect_request(LIST):
        page.locator(f'{TAB} [data-jobs-chip="failed"]').click()
    stubbed.settled()
    assert {row["state"] for row in stubbed.rows()} == {"failed"}
    assert stubbed.stub.requests[-1].get("status") == ["failed"]
    assert page.evaluate("() => location.hash") == "#jobs?status=failed"
    assert page.locator(f'{TAB} [data-jobs-chip="failed"]').get_attribute("aria-checked") == "true"
    assert page.locator(f"{TAB} [data-jobs-clear-failed]").is_visible()
    assert page.locator(f"{TAB} [data-jobs-retry-temporary]").is_visible()
    stubbed.shot("02-filtered-failed")
    with page.expect_request(LIST):
        page.locator(f'{TAB} [data-jobs-queue="summary"] .jobs-queue__main').click()
    stubbed.settled()
    assert stubbed.stub.requests[-1].get("queue") == ["summary"]
    assert [row["id"] for row in stubbed.rows()] == [4169]
    assert "queue=summary" in page.evaluate("() => location.hash")
    # The address opens the same view after a reload.
    stubbed.open_admin(page.evaluate("() => location.hash"))
    stubbed.open_tab()
    assert [row["id"] for row in stubbed.rows()] == [4169]
    assert page.locator(f'{TAB} [data-jobs-filter="queue"]').input_value() == "summary"
    page.locator(f"{TAB} [data-jobs-clear-filters]").click()
    stubbed.settled()
    assert len(stubbed.rows()) == 11 and page.evaluate("() => location.hash") == "#jobs"
    stubbed.check("filters")


def test_a_row_opens_its_details_by_click_and_by_keyboard(stubbed):
    page = stubbed.page
    stubbed.open_admin()
    stubbed.open_tab()
    page.locator(f'{ROWS}[data-jobs-row="4171"] td').nth(2).click()
    drawer = page.locator(DRAWER)
    drawer.wait_for(state="visible", timeout=WAIT)
    page.wait_for_function("() => document.querySelector('[data-jobs-drawer] .jobs-timeline__step')", timeout=WAIT)
    text = drawer.inner_text()
    assert "Job #4171" in text and "s.novak" in text and "#1262" in text
    assert "Temporary error, failed after 3 attempts (automatic retries: 2)" in text
    assert "Attempt 3 started" in text and "Earlier attempts failed: 2" in text
    assert "HTTP 503" in text and en("adminJobs.drawer.otherJobs").lower() in text.lower()
    assert drawer.locator('[data-jobs-drawer-action="retry"]').is_visible()
    assert drawer.locator('[data-jobs-drawer-action="delete"]').is_visible()
    # The focus is in the drawer, on its close button.
    assert page.evaluate("() => document.activeElement.hasAttribute('data-jobs-drawer-close')")
    stubbed.shot("03-drawer-failed")
    page.keyboard.press("Escape")
    drawer.wait_for(state="detached", timeout=WAIT)
    # The focus goes back to the row, and Enter opens it again.
    assert page.evaluate("() => document.activeElement.dataset.jobsRow") == "4171"
    page.keyboard.press("ArrowUp")
    assert page.evaluate("() => document.activeElement.dataset.jobsRow") == "4188"
    page.keyboard.press("Enter")
    drawer.wait_for(state="visible", timeout=WAIT)
    assert "Job #4188" in drawer.inner_text()
    page.locator(f"{DRAWER} [data-jobs-drawer-close]").click()
    page.locator(f'{ROWS}[data-jobs-row="4182"] td').nth(2).click()
    drawer.wait_for(state="visible", timeout=WAIT)
    page.wait_for_function("() => document.querySelector('[data-jobs-drawer] .jobs-timeline__step')", timeout=WAIT)
    assert "Attempt 1 started" in drawer.inner_text()
    stubbed.shot("03-drawer-running")
    page.keyboard.press("Escape")
    stubbed.check("drawer")


def test_deleting_a_failed_upload_says_so_in_red(stubbed):
    page = stubbed.page
    stubbed.open_admin()
    stubbed.open_tab()
    page.locator(f'{ROWS}[data-jobs-row="4171"] [data-jobs-action="delete"]').click()
    dialog = page.locator("[data-app-dialog]")
    dialog.wait_for(state="visible", timeout=WAIT)
    warning = dialog.locator("[data-app-dialog-warning]")
    assert "The recording and its audio are deleted" in warning.inner_text()
    color = warning.evaluate("el => getComputedStyle(el).color")
    red, green, blue = [int(v) for v in re.findall(r"\d+", color)[:3]]
    assert red > green + 60 and red > blue + 60, color
    assert dialog.locator("[data-app-dialog-confirm]").inner_text().strip() == en("adminJobs.actions.delete")
    stubbed.shot("04-confirm-delete-upload")
    # Escape keeps the job.
    page.keyboard.press("Escape")
    dialog.wait_for(state="detached", timeout=WAIT)
    assert not stubbed.stub.posts
    # A permanent failure that is not a new upload has no warning.
    page.locator(f'{ROWS}[data-jobs-row="4169"] [data-jobs-action="delete"]').click()
    dialog.wait_for(state="visible", timeout=WAIT)
    assert dialog.locator("[data-app-dialog-warning]").count() == 0
    dialog.locator("[data-app-dialog-confirm]").click()
    page.locator(".toast-message", has_text="Job deleted").wait_for(state="visible", timeout=WAIT)
    assert stubbed.stub.posts and stubbed.stub.posts[0][0] == "DELETE"
    stubbed.check("confirm")


def test_the_bulk_bar_reports_done_and_skipped(stubbed):
    page = stubbed.page
    stubbed.open_admin()
    stubbed.open_tab()
    for job_id in (4171, 4169, 4186):
        page.locator(f'{ROWS}[data-jobs-row="{job_id}"] .jobs-check').check()
    bar = page.locator(f"{TAB} [data-jobs-bulk]")
    bar.wait_for(state="visible", timeout=WAIT)
    assert "3 selected" in bar.inner_text()
    assert bar.locator('[data-jobs-bulk-action="retry"]').inner_text().strip().endswith("2")
    assert bar.locator('[data-jobs-bulk-action="cancel"]').inner_text().strip().endswith("1")
    stubbed.shot("05-bulk-bar")
    bar.locator('[data-jobs-bulk-action="retry"]').click()
    toast = page.locator(".toast-message", has_text="Retried 1.")
    toast.wait_for(state="visible", timeout=WAIT)
    assert "Skipped 1: A job of this type is already running for this recording." in toast.inner_text()
    assert stubbed.stub.posts[-1] == ("bulk", {"action": "retry", "ids": [4171, 4169]})
    bar.wait_for(state="detached", timeout=WAIT)
    stubbed.check("bulk")


def test_the_phone_layout(browser, look):
    session = Admin(browser, viewport=PHONE)
    try:
        Stub(session.page)
        page = session.page
        session.open_admin()
        session.open_tab()
        assert page.locator(f"{TAB} [data-jobs-table]").count() == 0
        assert page.locator(f"{TAB} [data-jobs-cards] [data-jobs-row]").count() == 11
        session.no_sideways_scroll("phone")
        session.shot("06-phone", full_page=True)
        # The filters other than the chips are in a sheet.
        assert not page.locator(f'{TAB} [data-jobs-filter="queue"]').is_visible()
        page.locator(f"{TAB} [data-jobs-filters-button]").click()
        page.locator(f'{TAB} [data-jobs-filter="queue"]').wait_for(state="visible", timeout=WAIT)
        session.shot("06-phone-filters")
        page.locator(f'{TAB} [data-jobs-filter="queue"]').select_option("transcription")
        session.settled()
        assert page.locator(f"{TAB} [data-jobs-filters-button] .jobs-chip__count").inner_text().strip() == "1"
        page.locator(f"{TAB} .jobs-filters__done").click()
        assert not page.locator(f'{TAB} [data-jobs-filter="queue"]').is_visible()
        page.locator(f'{TAB} [data-jobs-row="4182"] .jobs-card__title').click()
        page.locator(DRAWER).wait_for(state="visible", timeout=WAIT)
        box = page.locator(DRAWER).bounding_box()
        assert box["x"] <= 1 and abs(box["x"] + box["width"] - PHONE["width"]) <= 1
        session.shot("06-phone-drawer")
        session.no_sideways_scroll("phone drawer")
        session.check("phone", utilities=False)
    finally:
        session.close()


def test_the_dark_theme(browser, look):
    session = Admin(browser)
    try:
        Stub(session.page)
        page = session.page
        session.open_admin()
        assert session.api("POST", "/api/user/preferences", {"dark_mode": True}).ok
        page.evaluate("() => localStorage.setItem('darkMode', 'true')")
        session.open_admin()
        assert "dark" in (page.locator("html").get_attribute("class") or "").split()
        session.open_tab()
        contrast = page.evaluate("""(selector) => {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const ctx = canvas.getContext('2d', {willReadFrequently: true});
            const rgba = (color) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
                                      return [...ctx.getImageData(0, 0, 1, 1).data]; };
            const lum = ([r, g, b]) => { const [x, y, z] = [r, g, b].map(v => { v /= 255;
                return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
                return 0.2126 * x + 0.7152 * y + 0.0722 * z; };
            const cell = document.querySelectorAll(selector)[3].querySelectorAll('td')[2];
            let el = cell, bg = [0, 0, 0, 0];
            while (el && bg[3] < 255) { bg = rgba(getComputedStyle(el).backgroundColor); el = el.parentElement; }
            const a = lum(rgba(getComputedStyle(cell).color)), b = lum(bg);
            return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        }""", ROWS)
        assert contrast >= 4.5, f"contrast of a row in the dark theme: {contrast:.2f}"
        session.shot("07-dark", full_page=True)
        page.locator(f'{ROWS}[data-jobs-row="4169"] td').nth(2).click()
        page.locator(DRAWER).wait_for(state="visible", timeout=WAIT)
        page.wait_for_function("() => document.querySelector('[data-jobs-drawer] .jobs-timeline__step')", timeout=WAIT)
        session.shot("07-dark-drawer")
        session.check("dark")
    finally:
        session.api("POST", "/api/user/preferences", {"dark_mode": False})
        page.evaluate("() => localStorage.removeItem('darkMode')")
        session.close()


# ---- with the instance itself ----------------------------------------------------------

def _wait(fn, timeout=120, step=1.0, what="the condition"):
    end = time.time() + timeout
    while time.time() < end:
        value = fn()
        if value:
            return value
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture
def uploaded(browser, look):
    """A recording of the admin whose transcription fails: no transcription service runs here."""
    session = Admin(browser)
    session.open_admin()
    path = os.path.join(tempfile.mkdtemp(prefix="speakr-jobs-test-"), "jobs-tab-test.wav")
    write_tone(path, seconds=3)
    with open(path, "rb") as fh:
        response = session.api("POST", "/upload", multipart={
            "file": {"name": "jobs-tab-test.wav", "mimeType": "audio/wav", "buffer": fh.read()}})
    assert response.ok, f"upload failed: HTTP {response.status} {response.text()[:200]}"
    body = response.json()
    recording_id = body.get("id") or (body.get("recording") or {}).get("id")
    assert recording_id, body
    session.recording_id = recording_id
    yield session
    # The recording and its jobs go.
    session.api("DELETE", f"/recording/{recording_id}")
    session.close()


def _job_of(session, recording_id):
    data = session.api("GET", f"/admin/jobs?q=rec%20{recording_id}").json()
    jobs = [job for job in data["jobs"] if job["job_type"] in ("transcribe", "convert")]
    return jobs[0] if jobs else None


def test_a_failed_upload_is_listed_retried_and_canceled(uploaded):
    session, page = uploaded, uploaded.page
    recording_id = session.recording_id
    failed = _wait(lambda: (lambda job: job if job and job["state"] == "failed" and job["job_type"] == "transcribe"
                            else None)(_job_of(session, recording_id)), what="the transcription to fail")
    job_id = failed["id"]
    assert failed["error"] and len(failed["error"]) <= 500 and failed["is_new_upload"]
    # The tab, filtered by the address to the recording.
    session.open_admin(f"#jobs?q=rec%20{recording_id}")
    session.open_tab()
    assert page.locator(f'{TAB} [data-jobs-filter="q"]').input_value() == f"rec {recording_id}"
    row = page.locator(f'{ROWS}[data-jobs-row="{job_id}"]')
    row.wait_for(state="visible", timeout=WAIT)
    assert row.get_attribute("data-state") == "failed"
    assert "jobs-tab-test" not in page.locator(TAB).inner_text()
    session.check("a real failure")
    # Retry: queued again, then (no service) retried after a delay.
    with page.expect_response(lambda r: r.url.endswith(f"/admin/jobs/{job_id}/retry")) as answered:
        row.locator('[data-jobs-action="retry"]').click()
    assert answered.value.ok
    page.locator(".toast-message", has_text=en("server.apiMessage.jobQueuedForRetry")).wait_for(state="visible",
                                                                                                 timeout=WAIT)

    def waiting_long_enough():
        job = session.api("GET", f"/admin/jobs/{job_id}").json().get("job") or {}
        if job.get("state") != "retrying" or not job.get("next_attempt_at"):
            return None
        due = datetime.fromisoformat(job["next_attempt_at"].replace("Z", "+00:00"))
        return job if (due - datetime.now(timezone.utc)).total_seconds() >= 3 else None

    _wait(waiting_long_enough, timeout=90, step=0.25, what="the job to wait for its next attempt")
    page.locator(f"{TAB} [data-jobs-refresh]").click()
    session.settled()
    row.wait_for(state="visible", timeout=WAIT)
    assert row.get_attribute("data-state") == "retrying"
    # Cancel the waiting job, after the confirmation.
    row.locator('[data-jobs-action="cancel"]').click()
    dialog = page.locator("[data-app-dialog]")
    dialog.wait_for(state="visible", timeout=WAIT)
    session.shot("08-confirm-cancel-real")
    with page.expect_response(lambda r: r.url.endswith(f"/admin/jobs/{job_id}/cancel")) as answered:
        dialog.locator("[data-app-dialog-confirm]").click()
    assert answered.value.status in (200, 202), answered.value.status
    if answered.value.status == 200:
        page.locator(".toast-message", has_text=en("server.apiMessage.jobCanceled")).wait_for(state="visible",
                                                                                               timeout=WAIT)
        row.wait_for(state="detached", timeout=WAIT)
        assert session.api("GET", f"/admin/jobs/{job_id}").status == 404
    session.check("retry and cancel")
