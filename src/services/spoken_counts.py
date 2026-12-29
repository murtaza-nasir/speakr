"""How often a phrase is said, counted in code from the stored transcripts.

A language model counts badly and a search result lists only a few examples,
so search_text reports these totals next to its matches (#929).
"""

import re

from src.services.transcript_segments import segments_of
from src.utils.speaker_labels import is_generic_speaker_label

# Letters of scripts written without spaces between words (Thai, Lao, Myanmar,
# Khmer, Japanese, Chinese) or with endings joined to the word (Korean). Next
# to one of them a word has no visible border, so none is required there.
_JOINED = ('\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf'
           '\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff')
_LETTER = f'[^\\W{_JOINED}]'
_SENTENCE_END = re.compile(r'(?<=[.!?])\s+|(?<=[。！？])|\n+')

UNNAMED = 'unnamed speakers'
SPEAKERS_LISTED = 8
RECORDINGS_LISTED = 10


def one_line(text):
    """The text with every run of white space as one space."""
    return ' '.join(str(text or '').split())


class PhraseCounter:
    """Counts a phrase in a text, in any case of the letters."""

    def __init__(self, phrase):
        self.phrase = one_line(phrase).lower()
        before = f'(?<!{_LETTER})' if re.match(_LETTER, self.phrase) else ''
        after = f'(?!{_LETTER})' if re.search(f'{_LETTER}$', self.phrase) else ''
        self._pattern = re.compile(before + re.escape(self.phrase) + after)

    def count(self, text):
        """(times as whole words, times inside longer words): "bay" is a whole
        word in "Bay 7" and part of a longer word in "bayou"."""
        text = one_line(text).lower()
        whole = len(self._pattern.findall(text))
        return whole, max(text.count(self.phrase) - whole, 0)


def spoken_segments(transcription):
    """The transcript as [{speaker, text, start_time}]; a plain-text transcript
    is one segment without a speaker."""
    segments = segments_of(transcription)
    if segments is not None:
        return segments
    return [{'speaker': None, 'text': transcription, 'start_time': None}] if transcription else []


def sentences_of(transcription):
    """A plain-text transcript in sentences, in the shape of its segments."""
    return [{'speaker': None, 'text': part, 'start_time': None}
            for part in _SENTENCE_END.split(transcription or '') if part and part.strip()]


def _ranked(counts, limit):
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return dict(ranked[:limit]), max(len(ranked) - limit, 0)


class SpokenTotals:
    """The totals of one phrase over the recordings read."""

    def __init__(self, phrase):
        self._counter = PhraseCounter(phrase)
        self.total = self.inside = 0
        self._speakers = {}
        self._recordings = []

    def add(self, recording_id, title, segments):
        """Count the phrase in the segments of one recording."""
        total, speakers = 0, {}
        for segment in segments:
            whole, inside = self._counter.count(segment['text'])
            self.inside += inside
            if whole:
                total += whole
                name = str(segment['speaker'] or '').strip() or UNNAMED
                speakers[name] = speakers.get(name, 0) + whole
        if not total:
            return
        self.total += total
        for name, times in speakers.items():
            # SPEAKER_00 is a different person in every recording
            name = UNNAMED if is_generic_speaker_label(name) else name
            self._speakers[name] = self._speakers.get(name, 0) + times
        listed, more = _ranked(speakers, SPEAKERS_LISTED)
        row = {'recording_id': recording_id, 'title': title or 'Untitled Recording', 'times': total,
               'by_speaker': listed}
        if more:
            row['more_speakers'] = more
        self._recordings.append(row)

    def summary(self):
        """The totals as search_text returns them."""
        by_speaker, more_speakers = _ranked(self._speakers, SPEAKERS_LISTED)
        rows = sorted(self._recordings, key=lambda row: -row['times'])
        out = {'total': self.total, 'recording_count': len(rows), 'by_speaker': by_speaker,
               'by_recording': rows[:RECORDINGS_LISTED]}
        if more_speakers:
            out['more_speakers'] = more_speakers
        if len(rows) > RECORDINGS_LISTED:
            out['more_recordings'] = len(rows) - RECORDINGS_LISTED
        if self.inside:
            out['inside_longer_words'] = self.inside
        return out
