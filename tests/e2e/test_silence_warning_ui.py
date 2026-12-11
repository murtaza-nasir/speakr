"""Browser test of the warning when a recording picks up no sound (#706).

A user recorded an hour of silence: the input was set up wrong, and the
empty bars of the visualizer were easy to miss. The in-app recorder now
shows a warning under the visualizer once a source has had no sound for
10 seconds, per source with the microphone and the system audio; the
offline recorder shows a small level meter and the same warning.

The sources are synthetic: an init script answers getUserMedia with an
oscillator's track, and replaces the audio track of Chromium's fake screen
share (FAKE_MEDIA) with another one. The gain of each is 0 (a dead input,
the reported case) or 0.1 (sound), and the test changes it while
recording through window.__silSet(source, gain). The delay is the real
10 s in one test; the others shorten it with
window.__SPEAKR_SILENCE_DELAY_MS.

Covered:

1. The in-app recorder, microphone, a dead input: no warning before 10 s,
   the warning after it (in a polite live region), gone when sound
   returns.
2. With sound: no warning.
3. Pause and resume: the warning goes at the pause, and the count starts
   again at the resume.
4. Microphone and system audio: the warning names the silent source, in
   light and dark, at desktop and phone width, under the visualizers.
5. The offline recorder: the level meter while recording, the warning of
   a dead microphone, gone when sound returns; with both sources the
   warning names the system audio; light and dark, desktop and phone.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test. With
SPEAKR_E2E_SHOTS set, screenshots are saved there.
"""

import json
import os
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import en, login  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SHOTS = os.environ.get("SPEAKR_E2E_SHOTS", "")

# Chromium's fake capture, and AudioContexts that run without a click.
LAUNCH_ARGS = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
               "--autoplay-policy=no-user-gesture-required"]
WAIT = 20000
SHORT_DELAY_MS = 2000
SOUND = 0.1
DESKTOP = {"width": 1400, "height": 900}
PHONE = {"width": 390, "height": 844}

MIC_WARNING = '#recordingSilenceWarnings [data-silent-source="microphone"]'
SYSTEM_WARNING = '#recordingSilenceWarnings [data-silent-source="system"]'

# The synthetic sources. One AudioContext; one oscillator and gain per
# track. getUserMedia for audio alone gets a 'mic' track; a screen share
# keeps Chromium's fake video and gets a 'system' track for its audio.
SOURCES = """(config) => {
    const gains = { mic: [], system: [] };
    const level = { mic: config.mic, system: config.system };
    if (config.delayMs) window.__SPEAKR_SILENCE_DELAY_MS = config.delayMs;
    let ac = null;
    const track = (name) => {
        ac = ac || new AudioContext();
        if (ac.state === 'suspended') ac.resume();
        const osc = ac.createOscillator();
        osc.frequency.value = 330;
        const gain = ac.createGain();
        gain.gain.value = level[name];
        const dest = ac.createMediaStreamDestination();
        osc.connect(gain).connect(dest);
        osc.start();
        gains[name].push(gain);
        return dest.stream.getAudioTracks()[0];
    };
    window.__silSet = (name, value) => {
        level[name] = value;
        for (const gain of gains[name]) gain.gain.value = value;
    };
    const md = navigator.mediaDevices;
    if (!md) return;
    const userMedia = md.getUserMedia.bind(md);
    md.getUserMedia = async (c) => (c && c.audio && !c.video ? new MediaStream([track('mic')]) : userMedia(c));
    if (md.getDisplayMedia) {
        const displayMedia = md.getDisplayMedia.bind(md);
        md.getDisplayMedia = async (c) => {
            const stream = await displayMedia(c);
            for (const t of stream.getAudioTracks()) { stream.removeTrack(t); t.stop(); }
            stream.addTrack(track('system'));
            return stream;
        };
    }
}"""


