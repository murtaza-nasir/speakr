"""Browser test: the recording list and detail are revalidated by the page's own script.

The two JSON answers are sent with ``Cache-Control: private, no-store`` and an
ETag. The page keeps the last answer in memory and sends ``If-None-Match``
itself, with ``cache: 'no-store'`` on the request. This test reads, in a real
browser, the three things that arrangement relies on:

- a script that sends ``If-None-Match`` with ``cache: 'no-store'`` receives
  the 304 itself;
- a later plain request for the same address goes to the network again, so
  the answers were not kept in the HTTP cache of the browser;
- a recording opened a second time in the app is answered 304 and its
  transcript is shown from the copy the page holds.

The recording page reads the metadata answer (``?include=metadata``) when it
opens a recording; the full recording is requested only when an action needs
every segment.

It runs only with SPEAKR_BROWSER_SMOKE=1 against a running Speakr at
SPEAKR_BASE_URL, the instance of the browser smoke test.
"""

import os
import re
import sys
from urllib.parse import parse_qs, urlparse

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

pytestmark = pytest.mark.skipif(os.environ.get("SPEAKR_BROWSER_SMOKE") != "1",
                                reason="browser test; set SPEAKR_BROWSER_SMOKE=1 with Speakr running")

playwright_api = pytest.importorskip("playwright.sync_api") if os.environ.get("SPEAKR_BROWSER_SMOKE") == "1" else None

from browser_checks import PageProblems, check_common, login, precondition_unmet  # noqa: E402
from seed_recordings import TITLES  # noqa: E402
from smoke_env import SMOKE_ADMIN_PASSWORD, read_example  # noqa: E402

BASE = os.environ.get("SPEAKR_BASE_URL", "http://127.0.0.1:8899").rstrip("/")
_example = read_example()
ADMIN_EMAIL = os.environ.get("SPEAKR_SMOKE_USER", _example.get("ADMIN_EMAIL", "admin@example.com"))
ADMIN_PASSWORD = os.environ.get("SPEAKR_SMOKE_PASSWORD", SMOKE_ADMIN_PASSWORD)
SEGMENT = "[data-tv-list] [data-segment-index]"


@pytest.fixture()
def session():
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 1400, "height": 900}, locale="en-US")
        page = context.new_page()
        problems = PageProblems(page, BASE)
        login(page, BASE, ADMIN_EMAIL, ADMIN_PASSWORD)
        listing = page.request.get(f"{BASE}/api/recordings?per_page=50")
        ids = {r["title"]: r["id"] for r in (listing.json().get("recordings", []) if listing.ok else [])}
        if not all(title in ids for title in TITLES):
            browser.close()
            precondition_unmet("no seeded recordings on this instance (tests/e2e/seed_recordings.py)")
        try:
            yield page, problems, ids
        finally:
            browser.close()


PROBE = """async (url) => {
    const first = await fetch(url, { cache: 'no-store' });
    const text = await first.text();
    const etag = first.headers.get('ETag');
    const second = await fetch(url, { cache: 'no-store', headers: { 'If-None-Match': etag } });
    const secondText = await second.text();
    // A plain request afterwards: served from the HTTP cache it would transfer nothing.
    performance.clearResourceTimings();
    const third = await fetch(url);
    await third.text();
    const entry = performance.getEntriesByType('resource').filter((e) => e.name.endsWith(url)).pop();
    return {
        first: { status: first.status, cacheControl: first.headers.get('Cache-Control'), etag, length: text.length },
        second: { status: second.status, cacheControl: second.headers.get('Cache-Control'),
                  etag: second.headers.get('ETag'), length: secondText.length },
        third: { status: third.status, transferSize: entry ? entry.transferSize : null },
    };
}"""


@pytest.mark.parametrize("kind", ["detail", "list"])
def test_a_script_receives_the_304_and_the_browser_keeps_no_copy(session, kind):
    page, _problems, ids = session
    url = f"/api/recordings/{ids[TITLES[1]]}" if kind == "detail" else "/api/recordings?page=1&per_page=25"
    page.goto(f"{BASE}/")
    seen = page.evaluate(PROBE, url)
    assert seen["first"]["status"] == 200 and seen["first"]["length"] > 0, seen
    assert seen["first"]["cacheControl"] == "private, no-store", seen
    assert seen["first"]["etag"] and seen["first"]["etag"].startswith('W/"'), seen
    assert seen["second"]["status"] == 304 and seen["second"]["length"] == 0, seen
    assert seen["second"]["etag"] == seen["first"]["etag"], seen
    assert seen["second"]["cacheControl"] == "private, no-store", seen
    assert seen["third"]["status"] == 200, seen
    assert seen["third"]["transferSize"] and seen["third"]["transferSize"] > 0, seen


def test_a_recording_opened_again_is_answered_304_and_shown_in_full(session):
    page, problems, ids = session
    meeting, other = ids[TITLES[1]], ids[TITLES[0]]
    metadata_answers = []
    full_requests = []

    def is_metadata(url):
        parsed = urlparse(url)
        return (re.search(rf"/api/recordings/{meeting}$", parsed.path) is not None
                and parse_qs(parsed.query).get("include") == ["metadata"])

    def on_response(r):
        if r.request.method == "GET" and is_metadata(r.url):
            metadata_answers.append((r.status, r.request.headers.get("if-none-match")))

    def on_request(request):
        if request.method == "GET":
            parsed = urlparse(request.url)
            if re.search(rf"/api/recordings/{meeting}$", parsed.path) and not parsed.query:
                full_requests.append(request.url)

    page.on("response", on_response)
    page.on("request", on_request)
    problems.reset()

    page.goto(f"{BASE}/recordings/{meeting}")
    page.locator(SEGMENT).first.wait_for(state="visible", timeout=60000)
    segments = page.locator(SEGMENT).count()
    assert segments > 0 and metadata_answers and metadata_answers[0][0] == 200
    assert not full_requests, f"opening the recording downloaded the full record: {full_requests}"

    # Another recording, then the first one again, without leaving the page.
    def open_from_list(title, recording_id):
        with page.expect_response(re.compile(rf"/api/recordings/{recording_id}\?include=metadata$"), timeout=30000):
            page.get_by_text(title, exact=True).first.click()
        page.locator(SEGMENT).first.wait_for(state="visible", timeout=60000)

    open_from_list(TITLES[0], other)
    before = len(metadata_answers)
    open_from_list(TITLES[1], meeting)
    page.wait_for_timeout(500)
    again = metadata_answers[before:]
    assert again and again[0][0] == 304 and again[0][1], metadata_answers
    assert page.locator(SEGMENT).count() == segments
    assert not full_requests, f"the revalidated metadata was followed by a full download: {full_requests}"
    check_common(page, problems, "recording opened again")
