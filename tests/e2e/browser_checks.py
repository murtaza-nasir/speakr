"""Checks shared by the browser tests in this directory.

- ``PageProblems`` collects, for the page open in a tab, every same-origin
  response with status 400 or higher that the step does not expect, every
  JavaScript error and every request for the Tailwind Play CDN build.
- ``check_common`` fails on those, on template text left in the page
  (``${`` or ``{{``) and on Tailwind utilities that are not applied.
- ``login`` signs in through the login form.
- ``open_page`` opens a path after leaving the previous page.
- ``precondition_unmet`` stops a test whose instance lacks what
  run_speakr.py provides (the seeded recordings, Inquire, public links):
  a skip on another instance, a failure with SPEAKR_E2E_STRICT=1 (CI).

Console messages that are not failures (documented allowlist):
- messages from browser extensions (chrome-extension://);
- "Failed to load resource": the browser's echo of a failed response, which
  is already reported with its URL by the response check.
"""

import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

IGNORED_CONSOLE = (re.compile(r"chrome-extension://"), re.compile(r"Failed to load resource"))
PLAY_CDN = re.compile(r"tailwind\.min\.js|cdn\.tailwindcss\.com")




def fetch_unconditional(route):
    """Fetch an intercepted request without its If-None-Match header.

    The web app revalidates the recording list and the recording detail with
    an ETag, and a 304 has no body a test could rewrite. Without the header
    the server answers 200 every time, so what an interceptor changes in the
    body reaches the page on every request, also when the change differs
    from the one made on the request before.
    """
    headers = {name: value for name, value in route.request.headers.items()
               if name.lower() != "if-none-match"}
    return route.fetch(headers=headers)


def metadata_patch(fields):
    """A recording patch as the metadata answer of GET /api/recordings/<id>?include=metadata carries it.

    The metadata answer has no transcript bodies, only whether each exists.
    """
    out = dict(fields)
    for key, flag in (("transcription", "has_transcription"),
                      ("transcription_translation", "has_transcription_translation")):
        if key in out:
            out[flag] = bool(out.pop(key))
    return out


def transcript_answer(source, query=None):
    """The answer of GET /api/v1/recordings/<id>/transcript?format=json for a stored transcript value.

    `source` is the stored transcript (a JSON segment list or plain text);
    `query` is the parsed query string of the request (start, end, max_segments).
    """
    query = query or {}
    try:
        raw = json.loads(source) if isinstance(source, str) else source
    except (TypeError, ValueError):
        raw = None
    if not isinstance(raw, list):
        return {"format": "json", "kind": "plain", "segments": [],
                "raw": "" if source is None else str(source)}
    canonical = []
    for index, segment in enumerate(raw):
        if not isinstance(segment, dict):
            continue
        text = segment.get("sentence")
        if text is None:
            text = segment.get("text", "")
        text = "" if text is None else str(text)
        speaker = segment.get("speaker") or None
        canonical.append({
            "index": index, "speaker": speaker,
            "speaker_label": segment.get("speaker_label") or speaker,
            "speaker_id": segment.get("speaker_id"),
            "text": text, "sentence": text,
            "start_time": segment.get("start_time", segment.get("start")),
            "end_time": segment.get("end_time", segment.get("end")),
        })

    def number(name):
        value = query.get(name, [None])[0]
        if value is None or value == "":
            return None
        try:
            return float(value)
        except ValueError:
            return None

    start, end = number("start"), number("end")
    max_segments = query.get("max_segments", [None])[0]
    try:
        max_segments = int(max_segments) if max_segments is not None else None
    except ValueError:
        max_segments = None
    picked = []
    for segment in canonical:
        s_time = segment["start_time"]
        e_time = segment["end_time"] if segment["end_time"] is not None else s_time
        if start is not None and (e_time is None or e_time < start):
            continue
        if end is not None and (s_time is None or s_time > end):
            continue
        picked.append(segment)
    next_start = None
    if max_segments is not None and len(picked) > max_segments:
        next_start = picked[max_segments]["start_time"]
        picked = picked[:max_segments]
    body = {"format": "json", "kind": "segments", "segments": picked}
    if next_start is not None:
        body["next_start"] = next_start
    return body


def precondition_unmet(message):
    """Stop the test: the instance lacks what run_speakr.py gives it.

    An instance that run_speakr.py started has the seeded recordings
    (seed_recordings.py), Inquire and public links. A test run against
    another instance, such as a developer's own, skips the tests that need
    them. With SPEAKR_E2E_STRICT=1, as in CI, where the instance is always
    started by run_speakr.py, a missing precondition is a regression (a
    listing, permission or seed fault) and the test fails with the message.
    """
    if os.environ.get("SPEAKR_E2E_STRICT") == "1":
        pytest.fail(f"{message} (SPEAKR_E2E_STRICT=1: the instance must provide it)", pytrace=False)
    pytest.skip(message)

