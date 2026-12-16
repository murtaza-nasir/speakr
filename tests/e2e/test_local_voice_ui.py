"""Browser test of the pages about voice embeddings computed on the server
(#826): the local_speaker_embeddings setting and its status line in
Admin > System settings, the voice space card of Admin > System statistics
with the space of the local model, and the voice counts on the Speakers tab
of the account page.

The instance of the browser tests has no speaker model, so the answer of
/admin/voice-embeddings/status is replaced in the browser by each state the
server can report, and the answer of /speakers by the counts of an
installation whose samples are in the local space. The setting itself is the
real row of the instance.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL. With SPEAKR_E2E_SHOTS set, screenshots are saved there.
"""

import json
import os
import sys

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
MODEL_PATH = "/models/campplus.onnx"
STATUS_LINE = "[data-local-voice-status]"
CARD = "#voice-embeddings"
GUIDE = "/admin-guide/model-configuration/#optional-local-speaker-embeddings"


def status(state, supported=False, spaces=()):
    """What GET /admin/voice-embeddings/status answers."""
    return {"status": "unknown", "dimension": None, "clip_version": None, "checked_at": None, "similarity": None,
            "detail": "the active connector does not return speaker embeddings" if not supported else None,
            "supported": supported, "spaces": list(spaces),
            "local": {"state": state, "enabled": state != "off", "model_path": MODEL_PATH,
                      "space_id": next((s["id"] for s in spaces if s.get("local")), None)}}


LOCAL_SPACE = {"id": 3, "dimension": 192, "created_at": "2026-11-02T09:00:00", "last_seen_at": "2026-11-02T09:00:00",
               "current": True, "legacy": False, "local": True, "sample_count": 14, "calibrated_threshold": None}
BACKEND_SPACE = {"id": 1, "dimension": 256, "created_at": "2026-03-01T09:00:00", "last_seen_at": "2026-10-30T09:00:00",
                 "current": False, "legacy": True, "local": False, "sample_count": 41, "calibrated_threshold": 0.61}


