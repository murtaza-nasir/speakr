"""Markup guard for the processing queue and the toasts.

The queue has one structure for every UI theme: the indicator, the panel and
the rows are macros of templates/components/queue/_queue.html, used by the
sidebar, the header, the phone layout and the status-area slot. The browser
side is tests/e2e/test_toast_queue_ui.py; this file needs no browser.
"""

import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
THEMES = ('cards', 'classic', 'desk', 'focus', 'workspace')
LOCALES = ('en', 'de', 'es', 'fr', 'lv', 'pt-BR', 'ru', 'zh')


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def _css(*parts):
    """A stylesheet without its comments."""
    return re.sub(r'/\*.*?\*/', '', _read(*parts), flags=re.S)


QUEUE = _read('templates', 'components', 'queue', '_queue.html')


def test_every_place_uses_the_shared_macros():
    places = {
        ('templates', 'components', 'sidebar.html'): ("queue_indicator('strip')", "queue_indicator('foot')", "queue_panel('dock')"),
        ('templates', 'components', 'header.html'): ("queue_indicator('pill')",),
        ('templates', 'components', 'detail-view.html'): ("queue_indicator('strip')",),
        ('templates', 'themes', 'default', 'status-area.html'): ("queue_panel('float')", 'queue_rows()', "phone_sheet('queue'"),
        ('templates', 'themes', 'desk', 'status-area.html'): ("queue_indicator('status')", "queue_panel('float')", 'queue_rows()',
                                                              "phone_sheet('queue'"),
    }
    for path, calls in places.items():
        text = _read(*path)
        assert "components/queue/_queue.html" in text, path
        for call in calls:
            assert call in text, f'{os.path.join(*path)} does not use {call}'
    # No template outside the macro file writes a row or a panel of its own
    for folder, _, names in os.walk(os.path.join(ROOT, 'templates')):
        for name in names:
            path = os.path.join(folder, name)
            if path.endswith(os.path.join('queue', '_queue.html')):
                continue
            text = open(path, encoding='utf-8').read()
            assert 'class="queue-row' not in text and 'class="queue-panel' not in text and 'progress-popup' not in text, path


def test_no_estimate_in_the_words_of_the_queue():
    for lang in LOCALES:
        words = json.loads(_read('static', 'locales', f'{lang}.json'))['progressQueue']
        text = json.dumps(words, ensure_ascii=False).lower()
        assert '%' not in text, lang
        if lang == 'en':
            for word in ('about', 'remaining', 'left', 'estimate', 'estimated', 'eta'):
                assert not re.search(rf'\b{word}\b', text), word
            assert words['canceling'] == 'Canceling…' and words['partsOf'] == '{{done}} of {{total}}'
            assert [words['groups'][k] for k in ('active', 'waiting', 'failed', 'done')] == ['Active', 'Waiting', 'Failed', 'Recently finished']


def test_the_page_state_is_read_from_body_classes_not_with_has():
    for parts in (('static', 'css', 'queue.css'), ('static', 'css', 'styles.css'), ('static', 'css', 'phone.css'),
                  *[('static', 'css', 'themes', f'{t}.css') for t in THEMES]):
        css = _css(*parts)
        # (a :has() on an element inside the page is not meant: `html[...] .chip:has(i)`)
        assert not re.search(r'(^|[\s,{}])(html|body)[^\s,{}]*:has\(', css), f'{parts[-1]}: :has() anchored on html or body'
        assert '.progress-popup' not in css, f'{parts[-1]}: rules of the former queue popup are left'
    app = _read('static', 'js', 'app.modular.js')
    for cls in ('queue-open', 'queue-minimized', 'phone-sheet-open'):
        assert f".toggle('{cls}'" in app, cls


def test_toasts_and_the_queue_stop_moving_for_reduced_motion():
    """The other toast rules are tested in static/js/modules/utils/toast.test.js
    and tests/e2e/test_toast_queue_ui.py; no test there asks for reduced motion."""
    styles = _css('static', 'css', 'styles.css')
    assert '@media (prefers-reduced-motion: reduce)' in styles[styles.index('#toastContainer {'):styles.index('#toastContainer {') + 9000]
    assert '@media (prefers-reduced-motion: reduce)' in _css('static', 'css', 'queue.css')