class PageProblems:
    """Failed responses and JavaScript errors for the current page.

    A step that expects a refusal from the server registers it with
    ``expect(status, path)``; a matching response is then recorded in
    ``seen`` instead of ``failed``. ``reset()`` clears both lists and the
    expectations.
    """

    def __init__(self, page, base):
        self.base = base.rstrip("/")
        self.failed, self.errors, self.play_cdn = [], [], []
        self.expected, self.seen = [], []
        page.on("request", self._request)
        page.on("response", self._response)
        page.on("pageerror", lambda exc: self.errors.append(f"uncaught: {exc}"))
        # Requests that ended without an answer (a closed connection, for example). They are
        # kept for the message of a step that fails; no check asserts on them.
        self.unanswered = []
        page.on("requestfailed", lambda request: self.unanswered.append(f"{request.method} {request.url[len(self.base):]}: {request.failure}"))
        page.on("console", self._console)

    def expect(self, status, path):
        self.expected.append((status, path))

    def unseen(self):
        """Expected responses that did not occur."""
        return [e for e in self.expected if e not in self.seen]

    def _request(self, request):
        if PLAY_CDN.search(request.url):
            self.play_cdn.append(f"request: {request.url}")

    def _response(self, response):
        if not response.url.startswith(self.base) or response.status < 400:
            return
        path = response.url[len(self.base):].split("?")[0]
        if (response.status, path) in self.expected:
            self.seen.append((response.status, path))
        else:
            self.failed.append(f"{response.status} {response.request.method} {path}")

    def _console(self, msg):
        text = msg.text
        if "cdn.tailwindcss.com" in text:
            self.play_cdn.append(f"console {msg.type}: {text}")
        if msg.type != "error":
            return
        location = (msg.location or {}).get("url", "")
        if any(p.search(text) or p.search(location) for p in IGNORED_CONSOLE):
            return
        self.errors.append(f"console: {text}")

    def reset(self):
        self.failed.clear()
        self.errors.clear()
        self.play_cdn.clear()
        self.expected.clear()
        self.seen.clear()
        self.unanswered.clear()


# The session cookies of each account signed in during this run, by (base, user)
_signed_in = {}


def login(page, base, user, password, form=False):
    """Sign in; fails when the form does not accept the account.

    The first sign-in of an account in a run goes through the login form. A
    later one gives the page's context the cookies of that session and opens
    the app, so a run does not post the form again and again (the form is
    limited to ten requests a minute per address on an instance with limits
    on). When those cookies no longer sign in (the session was ended, the
    password changed), or with form=True, the form is used again.
    """
    key = (base, user)
    cookies = None if form else _signed_in.get(key)
    if cookies:
        page.context.add_cookies(cookies)
        page.goto(f"{base}/")
        page.wait_for_load_state("load")
        if "/login" not in page.url:
            return
        page.context.clear_cookies()
    page.goto(f"{base}/login")
    page.fill("input[name=email]", user)
    page.fill("input[name=password]", password)
    page.locator("form:has(input[name=password]) [type=submit]:visible").first.click()
    page.wait_for_load_state("load")
    assert "/login" not in page.url, f"could not log in as {user}"
    _signed_in[key] = page.context.cookies()


def open_page(page, problems, base, path, settle_ms=2500):
    # Leave the previous page first: its requests still in flight are
    # aborted on unload and logged as "Failed to fetch", which belongs to
    # that page, not the one being checked.
    page.goto("about:blank")
    page.wait_for_timeout(300)
    problems.reset()
    response = page.goto(f"{base}{path}")
    page.wait_for_load_state("load")
    # Headers mount after the page's scripts run; give polling apps a moment.
    page.wait_for_timeout(settle_ms)
    return response


def check_common(page, problems, path):
    body = page.inner_text("body")
    leftovers = [m for m in ("${", "{{") if m in body]
    assert not leftovers, f"{path}: template text left in the page: {leftovers}"
    assert not problems.failed, f"{path}: failed requests: {problems.failed}"
    assert not problems.errors, f"{path}: JavaScript errors: {problems.errors}"
    assert not problems.play_cdn, f"{path}: Tailwind Play CDN in use: {problems.play_cdn}"
    # Utilities from the compiled stylesheet apply (a probe element, so the
    # check does not depend on any page's markup).
    # mt-2 is 0.5rem and px-4 1rem: in px they follow the root font size,
    # which a theme may change (classic has 14px, desk 13px). Spacing, not
    # rounded-lg: desk gives the rounded-* classes radii of its own.
    probe = page.evaluate("""() => {
        const el = document.createElement('div');
        el.className = 'mt-2 px-4 hidden';
        document.body.appendChild(el);
        const s = getComputedStyle(el);
        const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
        const out = {display: s.display, margin: parseFloat(s.marginTop) / rem,
                     padding: parseFloat(s.paddingLeft) / rem, rem};
        el.remove();
        return out;
    }""")
    assert probe["rem"] > 0 and probe["display"] == "none" and abs(probe["margin"] - 0.5) < 0.01 \
        and abs(probe["padding"] - 1) < 0.01, f"{path}: Tailwind utilities not applied: {probe}"


def clear_finished_jobs(request, base):
    """Remove the signed-in user's completed and failed jobs. A finished job
    is a row of the processing queue on every page, and the row changes the
    layout: a file that leaves one behind changes what a later file measures.
    `request` is a signed-in Playwright request context (page.request or
    playwright.request.new_context with the session's cookies)."""
    token = request.get(f"{base}/api/csrf-token").json()["csrf_token"]
    headers = {"X-CSRFToken": token, "Content-Type": "application/json"}
    for kind in ("completed", "failed"):
        response = request.post(f"{base}/api/recordings/jobs/clear-{kind}", headers=headers, data="{}")
        assert response.ok, f"could not clear the {kind} jobs: HTTP {response.status}"
    return token


_strings = None


def en(key):
    """The English interface string for a translation key (static/locales/en.json)."""
    global _strings
    if _strings is None:
        with open(os.path.join(ROOT, "static", "locales", "en.json"), encoding="utf-8") as f:
            _strings = json.load(f)
    value = _strings
    for part in key.split("."):
        value = value[part]
    return value
