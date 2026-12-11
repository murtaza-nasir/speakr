"""Browser test of the UI theme set before the first paint (includes/ui_theme.html).

The script at the end of <head> reads the theme stored in the browser, sets
data-ui-theme on <html> and links the theme's stylesheet before the body is
parsed. window.speakrApplyUiTheme switches the theme on the open page. The
login page has no account (includes/theme_account.html writes nothing there),
so its theme is the one stored in the browser.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")

# The theme on <html> and the theme's stylesheet when the <body> element is
# added, recorded by an observer installed before any script of the page runs.
AT_BODY = """
(() => {
    const observer = new MutationObserver(() => {
        if (!document.body) return;
        const link = document.getElementById('speakr-ui-theme-css');
        window.__atBody = {theme: document.documentElement.dataset.uiTheme || null,
                           href: link ? link.getAttribute('href') : null};
        observer.disconnect();
    });
    observer.observe(document, {childList: true, subtree: true});
})();
"""

# The theme on <html> and whether the theme's stylesheet has loaded
STATE = """() => {
    const link = document.getElementById('speakr-ui-theme-css');
    const sheet = [...document.styleSheets].find((s) => link && s.ownerNode === link);
    let rules = 0;
    try { rules = sheet ? sheet.cssRules.length : 0; } catch (e) {}
    return {theme: document.documentElement.dataset.uiTheme || null,
            href: link ? link.getAttribute('href') : null, rules,
            stored: localStorage.getItem('uiTheme')};
}"""


@pytest.fixture
def page():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(locale="en-US", service_workers="block")
        context.add_init_script(AT_BODY)
        yield context.new_page()
        browser.close()


def _loaded(page, theme):
    page.wait_for_function(f"() => ({STATE})().rules > 0 && ({STATE})().theme === '{theme}'", timeout=10000)
    return page.evaluate(STATE)


def test_the_stored_theme_is_in_place_before_the_body_and_switches_without_a_reload(page):
    problems = PageProblems(page, BASE)
    page.goto(f"{BASE}/login")
    page.evaluate("() => localStorage.setItem('uiTheme', 'classic')")
    page.goto(f"{BASE}/login")

    at_body = page.evaluate("() => window.__atBody")
    assert at_body["theme"] == "classic", at_body
    assert "/css/themes/classic.css" in (at_body["href"] or ""), at_body
    assert "/css/themes/classic.css" in _loaded(page, "classic")["href"]

    page.evaluate("() => window.speakrApplyUiTheme('desk')")
    state = _loaded(page, "desk")
    assert "/css/themes/desk.css" in state["href"] and state["stored"] == "desk", state

    page.evaluate("() => window.speakrApplyUiTheme('default')")
    state = page.evaluate(STATE)
    assert (state["theme"], state["href"], state["stored"]) == ("default", None, "default"), state
    assert not problems.errors, problems.errors
    assert not problems.failed, problems.failed
