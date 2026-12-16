"""Materials on a real recording, including file downloads and the phone tab."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_checks import PageProblems, check_common, en, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="set SPEAKR_BROWSER_SMOKE=1 with Speakr running")
BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
ADMIN = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)


def _shot(page, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=Path(SHOTS) / f"materials-{name}.png", animations="disabled")


def test_recording_materials():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="en-US")
        problems = PageProblems(page, BASE)
        login(page, BASE, ADMIN, PASSWORD)
        listing = page.request.get(f"{BASE}/api/recordings?per_page=50").json()["recordings"]
        rid = next((r["id"] for r in listing if r["title"] == TITLES[1]), None)
        if not rid:
            precondition_unmet("the seeded meeting is missing")
        page.goto(f"{BASE}/recordings/{rid}")
        detail = f"{BASE}/api/recordings/{rid}"
        before = page.request.get(detail).json()
        if "attachments" not in before:
            precondition_unmet("recording attachments are disabled")
        headers = {"X-CSRFToken": page.locator('meta[name="csrf-token"]').first.get_attribute("content")}
        created = []

        def remember(response):
            if response.status == 201 and response.url == detail + "/attachments":
                created.append(response.json()["id"])

        page.on("response", remember)
        try:
            notes = "### Follow-up\n\n- Review the budget slides\n- Confirm the timeline with the team"
            assert page.request.post(BASE + "/save", data={"id": rid, "notes": notes}, headers=headers).ok
            page.reload()
            tab = page.locator("#rightMainColumn .tab").filter(has_text=en("notes.materials"))
            badge = tab.locator(".tab__badge")
            count = len(before["attachments"]) + 1
            pw.expect(badge).to_have_text(str(count))
            tab.click()
            panel = page.locator(".recording-files")
            with page.expect_file_chooser() as picker:
                panel.get_by_role("button", name=en("attachments.add")).click()
            picker.value.set_files([
                {"name": "Budget review.pdf", "mimeType": "application/pdf", "buffer": b"slides" * 1024},
                {"name": "会议日程.txt", "mimeType": "text/plain", "buffer": b"agenda"},
            ])
            pw.expect(badge).to_have_text(str(count + 2))
            pw.expect(panel.locator(".recording-file")).to_have_count(count + 1)
            _shot(page, "desktop")
            with page.expect_download() as result:
                panel.get_by_role("link").last.click()
            assert result.value.suggested_filename == "会议日程.txt"
            assert result.value.path().read_bytes() == b"agenda"
            check_common(page, problems, "upload and download")

            page.set_viewport_size({"width": 375, "height": 812})
            page.reload()
            phone = page.locator('[data-phone-tab="notes"]')
            pw.expect(phone.locator(".ph-tabs__count")).to_have_text(str(count + 2))
            phone.click()
            pw.expect(panel).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            _shot(page, "phone")
            remove = panel.get_by_role("button", name=en("common.delete") + " 会议日程.txt")
            remove.click()
            page.locator("[data-app-dialog-cancel]").click()
            pw.expect(remove).to_be_visible()
            remove.click()
            page.locator("[data-app-dialog-confirm]").click()
            pw.expect(phone.locator(".ph-tabs__count")).to_have_text(str(count + 1))
            pw.expect(remove).to_have_count(0)
            check_common(page, problems, "remove from the phone")
        finally:
            page.request.post(BASE + "/save", data={"id": rid, "notes": before["notes"] or ""}, headers=headers)
            for aid in created:
                page.request.delete(f"{detail}/attachments/{aid}", headers=headers)
            browser.close()
