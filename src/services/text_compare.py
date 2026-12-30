"""Two texts side by side, for the version history: the lines that differ and
the words in them. This module is independent of the stored versions."""

import re
from collections import Counter
from itertools import groupby

from src.services.text_align import aligned, limited_opcodes
from src.services.transcript_segments import segments_of

# Lines sent to the page. A new transcription differs in every line.
MAX_ROWS = 400
# The steps for comparing the words of all shown lines, and of one line. Past
# that, only the words that are once in both lines are matched, or the line is
# shown as replaced as a whole.
MAX_STEPS = 8000000
MAX_STEPS_OF_LINE = 2000000
# Unchanged lines shown before and after a change
CONTEXT = 1

_WORDS = re.compile(r'\s+|[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]|\w+|[^\w\s]')


def lines_of(text):
    """[(speaker, text, start time, end time)] of a transcript or a plain text."""
    segments = segments_of(text)
    if segments is None:
        return [(None, line, None, None) for line in (text or '').split('\n')] if text else []
    # Nothing checks the values of a stored transcript
    return [(None if seg['speaker'] is None else str(seg['speaker']), str(seg['text'] or ''),
             _time(seg['start_time']), _time(seg['end_time']))
            for seg in segments]


def _time(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e9:
        return None
    return value


def _parts(old, new, budget):
    """[[kind, text]] with the kinds '=', '-' and '+'. budget: [steps left]."""
    if old == new:
        return [['=', new]] if new else []
    a, b = _WORDS.findall(old), _WORDS.findall(new)
    if budget[0] <= 0:
        return [part for part in (['-', old], ['+', new]) if part[1]]
    codes = limited_opcodes(a, b, budget, MAX_STEPS_OF_LINE)
    if codes is None:
        codes = aligned(a, b, budget)
    out = []

    def add(kind, words):
        text = ''.join(words)
        if text and out and out[-1][0] == kind:
            out[-1][1] += text
        elif text:
            out.append([kind, text])

    for tag, i1, i2, j1, j2 in codes:
        if tag == 'equal':
            add('=', b[j1:j2])
        else:
            add('-', a[i1:i2])
            add('+', b[j1:j2])
    return out


def _name(old, new):
    """The speaker of a line: a changed name is shown whole."""
    if old == new:
        return [['=', new]] if new else []
    return [[kind, name] for kind, name in (('-', old), ('+', new)) if name]


def _row(old, new, budget):
    """One line; None for the side where the line is missing."""
    line = new or old
    moved = old is not None and new is not None and old[2:] != new[2:]
    return {'time': line[2], 'times': [old[2:], new[2:]] if moved else None, 'speaker': _name((old or ('',))[0] or '', (new or ('',))[0] or ''),
            'text': _parts(old[1] if old else '', new[1] if new else '', budget), 'changed': old != new}


def _alike(old, new):
    """Whether one line became the other: about half of the words are in both."""
    if old[1] == new[1]:
        return True
    a, b = (Counter(word for word in _WORDS.findall(line[1][:2000]) if not word.isspace()) for line in (old, new))
    return 2 * (a & b).total() > 0.4 * (a.total() + b.total())


def _paired(old, new, budget):
    """The replaced lines, a changed line next to what became of it."""
    rows, at = [], 0
    for line in old:
        # The next few lines only: an edit keeps the order
        match = next((j for j in range(at, min(at + 4, len(new))) if _alike(line, new[j])), None)
        if match is None:
            rows.append(_row(line, None, budget))
            continue
        rows += [_row(None, added, budget) for added in new[at:match]]
        rows.append(_row(line, new[match], budget))
        at = match + 1
    return rows + [_row(None, added, budget) for added in new[at:]]


def _with_times(codes, old, new):
    """The differences, with the lines where only the times differ."""
    for tag, i1, i2, j1, j2 in codes:
        if tag != 'equal':
            yield tag, i1, i2, j1, j2
            continue
        start = 0
        for differs, group in groupby(range(i2 - i1), lambda at: old[i1 + at][2:] != new[j1 + at][2:]):
            end = start + len(list(group))
            yield 'times' if differs else 'equal', i1 + start, i1 + end, j1 + start, j1 + end
            start = end


def compare(old_text, new_text):
    """{'rows', 'changes', 'cut'}: the lines around each difference, with
    {'skipped': n} for the unchanged lines between them. `changes` counts the
    lines that differ, and `cut` is true when not all of them are in `rows`."""
    old, new = lines_of(old_text), lines_of(new_text)
    codes = list(_with_times(aligned(*([line[:2] for line in lines] for lines in (old, new))), old, new))
    budget = [MAX_STEPS]
    rows, changes, cut = [], 0, False
    for index, (tag, i1, i2, j1, j2) in enumerate(codes):
        if len(rows) >= MAX_ROWS:
            cut = cut or tag != 'equal'
            changes += 0 if tag == 'equal' else max(i2 - i1, j2 - j1)
            continue
        if tag != 'equal':
            # Only what can be shown is compared word by word
            shown = old[i1:min(i2, i1 + MAX_ROWS)], new[j1:min(j2, j1 + MAX_ROWS)]
            found = [_row(*pair, budget) for pair in zip(*shown)] if tag == 'times' else _paired(*shown, budget)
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
            rows += [_row(line, line, budget) for line in same]
            continue
        rows += [_row(line, line, budget) for line in same[:before]]
        rows.append({'skipped': len(same) - before - after})
        rows += [_row(line, line, budget) for line in same[len(same) - after:]]
    return {'rows': rows, 'changes': changes, 'cut': cut}
