"""Text that a saved chat puts into the notes, as the server shows it.

escapeInline (static/js/modules/assistant/note-export.js) escapes the text of
a question for two renderers: marked in the app and md_to_html here. The
escaped forms are those of its own test.
"""

import re
from html import unescape

import pytest

from src.utils.markdown import md_to_html

CASES = {
    "# heading": "\\# heading", "#73": "\\#73", "> quote": "\\> quote", "- item": "\\- item", "+ item": "\\+ item",
    "1. item": "1\\. item", "2) item": "2\\) item", "---": "\\---", "===": "&#61;==",
    "| --- | --- |": "| \\--- | --- |", "[link](url)": "\\[link\\](url)", "<img src=x>": "&lt;img src=x>",
    "*a* _b_ __c__ `d`": "\\*a\\* \\_b\\_ \\_\\_c\\_\\_ \\`d\\`",
    "~~gone~~": "&#126;&#126;gone&#126;&#126;", "&amp; & AT&T": "&amp;amp; & AT&T", "a \\* b": "a \\\\\\* b",
    "What's the follow-up, e.g. for team-A (Q3)? chat_max_tokens; C:\\temp!":
        "What's the follow-up, e.g. for team-A (Q3)? chat_max_tokens; C:\\temp!",
}


@pytest.mark.parametrize("typed", CASES)
def test_an_escaped_question_shows_the_text_that_was_typed(typed):
    html = md_to_html(f"## Chat\n\n> Before\n> {CASES[typed]}\n\nAnswer.")
    quote = re.search(r"<blockquote[^>]*>(.*?)</blockquote>", html, re.S).group(1)
    assert not re.search(r"<(?!/?p[ >])", quote), quote
    shown = unescape(re.sub(r"<[^>]+>", "", quote)).strip()
    # The typographic characters that md_to_html makes in every text
    for made, plain in (("\u2019", "'"), ("\u2014", "---"), ("\u2013", "--")):
        shown = shown.replace(made, plain)
    assert shown == f"Before\n{typed}"