class Admin:
    def __init__(self, browser):
        self.context = browser.new_context(viewport={"width": 1400, "height": 1000}, locale="en-US")
        self.page = self.context.new_page()
        self.problems = PageProblems(self.page, BASE)
        self.answer = status("off")
        self.page.route("**/admin/voice-embeddings/status", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(self.answer)))
        login(self.page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        self.problems.reset()

    def open(self, answer, tab):
        self.answer = answer
        open_page(self.page, self.problems, BASE, "/admin")
        self.page.locator("nav.tabs button.tab", has_text=en(tab)).first.click()

    def line(self, answer):
        """The status line under the setting, for one answer of the server."""
        self.open(answer, "adminDashboard.systemSettings")
        line = self.page.locator(STATUS_LINE)
        line.wait_for(state="visible", timeout=15000)
        line.scroll_into_view_if_needed()
        return line

    def csrf(self):
        return self.page.locator("meta[name=csrf-token]").first.get_attribute("content") or ""

    def api(self, method, path, data=None):
        headers = {"X-CSRFToken": self.csrf(), "Content-Type": "application/json"}
        return self.page.request.fetch(f"{BASE}{path}", method=method, headers=headers,
                                       data=json.dumps(data) if data is not None else None)

    def shot(self, name, locator=None):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            (locator or self.page).screenshot(path=os.path.join(SHOTS, f"local-voice-{name}.png"))

    def close(self):
        self.context.close()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def admin(browser):
    session = Admin(browser)
    yield session
    session.close()


def _setting_card(page):
    return page.locator("div.shadow-sm", has=page.locator(STATUS_LINE)).last


def test_the_setting_is_listed_with_its_description_and_the_state_in_words(admin):
    page = admin.page
    line = admin.line(status("active"))
    card = _setting_card(page)
    assert "local_speaker_embeddings" in card.inner_text()
    assert en("adminDashboard.settings.localSpeakerEmbeddingsDesc") in card.inner_text()
    assert line.get_attribute("data-state") == "active"
    assert line.inner_text().strip() == en("adminDashboard.localVoice.active")
    assert line.locator("a").count() == 0
    # The setting is listed beside the other speaker setting.
    keys = page.locator("div.space-y-4 > div.shadow-sm h4").all_inner_texts()
    assert "match_speakers_across_chunks" in keys and "local_speaker_embeddings" in keys
    # The word of a switch keeps its place beside a long description: it is
    # not drawn under the edit button.
    for key in ("local_speaker_embeddings", "match_speakers_across_chunks"):
        row = page.locator("div.space-y-4 > div.shadow-sm", has=page.locator("h4", has_text=key)).first
        gap = row.evaluate("""el => el.querySelector('button').getBoundingClientRect().left
                                    - el.querySelector('.whitespace-nowrap').getBoundingClientRect().right""")
        assert gap >= 0, f"{key}: the value overlaps the edit button by {-gap:.0f}px"
    admin.shot("setting-active", card)
    check_common(page, admin.problems, "/admin")


@pytest.mark.parametrize("state,key", [
    ("off", "off"),
    ("package_missing", "packageMissing"),
    ("model_missing", "modelMissing"),
    ("model_invalid", "modelInvalid"),
    ("model_load_failed", "modelLoadFailed"),
])
def test_an_inactive_state_names_its_cause(admin, state, key):
    line = admin.line(status(state))
    text = line.inner_text()
    assert en(f"adminDashboard.localVoice.{key}").replace("{{path}}", MODEL_PATH) in text
    assert "{{" not in text
    if state == "off":
        assert line.locator("a").count() == 0
    else:
        link = line.locator("a")
        assert link.inner_text().strip() == en("adminDashboard.localVoice.guide")
        assert link.get_attribute("href").endswith(GUIDE) and link.get_attribute("target") == "_blank"
    if state in ("off", "model_missing"):
        admin.shot(f"setting-{state.replace('_', '-')}", _setting_card(admin.page))
    assert not admin.problems.errors, admin.problems.errors


@pytest.mark.parametrize("state", ["off", "active"])
def test_a_service_with_embeddings_of_its_own_makes_the_switch_without_effect(admin, state):
    """A WhisperX installation: the line says where the embeddings come from,
    with the switch on or off."""
    line = admin.line(status(state, supported=True, spaces=[dict(BACKEND_SPACE, current=True)]))
    assert line.get_attribute("data-state") == "service"
    assert line.inner_text().strip() == en("adminDashboard.localVoice.service")
    assert line.locator("a").count() == 0
    if state == "off":
        admin.shot("setting-service", _setting_card(admin.page))


def test_the_space_card_shows_the_local_space_for_a_service_without_vectors(admin):
    page = admin.page
    admin.open(status("active", spaces=[BACKEND_SPACE, LOCAL_SPACE]), "adminDashboard.systemStatistics")
    card = page.locator(CARD)
    card.wait_for(state="visible", timeout=15000)
    card.scroll_into_view_if_needed()
    text = card.inner_text()
    assert en("adminDashboard.voiceEmbedding.localHelp") in text
    # Nothing of the backend check: no verdict, no probe, no reference to reset.
    for key in ("statusUnknown", "help", "checkNow", "rebaseline"):
        assert en(f"adminDashboard.voiceEmbedding.{key}") not in text, key
    assert "does not return speaker embeddings" not in text
    rows = card.locator("tbody tr")
    assert rows.count() == 2
    local = rows.nth(1)
    assert local.locator("[data-voice-space-local]").inner_text().strip() == en("adminDashboard.voiceEmbedding.localModel")
    assert en("adminDashboard.voiceEmbedding.current") in local.inner_text()
    assert rows.nth(0).locator("[data-voice-space-local]").count() == 0
    assert en("adminDashboard.voiceEmbedding.current") not in rows.nth(0).inner_text()
    # "Last seen" is the last check of a backend: empty for the local model.
    assert local.locator("td").last.inner_text().strip() == ""
    assert rows.nth(0).locator("td").last.inner_text().strip() != ""
    admin.shot("space-card", card)
    check_common(page, admin.problems, "/admin")


def test_the_space_card_is_hidden_without_vectors_of_any_kind(admin):
    admin.open(status("model_missing"), "adminDashboard.systemStatistics")
    admin.page.wait_for_timeout(800)
    assert admin.page.locator(CARD).count() == 0


def test_the_card_of_a_service_with_vectors_marks_a_local_space_too(admin):
    page = admin.page
    answer = status("off", supported=True, spaces=[dict(BACKEND_SPACE, current=True), dict(LOCAL_SPACE, current=False)])
    answer["status"] = "ok"
    admin.open(answer, "adminDashboard.systemStatistics")
    card = page.locator(CARD)
    card.wait_for(state="visible", timeout=15000)
    assert en("adminDashboard.voiceEmbedding.statusOk") in card.inner_text()
    assert en("adminDashboard.voiceEmbedding.checkNow") in card.inner_text()
    card.locator("details summary").click()
    assert card.locator("[data-voice-space-local]").count() == 1


def test_the_speakers_tab_counts_local_samples_as_the_users_own(browser):
    """current_space_samples is what the card shows, and "from another model"
    appears only for a sample of another space."""
    context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
    page = context.new_page()
    problems = PageProblems(page, BASE)
    speakers = [
        {"id": 901, "name": "Dana Reyes", "use_count": 4, "created_at": "2026-03-01T10:00:00",
         "last_used": "2026-03-05T10:00:00", "embedding_count": 3, "confidence_score": 0.8,
         "voice": {"sample_count": 3, "current_space_samples": 3, "variant_count": 1, "other_space_samples": 0}},
        {"id": 902, "name": "Omar Haddad", "use_count": 2, "created_at": "2026-03-02T10:00:00",
         "last_used": "2026-03-02T11:00:00", "embedding_count": 3, "confidence_score": 0.6,
         "voice": {"sample_count": 3, "current_space_samples": 1, "variant_count": 1, "other_space_samples": 2}},
    ]
    page.route("**/speakers", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(speakers)) if route.request.method == "GET"
        else route.fallback())
    try:
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        open_page(page, problems, BASE, "/account", settle_ms=800)
        page.locator("#tab-speakers").click()
        page.locator("#speakersTabGrid [data-speaker-id]").first.wait_for(state="visible", timeout=15000)
        summaries = page.locator("#speakersTabGrid .voice-summary-text").all_inner_texts()
        other = en("voiceProfiles.otherModel").replace("{{count}}", "2")
        assert summaries[0].strip() == en("voiceProfiles.samplesPlural").replace("{{count}}", "3")
        assert summaries[1].strip() == en("voiceProfiles.samples").replace("{{count}}", "1") + " · " + other
        assert not problems.errors, problems.errors
    finally:
        context.close()
