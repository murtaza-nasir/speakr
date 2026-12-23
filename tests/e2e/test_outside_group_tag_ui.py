"""Browser test: the owner of a recording sees and removes a group tag of a
group the owner is not in.

Setup, through the app's own HTTP API: internal sharing on, a user B, a
group with B as its admin (the seeded admin is not a member), a group tag of
that group made by B, a share of the admin's seeded meeting recording with B
(edit and re-share, which a group tag needs), and the tag put on the recording by B. The admin then opens the
recording list and the recording: the tag shows as a marked chip in the
list row and in the recording's tags, and the Edit Tags dialog removes it
through DELETE /api/recordings/<id>/tags/<tag id>. Afterwards the tag, the
group, the user and the setting are removed or restored.

Each step fails on a JavaScript error, a same-origin response of 400 or
higher, and template text left in the page (tests/e2e/browser_checks.py).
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

from browser_checks import PageProblems, check_common, en, login, open_page, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS")
MEETING_TITLE = TITLES[1]
RUN = secrets.token_hex(3)
TAG_NAME = f"Outside {RUN}"


class Session:
    def __init__(self, browser, email, password):
        self.context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        login(self.page, BASE, email, password)
        self.problems.reset()

    def api(self, method, path, data=None):
        token = self.page.locator("meta[name=csrf-token]").first.get_attribute("content")
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers={"X-CSRFToken": token}, data=data)

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.page.wait_for_timeout(300)
            self.page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))


@pytest.fixture(scope="module")
def world():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        admin = Session(browser, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = admin.page.request.get(f"{BASE}/api/recordings?per_page=50")
        ids = {r["title"]: r["id"] for r in (listing.json().get("recordings", []) if listing.ok else [])}
        if MEETING_TITLE not in ids:
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        w = {"admin": admin, "rec": ids[MEETING_TITLE]}
        r = admin.api("POST", "/admin/settings",
                      {"key": "enable_internal_sharing", "value": "true", "setting_type": "boolean"})
        assert r.ok, f"sharing setting: {r.status} {r.text()}"
        username = f"e2eout_{RUN}"
        user = {"username": username, "email": f"{username}@example.com", "password": secrets.token_urlsafe(16) + "!Aa1"}
        r = admin.api("POST", "/admin/users", user)
        assert r.status == 201, f"user: {r.status} {r.text()}"
        user["id"] = r.json()["id"]
        w["user"] = user
        r = admin.api("POST", "/api/admin/groups", {"name": f"Outside team {RUN}"})
        assert r.status == 201, f"group: {r.status} {r.text()}"
        w["group"] = r.json()["id"] if "id" in r.json() else r.json()["group"]["id"]
        r = admin.api("POST", f"/api/admin/groups/{w['group']}/members", {"user_id": user["id"], "role": "admin"})
        assert r.status == 201, f"member: {r.status} {r.text()}"
        r = admin.api("POST", f"/api/recordings/{w['rec']}/share-internal",
                      {"user_id": user["id"], "can_edit": True, "can_reshare": True})
        assert r.ok, f"share: {r.status} {r.text()}"
        b = Session(browser, user["email"], user["password"])
        w["b"] = b
        r = b.api("POST", "/api/tags", {"name": TAG_NAME, "color": "#AA3355", "group_id": w["group"],
                                        "auto_share_on_apply": False, "share_with_group_lead": False})
        assert r.status in (200, 201), f"tag: {r.status} {r.text()}"
        body = r.json()
        w["tag"] = (body.get("tag") or body)["id"]
        r = b.api("POST", f"/api/recordings/{w['rec']}/tags", {"tag_id": w["tag"]})
        assert r.ok, f"tag on recording: {r.status} {r.text()}"
        try:
            yield w
        finally:
            b.api("DELETE", f"/api/recordings/{w['rec']}/tags/{w['tag']}")
            b.api("DELETE", f"/api/tags/{w['tag']}")
            admin.api("DELETE", f"/api/admin/groups/{w['group']}")
            admin.api("DELETE", f"/admin/users/{user['id']}")
            admin.api("POST", "/admin/settings",
                      {"key": "enable_internal_sharing", "value": "", "setting_type": "boolean"})
            for s in (admin, b):
                s.context.close()
            browser.close()


def test_the_owner_sees_the_tag_marked_in_the_list_and_the_recording(world):
    admin = world["admin"]
    page = admin.page
    open_page(page, admin.problems, BASE, f"/recordings/{world['rec']}")
    row = page.locator(f'[data-recording-id="{world["rec"]}"]').first
    row.wait_for(state="visible", timeout=30000)
    chip = row.locator(".chip", has_text=TAG_NAME).first
    chip.wait_for(state="visible", timeout=10000)
    # Marked like a share-reason tag: a span with the share mark, not a filter button
    assert chip.evaluate("el => el.tagName") == "SPAN"
    assert chip.locator(".chip__shared").count() == 1
    assert page.locator(".chip", has_text=TAG_NAME).count() >= 2, "the tag is missing from the recording's tags"
    admin.shot("outside-tag-list-and-detail")
    check_common(page, admin.problems, "outside group tag shown")


def test_the_owner_removes_the_tag_in_the_edit_tags_dialog(world):
    admin = world["admin"]
    page = admin.page
    open_page(page, admin.problems, BASE, f"/recordings/{world['rec']}")
    edit = page.locator(f"button[title='{en('buttons.editTags')}']:visible").first
    edit.wait_for(state="visible", timeout=30000)
    edit.click()
    dialog = page.locator(".modal-overlay:visible").last
    dialog.wait_for(state="visible", timeout=5000)
    remove = dialog.locator(f'button[aria-label*="{TAG_NAME}"]').first
    remove.wait_for(state="visible", timeout=5000)
    admin.shot("outside-tag-edit-dialog")
    with page.expect_response(lambda r: r.url.endswith(f"/api/recordings/{world['rec']}/tags/{world['tag']}")
                              and r.request.method == "DELETE") as resp:
        remove.click()
    assert resp.value.ok, f"remove: {resp.value.status}"
    page.wait_for_function(
        "(name) => ![...document.querySelectorAll('.modal-overlay')].some(el => el.innerText.includes(name))",
        arg=TAG_NAME, timeout=5000)
    tags = page.request.get(f"{BASE}/api/recordings/{world['rec']}").json()["tags"]
    assert world["tag"] not in [t["id"] for t in tags]
    check_common(page, admin.problems, "outside group tag removed")
