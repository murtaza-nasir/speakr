"""Browser test of the tags and folder for uploads of an API token (Account >
API tokens), in a real browser.

The fields are shown in the create dialog only for access that includes
uploads, a created token has the chosen tag and folder on its card, and the
edit dialog changes and clears them. The tag, the folder and the token are
made and removed through the app's own HTTP API as the seeded admin.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set, screenshots are saved there.
"""

import os
import secrets
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, login, open_page  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", read_example().get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
RUN = secrets.token_hex(3)


def test_tags_and_folder_for_uploads():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 1300, "height": 950}, locale="en-US").new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        problems.reset()

        def api(method, path, data=None):
            token = page.locator("meta[name=csrf-token]").first.get_attribute("content")
            r = page.request.fetch(f"{BASE}{path}", method=method, headers={"X-CSRFToken": token}, data=data)
            assert r.ok, f"{method} {path}: {r.status} {r.text()}"
            return r.json()

        def shot(name):
            if SHOTS:
                page.wait_for_timeout(300)
                page.screenshot(path=os.path.join(SHOTS, f"token-uploads-{name}.png"))

        folders_before = api("GET", "/api/config").get("enable_folders")
        api("POST", "/admin/settings", {"key": "enable_folders", "value": "true"})
        first = api("POST", "/api/tags", {"name": f"Bedroom {RUN}"})
        second = api("POST", "/api/tags", {"name": f"Living room {RUN}"})
        folder = api("POST", "/api/folders", {"name": f"Home {RUN}"})
        token_ids = []
        try:
            open_page(page, problems, BASE, "/account#tokens")
            page.locator("#tab-tokens").click()
            page.locator("#createTokenBtn").click()
            fields = page.locator("#createTokenUploads")
            page.locator("#tokenNameInput").fill(f"Pod {RUN}")
            assert not fields.is_visible(), "a token that only reads has no uploads"
            page.locator("#tokenScopePreset").select_option("upload")
            fields.wait_for(state="visible", timeout=10000)
            page.locator("#tokenScopePreset").select_option("custom")
            fields.wait_for(state="hidden")
            page.locator(".token-scope-box[value=upload]").check()
            fields.wait_for(state="visible")
            page.locator("#tokenScopePreset").select_option("upload")
            fields.get_by_label(f"Bedroom {RUN}").check()
            fields.get_by_label("Folder for uploads").select_option(label=f"Home {RUN}")
            fields.scroll_into_view_if_needed()
            shot("create")
            with page.expect_response(lambda r: r.url.endswith("/api/tokens") and r.request.method == "POST") as made:
                page.locator("#submitCreateTokenBtn").click()
            assert made.value.status == 201, made.value.text()
            token_ids.append(made.value.json()["id"])
            page.locator("#closeTokenSecretModal").click()
            card = page.locator("#activeTokensList > *", has_text=f"Pod {RUN}")
            assert f"Bedroom {RUN}" in card.inner_text() and f"Home {RUN}" in card.inner_text()
            shot("card")

            card.locator(".token-uploads-btn").click()
            edit = page.locator("#tokenUploadsModal")
            edit.wait_for(state="visible", timeout=10000)
            assert edit.get_by_label(f"Bedroom {RUN}").is_checked()
            assert edit.locator("[data-upload-folder]").input_value() == str(folder["id"])
            edit.get_by_label(f"Bedroom {RUN}").uncheck()
            edit.get_by_label(f"Living room {RUN}").check()
            edit.locator("[data-upload-folder]").select_option("")
            shot("edit")
            page.locator("#saveTokenUploadsBtn").click()
            edit.wait_for(state="hidden", timeout=10000)
            text = card.inner_text()
            assert f"Living room {RUN}" in text and f"Bedroom {RUN}" not in text and f"Home {RUN}" not in text

            stored = [t for t in api("GET", "/api/tokens")["tokens"] if t["id"] == token_ids[0]][0]
            assert [t["id"] for t in stored["default_tags"]] == [second.get("id") or second["tag"]["id"]]
            assert stored["default_folder"] is None
            check_common(page, problems, "tokens")
        finally:
            for tid in token_ids:
                api("DELETE", f"/api/tokens/{tid}")
            for tag in (first, second):
                api("DELETE", f"/api/tags/{tag.get('id') or tag['tag']['id']}")
            api("DELETE", f"/api/folders/{folder['id']}")
            api("POST", "/admin/settings", {"key": "enable_folders", "value": "true" if folders_before else "false"})
            browser.close()