@pytest.fixture(scope="module")
def pw():
    with playwright_api.sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def browser(pw):
    instance = pw.chromium.launch(args=LAUNCH_ARGS)
    yield instance
    instance.close()


@pytest.fixture(scope="module")
def admin_cookies(browser):
    """One sign-in through the form for the whole file (sign-ins are rate limited)."""
    ctx = browser.new_context(locale="en-US")
    page = ctx.new_page()
    login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
    cookies = ctx.cookies()
    ctx.close()
    return cookies


def set_account_dark(page, dark):
    token = page.request.get(f"{BASE}/api/csrf-token").json()["csrf_token"]
    response = page.request.post(f"{BASE}/api/user/preferences", data=json.dumps({"dark_mode": dark}),
                                 headers={"X-CSRFToken": token, "Content-Type": "application/json"})
    assert response.ok, f"could not save the dark mode: HTTP {response.status}"


@pytest.fixture(scope="module", autouse=True)
def account_mode(browser, admin_cookies):
    """The account's dark mode as this file found it, put back when it ends."""
    ctx = browser.new_context(locale="en-US", color_scheme="light")
    ctx.add_cookies(admin_cookies)
    page = ctx.new_page()
    page.goto(f"{BASE}/")
    page.wait_for_load_state("load")
    saved = page.evaluate("() => document.documentElement.classList.contains('dark')")
    yield
    set_account_dark(page, saved)
    ctx.close()


@pytest.fixture
def make_page(browser, admin_cookies):
    """A signed-in page in a profile of its own with the synthetic sources."""
    contexts = []

    def make(mic=0.0, system=SOUND, delay_ms=SHORT_DELAY_MS, dark=False, viewport=DESKTOP):
        ctx = browser.new_context(viewport=viewport, locale="en-US", permissions=["microphone"],
                                  color_scheme="dark" if dark else "light")
        contexts.append(ctx)
        ctx.add_cookies(admin_cookies)
        config = json.dumps({"mic": mic, "system": system, "delayMs": delay_ms})
        ctx.add_init_script(f"({SOURCES})({config});")
        page = ctx.new_page()
        # The mode saved with the account replaces the browser's on every
        # signed-in page, and other files leave it set: save the one wanted.
        set_account_dark(page, dark)
        page.on("dialog", lambda d: d.accept())
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.js_errors = errors
        return ctx, page

    yield make
    for ctx in contexts:
        try:
            ctx.set_offline(False)
        finally:
            ctx.close()


