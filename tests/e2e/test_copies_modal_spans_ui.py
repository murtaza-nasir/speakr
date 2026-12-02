"""Browser test of the kept span in the copies dialog (#761).

One generated tone file is uploaded twice with one title, once keeping 0:05
to 0:15 and once keeping 0:20 to 0:30. Both recordings share the file, so the
second row of the sidebar has the copies badge. Its dialog lists the two
copies with the same title, shows the span and the kept length of each, and
marks only the current copy as identical audio, because the other copy keeps
another part of the file. No transcription service runs on the test
instance, so the transcriptions fail and the fixed title stays. The
recordings and their jobs are removed at the end.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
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


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        instance = p.chromium.launch()
        yield instance
        instance.close()


def _span(start, end, kept):
    span = en("upload.copySpan").replace("{{start}}", start).replace("{{end}}", end)
    return en("upload.copySpanKept").replace("{{span}}", span).replace("{{kept}}", kept)


def test_the_copies_modal_shows_the_span_of_each_copy(browser):
    path = os.path.join(tempfile.mkdtemp(prefix="speakr-copies-span-"), "copies-span.wav")
    write_tone(path, seconds=37)
    with open(path, "rb") as handle:
        audio = handle.read()
    title = f"Copies span {uuid.uuid4().hex[:6]}"
    context = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US",
                                  timezone_id="UTC", service_workers="block")
    page = context.new_page()
    problems = PageProblems(page, BASE)
    ids = []
    try:
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        token = page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
        for start, end in (("5", "15"), ("20", "30")):
            answer = page.request.post(f"{BASE}/upload", headers={"X-CSRFToken": token}, timeout=120000, multipart={
                "file": {"name": "copies-span.wav", "mimeType": "audio/wav", "buffer": audio},
                "title": title, "trim_start": start, "trim_end": end})
            assert answer.status in (200, 202), answer.text()
            ids.append(answer.json()["id"])
        first, second = ids
        assert first != second

        # The list is read after both uploads, so the row has the copies badge
        page.goto(f"{BASE}/")
        page.wait_for_load_state("load")
        row = page.locator(f'[data-recording-id="{second}"]').first
        row.wait_for(state="visible", timeout=WAIT)
        badge = row.locator(f'button[aria-label="2 {en("upload.copies")}"]')
        badge.wait_for(state="visible", timeout=WAIT)
        badge.click()

        modal = page.locator(".modal-panel", has=page.locator("[data-copy-span]"))
        modal.wait_for(state="visible", timeout=WAIT)
        assert modal.locator(".modal-title").inner_text().strip() == f"2 {en('upload.copies')}"
        entries = modal.locator(".modal-body button")
        assert entries.count() == 2

        # Same title on both rows; the span line tells them apart
        current = en("upload.currentCopy")
        titles = [entries.nth(i).locator(".t-body-strong").inner_text().replace(current, "").strip()
                  for i in range(2)]
        assert titles == [title, title], titles
        spans = [entries.nth(i).locator("[data-copy-span]").inner_text().strip() for i in range(2)]
        assert spans == [_span("0:05", "0:15", "10s"), _span("0:20", "0:30", "10s")], spans

        # Only the current copy keeps the audio of the current recording
        marked = [entries.nth(i).locator("[data-copy-same-span]").count() for i in range(2)]
        assert marked == [0, 1], marked
        assert entries.nth(1).locator("[data-copy-same-span]").inner_text().strip() == en("upload.copyIdenticalAudio")
        assert current in entries.nth(1).inner_text()
        if SHOTS:
            modal.screenshot(path=os.path.join(SHOTS, "copies-modal-spans.png"))
        assert not problems.errors, f"JavaScript errors: {problems.errors}"
    finally:
        if ids:
            token = clear_finished_jobs(page.request, BASE)
            for recording_id in ids:
                # The transcription may still be failing for want of a service
                deadline = time.time() + 60
                while time.time() < deadline:
                    response = page.request.delete(f"{BASE}/recording/{recording_id}",
                                                   headers={"X-CSRFToken": token})
                    if response.ok or response.status == 404:
                        break
                    time.sleep(2)
            clear_finished_jobs(page.request, BASE)
        context.close()
