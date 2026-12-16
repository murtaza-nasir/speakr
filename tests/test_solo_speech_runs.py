"""solo_speech_runs (src/audio_chunking.py): the stretches where one speaker
is alone, per speaker.

The rule of "alone" is that of the reference clips (_reference_spans, tested
in test_speaker_reference_audio.py and test_cov_audio_chunking.py): this file
covers what the function adds, the joining of a speaker's consecutive spans
across a short pause, and that the shapes of segments the two callers pass
(stored dicts, segment objects) give the same result.
"""

from types import SimpleNamespace

import pytest

from src.audio_chunking import _reference_spans, solo_speech_runs


def seg(start, end, speaker='SPEAKER_00'):
    return {'speaker': speaker, 'start_time': start, 'end_time': end}


def test_turns_of_one_speaker_are_one_run_across_a_short_pause():
    runs = solo_speech_runs([seg(0, 1.5), seg(1.7, 3.2), seg(3.3, 5)])
    assert runs == {'SPEAKER_00': [(0, 5, pytest.approx(4.7))]}


def test_a_pause_of_a_second_or_more_starts_a_new_run():
    assert solo_speech_runs([seg(0, 2), seg(3, 5), seg(5.9, 7)]) == {
        'SPEAKER_00': [(0, 2, 2), (3, 7, pytest.approx(3.1))]}
    assert solo_speech_runs([seg(0, 2), seg(2.5, 5)], max_pause=0.5) == {
        'SPEAKER_00': [(0, 2, 2), (2.5, 5, 2.5)]}


def test_another_voice_in_the_pause_keeps_the_runs_apart():
    runs = solo_speech_runs([seg(0, 2), seg(2.1, 2.3, 'SPEAKER_01'), seg(2.4, 4)])
    assert runs == {'SPEAKER_00': [(0, 2, 2), (2.4, 4, pytest.approx(1.6))],
                    'SPEAKER_01': [(2.1, 2.3, pytest.approx(0.2))]}
    # An unidentified voice blocks in the same way and has no run of its own.
    assert solo_speech_runs([seg(0, 2), seg(2.1, 2.3, 'Unknown'), seg(2.4, 4)]) == {
        'SPEAKER_00': [(0, 2, 2), (2.4, 4, pytest.approx(1.6))]}


def test_overlapping_speech_is_cut_off_the_turns_and_ends_a_run():
    runs = solo_speech_runs([seg(0, 10.01), seg(10, 20, 'SPEAKER_01')])
    assert runs == {'SPEAKER_00': [(0, 10, 10)], 'SPEAKER_01': [(10.01, 20, pytest.approx(9.99))]}
    # After the overlap the first speaker starts a new run, however short the gap.
    again = solo_speech_runs([seg(0, 5), seg(4.9, 5.1, 'SPEAKER_01'), seg(5.1, 8)])
    assert again['SPEAKER_00'] == [(0, 4.9, 4.9), (5.1, 8, pytest.approx(2.9))]


@pytest.mark.parametrize('bad', [seg(None, 4), seg(3, None), seg(4, 4), seg(5, 4), seg(-1, 2),
                                 seg(float('nan'), 3), seg(0, float('inf')), seg('x', 2)])
def test_a_segment_without_usable_times_is_skipped(bad):
    assert solo_speech_runs([seg(0, 2), dict(bad, speaker='SPEAKER_01'), seg(2.2, 4)]) == {
        'SPEAKER_00': [(0, 4, pytest.approx(3.8))]}


def test_objects_and_dicts_give_the_same_runs_and_the_spans_are_those_of_the_reference_clips():
    turns = [seg(0, 3), seg(2.5, 6, 'SPEAKER_01'), seg(6.2, 9, 'SPEAKER_01'), seg(9, 12)]
    objects = [SimpleNamespace(**turn) for turn in turns]
    assert solo_speech_runs(objects) == solo_speech_runs(turns)
    alone = {}
    for speaker, start, end in _reference_spans(turns):
        if speaker is not None:
            alone[speaker] = alone.get(speaker, 0) + end - start
    runs = solo_speech_runs(turns)
    assert {speaker: sum(run[2] for run in own) for speaker, own in runs.items()} == pytest.approx(alone)
    assert solo_speech_runs([]) == {}
