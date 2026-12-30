"""Which pieces of two texts are the same: lines, segments or words.

difflib alone takes minutes for long texts with many repeated lines, and this
runs while a text is saved. aligned() first matches the pieces that occur
once in both texts, and gives only the ranges between them to difflib, with a
limit of steps, so its time grows with the length of the texts and not with
its square.
"""

from bisect import bisect_left
from collections import Counter
from difflib import SequenceMatcher
from itertools import accumulate

# The steps of difflib for one range, and for all ranges of two texts together.
# Two million steps take about a quarter of a second.
MAX_STEPS = 200000
MAX_STEPS_IN_ALL = 2000000


class TooManySteps(Exception):
    pass


class _Limited(SequenceMatcher):
    """difflib, with TooManySteps when `steps` are used up. Every block it
    finds costs a pass over the whole range that is left, once for each piece
    and for each place of the piece in the other list."""

    def __init__(self, a, b, steps):
        super().__init__(None, a, b, autojunk=False)
        self.steps = steps
        places = Counter(b)
        self.cost = list(accumulate((1 + places[piece] for piece in a), initial=0))

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        self.steps -= self.cost[len(self.a) if ahi is None else ahi] - self.cost[alo]
        if self.steps < 0:
            raise TooManySteps
        return super().find_longest_match(alo, ahi, blo, bhi)


def limited_opcodes(a, b, budget, most=MAX_STEPS):
    """The opcodes of difflib, or None when they take more than `most` steps
    or more than are left in budget ([steps])."""
    allowed = min(most, budget[0])
    matcher = _Limited(a, b, allowed)
    try:
        return matcher.get_opcodes()
    except TooManySteps:
        return None
    finally:
        budget[0] -= allowed - max(matcher.steps, 0)


def _unique_matches(a, b):
    """[(i, j)] in the order of both lists, of the pieces that are once in each."""
    in_a, in_b = Counter(a), Counter(b)
    where = {piece: j for j, piece in enumerate(b) if in_b[piece] == 1}
    found = [(i, where[piece]) for i, piece in enumerate(a) if in_a[piece] == 1 and piece in where]
    # The longest run whose places rise in b too (patience sorting)
    ends, places, before = [], [], []
    for at, (_i, j) in enumerate(found):
        pile = bisect_left(places, j)
        before.append(ends[pile - 1] if pile else None)
        if pile == len(places):
            places.append(j)
            ends.append(at)
        else:
            places[pile], ends[pile] = j, at
    run, at = [], ends[-1] if ends else None
    while at is not None:
        run.append(found[at])
        at = before[at]
    return run[::-1]


def aligned(a, b, budget=None):
    """The opcodes of difflib for two lists: (tag, a from, a to, b from, b to).
    budget: [steps left], shared by several calls."""
    codes, budget = [], [MAX_STEPS_IN_ALL] if budget is None else budget

    def add(tag, i1, i2, j1, j2):
        if i1 == i2 and j1 == j2:
            return
        if tag != 'equal':
            tag = 'replace' if i1 < i2 and j1 < j2 else 'delete' if i1 < i2 else 'insert'
        if codes and (codes[-1][0] == 'equal') == (tag == 'equal'):
            _tag, i1, _i, j1, _j = codes.pop()
            tag = 'equal' if tag == 'equal' else 'replace' if i1 < i2 and j1 < j2 else 'delete' if i1 < i2 else 'insert'
        codes.append((tag, i1, i2, j1, j2))

    def between(i1, i2, j1, j2):
        start = 0
        while i1 + start < i2 and j1 + start < j2 and a[i1 + start] == b[j1 + start]:
            start += 1
        add('equal', i1, i1 + start, j1, j1 + start)
        i1, j1, end = i1 + start, j1 + start, 0
        while i2 - end > i1 and j2 - end > j1 and a[i2 - end - 1] == b[j2 - end - 1]:
            end += 1
        old, new = a[i1:i2 - end], b[j1:j2 - end]
        found = limited_opcodes(old, new, budget) if old and new and budget[0] > 0 else None
        if found is not None:
            for tag, x1, x2, y1, y2 in found:
                add(tag, i1 + x1, i1 + x2, j1 + y1, j1 + y2)
        else:
            add('replace', i1, i2 - end, j1, j2 - end)
        add('equal', i2 - end, i2, j2 - end, j2)

    i, j = 0, 0
    for x, y in _unique_matches(a, b):
        between(i, x, j, y)
        add('equal', x, x + 1, y, y + 1)
        i, j = x + 1, y + 1
    between(i, len(a), j, len(b))
    return codes