def shot(page, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        page.screenshot(path=os.path.join(SHOTS, f"silence-{name}.png"), full_page=True)


def open_app(page):
    page.goto(f"{BASE}/")
    page.wait_for_load_state("load")
    assert "/login" not in page.url, "the session of this test file has ended"
    page.wait_for_function("() => !!document.querySelector('[data-v-app]')", timeout=WAIT)
    page.wait_for_function("() => !document.documentElement.classList.contains('app-loading')", timeout=WAIT)


def start_in_app(page, source="microphone"):
    """Start the in-app recorder with a source: 'microphone', 'system' or 'both'."""
    open_app(page)
    page.locator(f'button.header-action[aria-label="{en("nav.newRecording")}"]:visible').first.click()
    page.locator("#upload-tab-record").click()
    label = {"microphone": "recording.microphone", "system": "recording.systemAudio",
             "both": "recording.microphoneAndSystem"}[source]
    page.locator('#upload-panel-record [role="radio"]', has_text=en(label)).first.click()
    page.locator(".modal-footer button", has_text=en("buttons.startRecording")).click()
    page.locator("button", has_text=en("recording.stopRecording")).first.wait_for(state="visible", timeout=WAIT)
    page.wait_for_function("() => !!document.getElementById('recordingSilenceWarnings')", timeout=WAIT)


def stop_and_discard(page):
    page.locator("button", has_text=en("recording.stopRecording")).first.click()
    discard = page.locator("button", has_text=en("help.discard")).first
    discard.wait_for(state="visible", timeout=WAIT)
    discard.click()
    confirm = page.locator("[data-app-dialog-confirm]")
    try:
        confirm.wait_for(state="visible", timeout=3000)
        confirm.click()
    except Exception:
        pass  # no question asked


def warnings(page):
    return page.evaluate("""() => [...document.querySelectorAll('#recordingSilenceWarnings [data-silent-source]')]
        .map((el) => el.dataset.silentSource)""")


def wait_warning(page, selector, timeout=WAIT):
    page.locator(selector).wait_for(state="visible", timeout=timeout)


def layout(page):
    """No horizontal scroll; the warnings below the visualizer(s), inside the view."""
    return page.evaluate("""() => {
        const region = document.getElementById('recordingSilenceWarnings');
        const canvas = [...region.parentElement.querySelectorAll('canvas')].map((el) => el.getBoundingClientRect());
        const bottom = Math.max(...canvas.map((r) => r.bottom));
        const boxes = [...document.querySelectorAll('#recordingSilenceWarnings [data-silent-source]')]
            .map((el) => el.getBoundingClientRect());
        return {
            scroll: document.scrollingElement.scrollWidth - window.innerWidth,
            below: boxes.every((r) => r.top >= bottom),
            inside: boxes.every((r) => r.left >= 0 && r.right <= window.innerWidth + 0.5 && r.height > 0),
            overlap: boxes.some((a, i) => boxes.some((b, j) => i < j && a.bottom > b.top && b.bottom > a.top)),
            dark: document.documentElement.classList.contains('dark'),
        };
    }""")


# ---- 1-3: the in-app recorder, one source -------------------------------------------

def test_a_dead_microphone_is_reported_after_ten_seconds_and_cleared_by_sound(make_page):
    _, page = make_page(mic=0.0, delay_ms=None)
    start_in_app(page)
    region = page.locator("#recordingSilenceWarnings")
    assert region.get_attribute("role") == "status" and region.get_attribute("aria-live") == "polite"
    started = time.monotonic()
    page.wait_for_timeout(7000)
    assert warnings(page) == [], "the warning showed before 10 s"
    wait_warning(page, MIC_WARNING, timeout=9000)
    shown_after = time.monotonic() - started
    assert 9 <= shown_after <= 16, shown_after
    assert page.locator(MIC_WARNING).inner_text().strip() == en("recording.noSoundMicrophone")
    assert warnings(page) == ["microphone"]
    shot(page, "app-mic-desktop-light")
    look = layout(page)
    assert look["scroll"] <= 0 and look["below"] and look["inside"], look

    page.evaluate(f"() => window.__silSet('mic', {SOUND})")
    page.locator(MIC_WARNING).wait_for(state="detached", timeout=3000)
    stop_and_discard(page)
    assert page.js_errors == [], page.js_errors


def test_a_microphone_with_sound_shows_no_warning(make_page):
    _, page = make_page(mic=SOUND)
    start_in_app(page)
    page.wait_for_timeout(SHORT_DELAY_MS + 3000)
    assert warnings(page) == []
    stop_and_discard(page)
    assert page.js_errors == [], page.js_errors


def test_pause_clears_the_warning_and_resume_counts_again(make_page):
    _, page = make_page(mic=0.0)
    start_in_app(page)
    wait_warning(page, MIC_WARNING)
    page.locator("button", has_text=en("recording.pauseRecording")).first.click()
    page.locator(MIC_WARNING).wait_for(state="detached", timeout=3000)
    page.wait_for_timeout(SHORT_DELAY_MS + 1000)
    assert warnings(page) == [], "the warning came back while paused"
    page.locator("button", has_text=en("recording.resumeRecording")).first.click()
    page.wait_for_timeout(SHORT_DELAY_MS // 2)
    assert warnings(page) == [], "the warning came back at once after the resume"
    wait_warning(page, MIC_WARNING)
    stop_and_discard(page)
    assert page.js_errors == [], page.js_errors


def test_a_dead_microphone_at_phone_width(make_page):
    _, page = make_page(mic=0.0)
    start_in_app(page)
    page.set_viewport_size(PHONE)
    wait_warning(page, MIC_WARNING)
    page.wait_for_timeout(300)
    shot(page, "app-mic-phone-light")
    look = layout(page)
    assert look["scroll"] <= 0 and look["below"] and look["inside"], look
    stop_and_discard(page)


# ---- 4: microphone and system audio ----------------------------------------------------

@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_both_sources_name_the_silent_one(make_page, dark):
    _, page = make_page(mic=SOUND, system=0.0, dark=dark)
    start_in_app(page, "both")
    wait_warning(page, SYSTEM_WARNING)
    page.wait_for_timeout(SHORT_DELAY_MS + 500)
    assert warnings(page) == ["system"], "only the silent source is named"
    assert page.locator(SYSTEM_WARNING).inner_text().strip() == en("recording.noSoundSystem")
    mode = "dark" if dark else "light"
    look = layout(page)
    assert look["dark"] == dark and look["scroll"] <= 0 and look["below"] and look["inside"], look
    shot(page, f"app-both-system-desktop-{mode}")

    # Both silent: two warnings, the microphone first.
    page.evaluate("() => window.__silSet('mic', 0)")
    wait_warning(page, MIC_WARNING)
    assert warnings(page) == ["microphone", "system"]
    look = layout(page)
    assert look["below"] and look["inside"] and not look["overlap"], look
    shot(page, f"app-both-two-desktop-{mode}")
    page.set_viewport_size(PHONE)
    page.wait_for_timeout(400)
    look = layout(page)
    assert look["scroll"] <= 0 and look["below"] and look["inside"] and not look["overlap"], look
    shot(page, f"app-both-two-phone-{mode}")

    # Sound back on the system audio: its warning goes, the microphone's stays.
    page.evaluate(f"() => window.__silSet('system', {SOUND})")
    page.locator(SYSTEM_WARNING).wait_for(state="detached", timeout=3000)
    assert warnings(page) == ["microphone"]
    page.set_viewport_size(DESKTOP)
    stop_and_discard(page)
    assert page.js_errors == [], page.js_errors


# ---- 5: the offline recorder -----------------------------------------------------------

RECORDER_CACHED = """async () => {
    if (!navigator.serviceWorker.controller) return false;
    const v = new URL(navigator.serviceWorker.controller.scriptURL).searchParams.get('v');
    const cache = await caches.open('speakr-static-' + v);
    const has = async (path) => !!(await cache.match(path + '?v=' + encodeURIComponent(v), { ignoreVary: true }));
    return !!localStorage.getItem('speakr.offlineRecorder')
        && (await has('/static/offline-recorder.html')) && (await has('/static/js/modules/utils/silence-monitor.js'))
        && (await has('/static/locales/en.json'));
}"""


def until(page, script, timeout=WAIT, what=""):
    deadline = time.monotonic() + timeout / 1000
    while not page.evaluate(script):
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what or script[:80]}")
        page.wait_for_timeout(300)


def open_offline_recorder(ctx, page):
    """The app once online (the worker keeps the recorder), then the browser offline."""
    open_app(page)
    until(page, RECORDER_CACHED, what="the recorder's files in the cache")
    ctx.set_offline(True)
    page.goto(f"{BASE}/")
    page.wait_for_load_state("load")
    page.wait_for_function("() => document.body.dataset.orReady === 'recorder'", timeout=WAIT)


def offline_state(page):
    return page.evaluate("""() => {
        const rows = [...document.querySelectorAll('[data-or-level]')].filter((el) => !el.hidden);
        const notes = [...document.querySelectorAll('[data-or-silence]')].filter((el) => !el.hidden);
        const card = document.querySelector('.or-card').getBoundingClientRect();
        const level = document.getElementById('or-level');
        const scale = (el) => {
            const m = getComputedStyle(el.querySelector('.or-level-bar')).transform;
            return m === 'none' ? 0 : parseFloat(m.split('(')[1]);
        };
        return {
            meterShown: !level.hidden,
            rows: rows.map((el) => el.dataset.orLevel),
            levels: rows.map(scale),
            notes: notes.map((el) => el.dataset.orSilence),
            texts: notes.map((el) => el.textContent),
            role: document.getElementById('or-silence').getAttribute('role'),
            scroll: document.scrollingElement.scrollWidth - window.innerWidth,
            inside: notes.every((el) => {
                const r = el.getBoundingClientRect();
                return r.left >= card.left && r.right <= card.right + 0.5;
            }),
            dark: document.documentElement.classList.contains('dark'),
        };
    }""")


def offline_stop(page):
    page.locator("#or-stop").click()
    page.wait_for_function(f"() => document.getElementById('or-status').textContent === {json.dumps(en('offlineRecorder.saved'))}",
                           timeout=WAIT)


@pytest.mark.parametrize("dark", [False, True], ids=["light", "dark"])
def test_the_offline_recorder_shows_the_level_and_the_warning(make_page, dark):
    ctx, page = make_page(mic=0.0, dark=dark)
    open_offline_recorder(ctx, page)
    mode = "dark" if dark else "light"
    for viewport, width in ((DESKTOP, "desktop"), (PHONE, "phone")):
        page.set_viewport_size(viewport)
        page.evaluate("() => window.__silSet('mic', 0)")
        page.locator("#or-record").click()
        page.locator("#or-stop").wait_for(state="visible", timeout=WAIT)
        state = offline_state(page)
        assert state["meterShown"] and state["rows"] == ["microphone"] and state["notes"] == [], state
        assert state["role"] == "status"
        page.locator('[data-or-silence="microphone"]').wait_for(state="visible", timeout=WAIT)
        state = offline_state(page)
        assert state["notes"] == ["microphone"] and state["texts"] == [en("offlineRecorder.noSoundMicrophone")], state
        assert state["levels"] == [0], state
        assert state["dark"] == dark and state["scroll"] <= 0 and state["inside"], state
        shot(page, f"offline-mic-{width}-{mode}")

        # Sound returns: the note goes and the bar moves.
        page.evaluate(f"() => window.__silSet('mic', {SOUND})")
        page.locator('[data-or-silence="microphone"]').wait_for(state="hidden", timeout=3000)
        page.wait_for_timeout(300)
        state = offline_state(page)
        assert state["notes"] == [] and state["levels"][0] > 0.3, state
        shot(page, f"offline-sound-{width}-{mode}")
        offline_stop(page)
        state = offline_state(page)
        assert not state["meterShown"] and state["notes"] == [], state
    assert page.js_errors == [], page.js_errors


def test_the_offline_recorder_names_silent_system_audio(make_page):
    ctx, page = make_page(mic=SOUND, system=0.0)
    open_offline_recorder(ctx, page)
    page.locator('[data-or-mode="both"]').click()
    page.locator("#or-record").click()
    page.locator("#or-stop").wait_for(state="visible", timeout=WAIT)
    page.locator('[data-or-silence="system"]').wait_for(state="visible", timeout=WAIT)
    page.wait_for_timeout(SHORT_DELAY_MS + 500)
    state = offline_state(page)
    assert state["rows"] == ["microphone", "system"], state
    assert state["notes"] == ["system"] and state["texts"] == [en("offlineRecorder.noSoundSystem")], state
    assert state["levels"][0] > 0.3 and state["levels"][1] == 0, state
    shot(page, "offline-both-system-desktop-light")
    offline_stop(page)
    assert page.js_errors == [], page.js_errors
