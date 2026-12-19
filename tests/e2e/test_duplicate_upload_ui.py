"""Browser test of a file uploaded twice, with replay_duplicate_uploads on and off.

On: the second upload of the same file stores nothing. Its queue row stands
for the earlier recording, says "Already uploaded. The existing recording was
kept.", opens that recording on a click, and has "Upload as a new copy",
which stores the file as a second recording.

Off (the default): the file is stored twice, and the second row is marked
"Duplicate file".

No transcription service runs on the test instance, so a transcription
there fails after its retries. The second upload is sent while the first
recording still waits, and the job list the page reads is rewritten so that
the jobs of the test's recordings read as completed: the rows of both cases
are then "Recently finished" rows, as with a working service.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test. With
SPEAKR_E2E_SHOTS set, a screenshot of the queue row with the notice is saved
there (duplicate-replay-row.png, duplicate-replay-queue.png).
"""

import json
import os
import re
import sys
import tempfile
import time
import uuid

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, clear_finished_jobs, en, login  # noqa: E402
from seed_recordings import write_tone  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
WAIT = 30000
KEY = "replay_duplicate_uploads"
REPLAYED = "[data-queue-panel] [data-queue-row]:has([data-queue-replayed])"


class Session:
    """A signed-in page, a file of its own and the recordings the test makes of it."""

    def __init__(self, browser, seconds):
        self.name = f"duplicate-ui-{uuid.uuid4().hex[:8]}.wav"
        self.path = os.path.join(tempfile.mkdtemp(prefix="speakr-duplicate-ui-"), self.name)
        # A length of its own, so the bytes are those of no other test's file.
        write_tone(self.path, seconds=seconds)
        self.context = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US",
                                           timezone_id="UTC", service_workers="block")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.ids = []
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.page.route(re.compile(r"/api/recordings/job-queue-status$"), self._jobs)

    def _jobs(self, route):
        """The jobs of this test's recordings read as completed (see the module text)."""
        response = route.fetch()
        data = response.json()
        for job in data.get("jobs", []):
            if job.get("recording_id") in self.ids:
                job.update(job_status="completed", error_message=None, stage="completed", can_cancel=False,
                           completed_at=job.get("completed_at") or data.get("server_time"),
                           finished_at=job.get("finished_at") or data.get("server_time"))
        route.fulfill(response=response, json=data)

    def api(self, method, path, data=None):
        token = self.page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
        headers = {"X-CSRFToken": token}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data)
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers, data=data)

    def setting(self, value):
        response = self.api("POST", "/admin/settings", {"key": KEY, "value": value, "setting_type": "boolean"})
        assert response.ok, f"could not save {KEY}={value!r}: HTTP {response.status} {response.text()[:200]}"

    def upload(self):
        """Put the file in the upload dialog and send it; the answer of POST /upload."""
        page = self.page
        new_recording = page.locator("#app > header").get_by_role("button", name=en("nav.newRecording")).first
        new_recording.wait_for(state="visible", timeout=WAIT)
        new_recording.click()
        page.locator('input[type="file"]').first.set_input_files(self.path)
        start = page.locator(".modal-footer .btn--primary").filter(has_text=re.compile("1")).first
        start.wait_for(state="visible", timeout=WAIT)
        with page.expect_response(lambda r: r.url.endswith("/upload") and r.request.method == "POST",
                                  timeout=120000) as answer:
            start.click()
        body = answer.value.json()
        assert answer.value.status == 202, body
        if body["id"] not in self.ids:
            self.ids.append(body["id"])
        return body

    def stored(self):
        """The ids of the recordings made of this test's file, oldest first."""
        listing = self.page.request.get(f"{BASE}/api/recordings?per_page=50").json()
        return sorted(r["id"] for r in listing.get("recordings", []) if r.get("original_filename") == self.name)

    def open_queue(self):
        page = self.page
        if page.locator("[data-queue-panel]:visible").count() == 0:
            page.locator("[data-queue-indicator]:visible").first.click()
        page.locator("[data-queue-panel]").first.wait_for(state="visible", timeout=WAIT)

    def close(self):
        try:
            self.setting("")
            for recording_id in self.stored():
                self.api("DELETE", f"/recording/{recording_id}")
            clear_finished_jobs(self.page.request, BASE)
        finally:
            self.context.close()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch()
        yield instance
        instance.close()


