"""Two texts side by side, for the version history: the lines that differ and
the words in them. Nothing here knows what a version is."""

import re
from difflib import SequenceMatcher

from src.services.transcript_segments import segments_of

# Lines sent to the page. A new transcription differs in every line.
MAX_ROWS = 400
MAX_LINES = 20000
# Longer lines are shown as replaced, without a comparison of their words.
MAX_WORDS = 1500
# Unchanged lines shown before and after a change
CONTEXT = 1

_WORDS = re.compile(r'\s+|[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]|\w+|[^\w\s]')


def lines_of(text):
    """[(speaker, text, start time)] of a transcript or a plain text."""
    segments = segments_of(text)
    if segments is None:
        return [(None, line, None) for line in (text or '').split('\n')] if text else []
    return [(seg['speaker'], seg['text'], seg['start_time']) for seg in segments]


def _parts(old, new):
    """[[kind, text]] with the kinds '=', '-' and '+'."""
    if old == new:
        return [['=', new]] if new else []
    a, b = _WORDS.findall(old), _WORDS.findall(new)
    if max(len(a), len(b)) > MAX_WORDS:
        return [part for part in (['-', old], ['+', new]) if part[1]]
    out = []

    def add(kind, words):
        text = ''.join(words)
        if text and out and out[-1][0] == kind:
            out[-1][1] += text
        elif text:
            out.append([kind, text])

    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal':
            add('=', b[j1:j2])
        else:
            add('-', a[i1:i2])
            add('+', b[j1:j2])
    return out


def _row(old, new):
    """One line; None for the side where the line is missing."""
    line = new or old
    return {'time': line[2], 'speaker': _parts((old or ('',))[0] or '', (new or ('',))[0] or ''),
            'text': _parts(old[1] if old else '', new[1] if new else ''), 'changed': old is None or new is None
            or old[:2] != new[:2]}


def _alike(old, new):
    if old[1] == new[1]:
        return True
    matcher = SequenceMatcher(None, old[1][:400], new[1][:400], autojunk=False)
    return matcher.real_quick_ratio() > 0.5 and matcher.quick_ratio() > 0.5 and matcher.ratio() > 0.5


def _paired(old, new):
    """The replaced lines, a changed line next to what became of it."""
    rows, at = [], 0
    for line in old:
        # The next few lines only: an edit keeps the order
        match = next((j for j in range(at, min(at + 4, len(new))) if _alike(line, new[j])), None)
        if match is None:
            rows.append(_row(line, None))
            continue
        rows += [_row(None, added) for added in new[at:match]]
        rows.append(_row(line, new[match]))
        at = match + 1
    return rows + [_row(None, added) for added in new[at:]]


def compare(old_text, new_text):
    """{'rows', 'changes', 'cut'}: the lines around each difference, with
    {'skipped': n} for the unchanged lines between them. `changes` counts the
    lines that differ, and `cut` is true when not all of them are in `rows`."""
    old, new = lines_of(old_text), lines_of(new_text)
    keys = [[line[:2] for line in lines] for lines in (old, new)]
    if max(len(old), len(new)) > MAX_LINES:
        codes = [('replace', 0, len(old), 0, len(new))]
    else:
        codes = SequenceMatcher(None, *keys, autojunk=False).get_opcodes()
    rows, changes, cut = [], 0, False
    for index, (tag, i1, i2, j1, j2) in enumerate(codes):
        if len(rows) >= MAX_ROWS:
            cut = cut or tag != 'equal'
            changes += 0 if tag == 'equal' else max(i2 - i1, j2 - j1)
            continue
        if tag != 'equal':
            # Only what can be shown is compared word by word
            found = _paired(old[i1:min(i2, i1 + MAX_ROWS)], new[j1:min(j2, j1 + MAX_ROWS)])
            whole = i2 - i1 <= MAX_ROWS and j2 - j1 <= MAX_ROWS
            changes += sum(row['changed'] for row in found) if whole else max(i2 - i1, j2 - j1)
            room = MAX_ROWS - len(rows)
            cut = cut or not whole or len(found) > room
            rows += found[:room]
            continue
        before = CONTEXT if index else 0
        after = CONTEXT if index < len(codes) - 1 else 0
        same = new[j1:j2]
        if len(same) <= before + after + 1:
            rows += [_row(line, line) for line in same]
            continue
        rows += [_row(line, line) for line in same[:before]]
        rows.append({'skipped': len(same) - before - after})
        rows += [_row(line, line) for line in same[len(same) - after:]]
    return {'rows': rows, 'changes': changes, 'cut': cut}
