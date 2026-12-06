"""Browser test: the transcript pane of a recording that is being transcribed.

The summary tab says that a summary follows the transcript, with nothing to
run until then.

The pane shows the busy state of the summary and translation tabs (a spinner
and a title) and, under it, what the row of the recording in the processing
queue shows: the stage, the real number or the elapsed time, and the bar.
The answers of the recording routes are rewritten to PROCESSING with no
transcript, and the job queue answers with one transcription job for it,
since nothing on the test instance transcribes.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set, screenshots are saved there.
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

from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
TITLE = TITLES[1]
DESKTOP = {"width": 1400, "height": 900}
PHONE = {"width": 390, "height": 844}


def _iso(seconds_ago):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def _processing(route):
    response = route.fetch()
    try:
        body = response.json()
    except Exception:
        route.fulfill(response=response)
        return
    if isinstance(body, dict):
        body["status"] = "PROCESSING"
        for key in ("transcription", "summary"):
            if key in body:
                body[key] = None
    route.fulfill(response=response, body=json.dumps(body),
                  headers={**response.headers, "content-type": "application/json"})


def _queue(rid, progress):
    job = {"id": 990001, "recording_id": rid, "recording_title": TITLE, "job_type": "transcribe",
           "queue_type": "transcription", "job_status": "processing", "created_at": _iso(80),
           "started_at": _iso(75), "can_cancel": True}
    if progress is not None:
        job["progress"] = progress

    def answer(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"jobs": [job], "server_time": _iso(0)}))
    return answer


def _open(viewport, progress):
    p = playwright_api.sync_playwright().start()
    browser = p.chromium.launch()
    context = browser.new_context(viewport=viewport, locale="en-US")
    page = context.new_page()
    problems = PageProblems(page, BASE)
    login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    listing = page.request.get(f"{BASE}/api/recordings?per_page=50")
    ids = {r["title"]: r["id"] for r in listing.json().get("recordings", [])} if listing.ok else {}
    if TITLE not in ids:
        p.stop()
        precondition_unmet("the seeded recordings are not on this instance")
    rid = ids[TITLE]
    page.route(re.compile(rf".*/api/recordings/{rid}(\?.*)?$"), _processing)
    page.route(re.compile(rf".*/recording/{rid}/status(\?.*)?$"), _processing)
    page.route(re.compile(r".*/api/recordings/job-queue-status(\?.*)?$"), _queue(rid, progress))
    problems.reset()
    page.goto(f"{BASE}/recordings/{rid}")
    if viewport["width"] < 600:
        tab = re.compile(rf"^\s*{re.escape(en('transcription.title'))}\s*$")
        page.locator("button:visible").filter(has_text=tab).first.click()
    state = page.locator("[data-transcript-progress]:visible").first
    state.wait_for(state="visible", timeout=60000)
    return p, browser, page, problems, state


def _shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(SHOTS, f"transcript-progress-{name}.png"))


def _on_top(page, state, step):
    """The state is visible where it stands, not under another surface."""
    covered = state.evaluate("""el => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return hit && el.contains(hit) ? null : (hit ? hit.outerHTML.slice(0, 120) : 'nothing');
    }""")
    assert not covered, f"{step}: the transcription state is covered by {covered}"


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_running_transcription_shows_its_stage_and_elapsed_time(viewport):
    p, browser, page, problems, state = _open(viewport, None)
    try:
        assert state.locator(".empty__title").inner_text().strip() == en("help.processingTranscription")
        stage = state.locator("[data-transcript-stage]")
        stage.wait_for(state="visible", timeout=15000)
        assert stage.inner_text().strip().startswith(en("status.transcribing"))
        # The elapsed time since the job started, kept current by the queue clock
        page.wait_for_function("""() => {
            const el = document.querySelector('[data-transcript-progress] [data-queue-since]');
            return el && /^1:[0-5]\\d$/.test(el.textContent.trim());
        }""", timeout=10000)
        assert state.locator("[data-transcript-bar='moving']").is_visible()
        # The old floating bar and its collapse button are gone
        assert page.locator(".processing-indicator-floating").count() == 0
        _on_top(page, state, f"running {viewport['width']}")
        _shot(page, f"running-{viewport['width']}")

        # The summary waits for the transcript: no Generate summary
        if viewport["width"] < 600:
            tab = re.compile(rf"^\s*{re.escape(en('summary.title'))}\s*$")
            page.locator("button:visible").filter(has_text=tab).first.click()
        page.get_by_text(en("summary.needsTranscription")).first.wait_for(state="visible", timeout=10000)
        assert page.locator("[data-summary-generate]:visible").count() == 0
        assert page.locator("[data-summary-edit]:visible").count() == 0
        _shot(page, f"summary-waits-{viewport['width']}")
        check_common(page, problems, "transcript progress")
    finally:
        browser.close()
        p.stop()


def test_a_transcription_with_a_number_shows_it_and_a_bar():
    p, browser, page, problems, state = _open(DESKTOP, {"done": 3, "total": 8})
    try:
        number = state.locator("[data-transcript-number]")
        number.wait_for(state="visible", timeout=15000)
        assert "3 of 8" in number.inner_text()
        bar = state.locator("[data-transcript-bar='real']")
        assert bar.get_attribute("aria-valuenow") == "38"
        # The queue row of the recording says the same
        if not page.locator("[data-queue-panel]").count():
            page.locator("[data-queue-indicator]:visible").first.click()
        row = page.locator("[data-queue-row='rec_%s']" % page.url.rstrip("/").split("/")[-1])
        row.wait_for(state="visible", timeout=10000)
        assert row.locator("[data-queue-stage]").inner_text().strip() in state.inner_text()
        assert "3 of 8" in row.locator("[data-queue-number]").inner_text()
        _shot(page, "number-1400")
        check_common(page, problems, "transcript progress with a number")
    finally:
        browser.close()
        p.stop()