def test_with_the_setting_on_the_second_upload_is_the_earlier_recording(browser):
    session = Session(browser, seconds=7)
    page = session.page
    try:
        session.setting("true")
        first = session.upload()
        assert "duplicate_replay" not in first and "duplicate_warning" not in first, first
        second = session.upload()
        assert second.get("duplicate_replay") is True and second.get("duplicate_of") == first["id"], second
        assert second["id"] == first["id"] and "idempotent_replay" not in second
        assert session.stored() == [first["id"]], "the second upload stored a recording"

        # The row: the notice and the button
        session.open_queue()
        row = page.locator(REPLAYED).first
        row.wait_for(state="visible", timeout=WAIT)
        assert page.locator(REPLAYED).count() == 1
        assert row.locator("[data-queue-replayed]").inner_text().strip() == en("progressQueue.alreadyUploaded")
        button = row.locator("[data-queue-upload-copy]")
        assert button.inner_text().strip() == en("progressQueue.uploadAsCopy")
        assert row.locator("[data-queue-duplicate]").count() == 0
        assert row.get_attribute("data-queue-row") == f"rec_{first['id']}"
        page.wait_for_function(
            "(sel) => document.querySelector(sel)?.closest('[data-queue-group]')?.dataset.queueGroup === 'done'",
            arg=REPLAYED, timeout=WAIT)
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            page.wait_for_timeout(400)
            row.screenshot(path=os.path.join(SHOTS, "duplicate-replay-row.png"))
            page.locator("[data-queue-panel]").first.screenshot(path=os.path.join(SHOTS, "duplicate-replay-queue.png"))

        # A click on the row opens the earlier recording
        with page.expect_response(re.compile(rf"/api/recordings/{first['id']}(?:\?.*)?$"), timeout=WAIT):
            row.locator(".queue-row__title").click()
        page.wait_for_function("(id) => location.pathname.endsWith('/recordings/' + id) "
                               "|| localStorage.getItem('lastSelectedRecordingId') === String(id)",
                               arg=first["id"], timeout=WAIT)

        # "Upload as a new copy" stores the second recording
        session.open_queue()
        with page.expect_response(lambda r: r.url.endswith("/upload") and r.request.method == "POST",
                                  timeout=120000) as answer:
            page.locator(f"{REPLAYED} [data-queue-upload-copy]").first.click()
        copy = answer.value.json()
        assert answer.value.status == 202, copy
        assert "allow_duplicate" in (answer.value.request.post_data or "")
        session.ids.append(copy["id"])
        assert copy["id"] != first["id"] and "duplicate_replay" not in copy
        assert copy["duplicate_warning"]["existing_recording_id"] == first["id"]
        assert session.stored() == [first["id"], copy["id"]]
        page.locator(REPLAYED).first.wait_for(state="detached", timeout=WAIT)
        assert not session.problems.errors, f"JavaScript errors: {session.problems.errors}"
    finally:
        session.close()


def test_with_the_setting_off_the_file_is_stored_twice_and_marked_as_a_duplicate(browser):
    session = Session(browser, seconds=8)
    page = session.page
    try:
        session.setting("false")
        first = session.upload()
        second = session.upload()
        assert second["id"] != first["id"] and "duplicate_replay" not in second, second
        assert second["duplicate_warning"]["existing_recording_id"] == first["id"]
        assert session.stored() == [first["id"], second["id"]]

        session.open_queue()
        flagged = page.locator("[data-queue-panel] [data-queue-row]:has([data-queue-duplicate])")
        flagged.first.wait_for(state="visible", timeout=WAIT)
        assert flagged.count() == 1
        assert flagged.first.get_attribute("data-queue-row") == f"rec_{second['id']}"
        assert flagged.first.locator("[data-queue-duplicate]").inner_text().strip() == en("progressQueue.duplicate")
        assert page.locator("[data-queue-replayed]").count() == 0
        assert page.locator("[data-queue-upload-copy]").count() == 0
        assert not session.problems.errors, f"JavaScript errors: {session.problems.errors}"
    finally:
        session.close()
