"""Browser test: on a shared recording, the tag dialog and the folder menu
offer only what the person may use.

Setup, through the app's own HTTP API: internal sharing and folders on, a user
B who is the admin of a group with a tag and a folder, a personal tag of B,
and the admin's seeded meeting recording shared with B with edit permission.
Without permission to re-share, B is offered the personal tag alone and has
no folder menu. With it, the group tag and the group folder are offered and
are accepted. Checked on a desktop and on a phone.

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


DESKTOP = {"viewport": {"width": 1400, "height": 900}}
PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}


class Session:
    def __init__(self, browser, email, password, view=None):
        self.context = browser.new_context(locale="en-US", **(view or DESKTOP))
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
        w = {"browser": browser, "admin": admin, "rec": ids[MEETING_TITLE],
             "names": {k: f"{k} {RUN}" for k in ("Personal", "Team", "Files")}}

        def ok(r):
            assert r.ok, f"{r.url}: {r.status} {r.text()}"
            return r.json()

        def setting(key, value):
            ok(admin.api("POST", "/admin/settings", {"key": key, "value": value, "setting_type": "boolean"}))

        def share(reshare):
            for s in ok(admin.page.request.get(f"{BASE}/api/recordings/{w['rec']}/shares-internal"))["shares"]:
                if s["user_id"] == w["user"]["id"]:
                    ok(admin.api("DELETE", f"/api/internal-shares/{s['id']}"))
            ok(admin.api("POST", f"/api/recordings/{w['rec']}/share-internal",
                         {"user_id": w["user"]["id"], "can_edit": True, "can_reshare": reshare}))
        w["share"], w["ok"] = share, ok
        setting("enable_internal_sharing", "true")
        setting("enable_folders", "true")
        name = f"e2eopt_{RUN}"
        user = {"username": name, "email": f"{name}@example.com", "password": secrets.token_urlsafe(16) + "!Aa1"}
        user["id"] = ok(admin.api("POST", "/admin/users", user))["id"]
        w["user"] = user
        group = ok(admin.api("POST", "/api/admin/groups", {"name": f"Options team {RUN}"}))
        w["group"] = group["id"] if "id" in group else group["group"]["id"]
        ok(admin.api("POST", f"/api/admin/groups/{w['group']}/members", {"user_id": user["id"], "role": "admin"}))
        b = w["b"] = Session(browser, user["email"], user["password"])
        off = {"color": "#AA3355", "auto_share_on_apply": False, "share_with_group_lead": False}
        ok(b.api("POST", "/api/tags", {"name": w["names"]["Personal"], "color": "#3355AA"}))
        ok(b.api("POST", "/api/tags", {"name": w["names"]["Team"], "group_id": w["group"], **off}))
        ok(b.api("POST", "/api/folders", {"name": w["names"]["Files"], "group_id": w["group"], **off}))
        try:
            yield w
        finally:
            admin.api("PUT", f"/api/recordings/{w['rec']}/folder", {"folder_id": None})
            admin.api("DELETE", f"/api/admin/groups/{w['group']}")
            admin.api("DELETE", f"/admin/users/{user['id']}")
            for key in ("enable_internal_sharing", "enable_folders"):
                admin.api("POST", "/admin/settings", {"key": key, "value": "", "setting_type": "boolean"})
            for s in (admin, b):
                s.context.close()
            browser.close()


def tag_dialog(s, phone):
    if phone:
        s.page.locator("[data-phone-more]:visible").first.click()
        s.page.locator('[data-phone-action="tags"]:visible').first.click()
    else:
        s.page.locator(f"button[title='{en('buttons.editTags')}']:visible").first.click()
    dialog = s.page.locator(".modal-overlay:visible").last
    dialog.wait_for(state="visible", timeout=5000)
    s.page.wait_for_timeout(500)
    return dialog


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
@pytest.mark.parametrize("reshare", [False, True], ids=["edit", "reshare"])
def test_only_usable_tags_and_folders_are_offered(world, reshare, phone):
    world["share"](reshare)
    user, names, rec = world["user"], world["names"], world["rec"]
    s = Session(world["browser"], user["email"], user["password"], PHONE if phone else DESKTOP)
    label = f"options-{'phone' if phone else 'desktop'}-{'reshare' if reshare else 'edit'}"
    try:
        page = s.page
        with page.expect_response(lambda r: r.url.endswith(f"/api/recordings/{rec}/options")):
            open_page(page, s.problems, BASE, f"/recordings/{rec}")
        page.wait_for_timeout(500)

        if phone:
            page.locator("[data-phone-more]:visible").first.click()
            page.locator('[data-phone-action="tags"]:visible').first.wait_for(timeout=5000)
            folder_button = page.locator('[data-phone-action="folder"]:visible')
        else:
            folder_button = page.locator("[data-header-folder-toggle]:visible")
        assert (folder_button.count() > 0) == reshare
        s.shot(f"{label}-menu")
        if reshare:
            folder_button.first.click()
            choice = page.locator("[data-header-folder-dropdown] button:visible, [data-phone-folder-option]:visible",
                                  has_text=names["Files"]).first
            choice.wait_for(state="visible", timeout=5000)
            s.shot(f"{label}-folders")
            with page.expect_response(lambda r: r.url.endswith(f"/api/recordings/{rec}/folder")) as moved:
                choice.click()
            assert moved.value.ok
            world["ok"](world["admin"].api("PUT", f"/api/recordings/{rec}/folder", {"folder_id": None}))
            open_page(page, s.problems, BASE, f"/recordings/{rec}")
        elif phone:
            open_page(page, s.problems, BASE, f"/recordings/{rec}")

        dialog = tag_dialog(s, phone)
        s.shot(f"{label}-tags")
        text = dialog.inner_text()
        assert names["Personal"] in text
        assert (names["Team"] in text) == reshare
        check_common(page, s.problems, label)
    finally:
        s.context.close()
