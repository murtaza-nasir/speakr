"""Literal, per-account corrections to new ASR text, before it is summarized."""

import json
import logging
import re

logger = logging.getLogger(__name__)

MAX_CHARACTERS = 8000
MAX_RULES = 100
MAX_TERM = 120
# A common single character can occur hundreds of thousands of times.
# Bound expansion for the whole recording, including all its segments.
MAX_ADDED_CHARACTERS = 100_000

# Require a boundary beside word characters, except for scripts in which
# consecutive words commonly touch. Thus "Ann" leaves "Anne" alone, and
# "李名" can match in "请李名发言". Include combining accents in a word.
_WORD = r'(?:[^\W\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]|[\u0300-\u036f])'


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


def _literal(term):
    left = f'(?<!{_WORD})' if re.fullmatch(_WORD, term[0]) else ''
    right = f'(?!{_WORD})' if re.fullmatch(_WORD, term[-1]) else ''
    return left + re.escape(term) + right


def correct_transcript(text, value, *, segmented):
    """Match once, longest first at a position. Leave labels and timestamps alone.

    The caller knows which storage format it used. Plain speech can itself
    resemble JSON. Do not infer the format from what someone said.
    """
    if not text or not value:
        return text
    try:
        rules = parse_rules(value)
        if not rules:
            return text
        pattern = re.compile('|'.join(_literal(key) for key in sorted(rules, key=len, reverse=True)))
        added = 0

        def replace(match):
            nonlocal added
            original = match.group()
            replacement = rules[original]
            added += max(0, len(replacement) - len(original))
            if added > MAX_ADDED_CHARACTERS:
                raise ValueError('Too much transcript expansion')
            return replacement

        if not segmented:
            return pattern.sub(replace, text)

        segments = json.loads(text)
        changed = False
        for segment in segments:
            sentence = segment.get('sentence')
            if isinstance(sentence, str):
                segment['sentence'] = pattern.sub(replace, sentence)
                changed |= segment['sentence'] != sentence
        return json.dumps(segments, ensure_ascii=False) if changed else text
    except (ValueError, TypeError, AttributeError, re.error):
        # A bad stored value must never lose or partially rewrite a transcript.
        logger.warning('Skipped transcript corrections, keeping the original transcription')
        return text
