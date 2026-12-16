"""Literal, per-account corrections to new ASR text, before it is summarized."""

import functools
import json
import logging
import re
import sys
import unicodedata

logger = logging.getLogger(__name__)

MAX_CHARACTERS = 8000
MAX_RULES = 100
MAX_TERM = 120
# A common single character can occur hundreds of thousands of times.
# Bound expansion for the whole recording, including all its segments.
MAX_ADDED_CHARACTERS = 100_000

# Scripts in which consecutive words commonly touch. A term in one of them
# needs no boundary, so "李名" can match in "请李名发言":
# - Chinese characters and Japanese kana;
# - Korean, where a particle is attached to its noun ("김철수는");
# - Thai, Lao, Myanmar and Khmer, written without spaces between words.
_CONTINUOUS = (
    r'\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af'
    r'\u1100-\u11ff\u3130-\u318f\uac00-\ud7af'
    r'\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff'
)


@functools.lru_cache(maxsize=1)
def _marks():
    """Every combining mark (Unicode category M) as the body of a character class.

    \\w has letters and digits but no marks: the vowel signs of Devanagari, the
    points of Hebrew and Arabic, or an accent written as a separate character.
    A mark belongs to the letter before it, so it continues a word.
    """
    ranges, start, previous = [], None, None
    for code in range(0x300, sys.maxunicode + 1):
        if unicodedata.category(chr(code))[0] != 'M':
            continue
        if previous is not None and code == previous + 1:
            previous = code
            continue
        if start is not None:
            ranges.append((start, previous))
        start = previous = code
    ranges.append((start, previous))
    return ''.join(
        re.escape(chr(first)) if first == last else f'{re.escape(chr(first))}-{re.escape(chr(last))}'
        for first, last in ranges)


@functools.lru_cache(maxsize=1)
def _word():
    """A character of a word: a boundary is required beside it. Thus "Ann"
    leaves "Anne" alone, and "राम" leaves "रामायण" alone."""
    return rf'(?:[^\W{_CONTINUOUS}]|[{_marks()}])'


class InvalidCorrection(ValueError):
    """Identify the line without disclosing private terms in an error or log."""

    def __init__(self, line=None):
        super().__init__('Invalid transcript correction')
        self.line = line


def parse_rules(value):
    """Parse a form value or a stored value. A blank field disables corrections."""
    value = (value or '').replace('\r\n', '\n')
    if len(value) > MAX_CHARACTERS:
        raise InvalidCorrection()
    rules = {}
    for number, line in enumerate(value.split('\n'), 1):
        if not line.strip():
            continue
        if len(rules) >= MAX_RULES:
            raise InvalidCorrection()
        parts = [part.strip() for part in line.split('=>')]
        if (len(parts) != 2 or any(not part or len(part) > MAX_TERM for part in parts)
                or parts[0] in rules or re.search(r'[\x00-\x1f\x7f-\x9f\u2028\u2029]', line)):
            raise InvalidCorrection(number)
        rules[parts[0]] = parts[1]
    return rules


def _pattern(terms):
    """One pattern for all terms, the longest first at a position.

    A term that starts with a word character can only match at the start of a
    word, and a term that starts with another character never matches there.
    The two groups therefore never compete for a position, and the boundary
    before a word is tested once for its whole group.
    """
    word = _word()
    is_word = re.compile(word).fullmatch
    after_word, after_other = f'(?!{word})', f'(?![{_marks()}])'
    at_word_start, elsewhere = [], []
    for term in sorted(terms, key=len, reverse=True):
        literal = re.escape(term) + (after_word if is_word(term[-1]) else after_other)
        (at_word_start if is_word(term[0]) else elsewhere).append(literal)
    groups = []
    if at_word_start:
        groups.append(f'(?<!{word})(?:{"|".join(at_word_start)})')
    if elsewhere:
        groups.append(f'(?:{"|".join(elsewhere)})')
    return re.compile('|'.join(groups))


def correct_transcript(text, value, *, segmented):
    """Return the corrected text and the number of replacements made.

    Match once, longest first at a position. Leave labels and timestamps alone.
    After a failure the text is returned as given, with a count of 0.

    The caller knows which storage format it used. Plain speech can itself
    resemble JSON. Do not infer the format from what someone said.
    """
    if not text or not value:
        return text, 0
    try:
        rules = parse_rules(value)
        if not rules:
            return text, 0
        pattern = _pattern(rules)
        added = count = 0

        def replace(match):
            nonlocal added, count
            original = match.group()
            replacement = rules[original]
            added += max(0, len(replacement) - len(original))
            if added > MAX_ADDED_CHARACTERS:
                raise ValueError('Too much transcript expansion')
            count += replacement != original
            return replacement

        if not segmented:
            return pattern.sub(replace, text), count

        segments = json.loads(text)
        for segment in segments:
            sentence = segment.get('sentence')
            if isinstance(sentence, str):
                segment['sentence'] = pattern.sub(replace, sentence)
        # Without a replacement the text is returned in its exact serialization.
        return (json.dumps(segments, ensure_ascii=False), count) if count else (text, 0)
    except Exception:
        # Whatever goes wrong, a transcript is never lost or partially
        # rewritten. The text and the rules stay out of the log.
        logger.warning('Skipped transcript corrections, keeping the original transcription')
        return text, 0
