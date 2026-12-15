"""Speakers keep their label across the chunks of one recording (#808).

A wrong match puts two people under one label, which cannot be split
afterwards, so the match is conservative: the threshold is the calibrated
threshold of the embedding space and never below CHUNK_MATCH_SIMILARITY, a
label with little speech in a chunk is left out, and the
match_speakers_across_chunks setting turns the comparison off. The tests
cover the threshold, the speech gate, the setting, a chunk that failed, and
what a chunked run stores on the recording.

SHARED-DB: assertions are scoped to the rows the test made.
"""

import math
import os
import sys
import time
import uuid
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, Speaker, SpeakerVoiceSample, User, VoiceEmbeddingSpace
import src.tasks.processing as proc
from src.services import voice_profiles as vp
from src.services.transcription.base import TranscriptionResponse, TranscriptionSegment
from src.utils import system_settings
from tests.test_diarization_label_normalization import (  # noqa: F401  (recording is a fixture)
    _FakeConnector, _chunks, _ingest, _stored, _stored_speakers, recording,
)

LONG = 20.0     # seconds of speech, above the gate
SHORT = 5.0     # below it


def _at(similarity):
    """A unit vector with this cosine similarity to [1, 0]."""
    return [similarity, math.sqrt(1.0 - similarity * similarity)]


def _chunk(index, voices, seconds=None):
    """One chunk result as transcribe_chunks_with_connector builds it.
    voices maps a label to its embedding; seconds maps a label to its speech."""
    seconds = seconds or {}
    segments, clock = [], 0.0
    for n, label in enumerate(voices):
        length = seconds.get(label, LONG)
        segments.append(TranscriptionSegment(text=f'turn {n}', speaker=label,
                                             start_time=clock, end_time=clock + length))
        clock += length
    return {'index': index, 'start_time': index * 100.0, 'end_time': (index + 1) * 100.0,
            'transcription': '\n'.join(f'[{s.speaker}]: {s.text}' for s in segments),
            'segments': segments, 'speakers': sorted(voices),
            'speaker_embeddings': {label: vector for label, vector in voices.items() if vector is not None}}


def _merge(*chunks):
    embeddings = {}
    _, segments, speakers = proc.merge_diarized_chunks(list(chunks), embeddings_out=embeddings)
    return [s.speaker for s in segments], speakers, embeddings


def _response(voices, seconds=LONG):
    segments, clock = [], 0.0
    for n, label in enumerate(voices):
        segments.append(TranscriptionSegment(text=f'turn {n}', speaker=label,
                                             start_time=clock, end_time=clock + seconds))
        clock += seconds
    return TranscriptionResponse(text='\n'.join(f'[{s.speaker}]: {s.text}' for s in segments),
                                 segments=segments, speakers=sorted(voices), speaker_embeddings=dict(voices))


@pytest.fixture
def calibrated(monkeypatch):
    """Sets the calibrated threshold of the space; None stands for no calibration."""
    monkeypatch.delenv('MATCH_SPEAKERS_ACROSS_CHUNKS', raising=False)
    value = {'threshold': None}
    monkeypatch.setattr(vp, 'calibrated_threshold', lambda space_id: value['threshold'])
    monkeypatch.setattr(vp, 'current_space_id', lambda: None)

    def use(threshold):
        value['threshold'] = threshold
    return use


# ---------------------------------------------------------------------------
# The threshold
# ---------------------------------------------------------------------------

@pytest.fixture
def space_with_samples(monkeypatch):
    """A new embedding space, made the current one, and a way to give it the
    samples of two people whose voices are a given angle apart."""
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f'cvm_{suffix}', email=f'cvm_{suffix}@local.test', password='x')
        space = VoiceEmbeddingSpace(dimension=2)
        db.session.add_all([user, space])
        db.session.commit()
        people = [Speaker(user_id=user.id, name=f'cvm {suffix} {n}') for n in (1, 2)]
        db.session.add_all(people)
        db.session.commit()
        monkeypatch.setattr(vp, 'current_space_id', lambda: space.id)
        vp._calibration_cache.clear()

        def fill(similarity_between_people):
            base = math.acos(similarity_between_people)
            for person, centre in zip(people, (0.0, base)):
                for n in range(6):
                    angle = centre + (n - 2.5) * 0.002
                    vector = vp.normalize([math.cos(angle), math.sin(angle)])
                    db.session.add(SpeakerVoiceSample(
                        user_id=user.id, speaker_id=person.id, label=f'SPEAKER_{n:02d}',
                        embedding=vp.to_bytes(vector), dimension=2, space_id=space.id))
            db.session.commit()
            vp._calibration_cache.clear()
            return space.id

        try:
            yield fill
        finally:
            db.session.rollback()
            SpeakerVoiceSample.query.filter_by(user_id=user.id).delete()
            Speaker.query.filter_by(user_id=user.id).delete()
            db.session.delete(db.session.get(VoiceEmbeddingSpace, space.id))
            db.session.delete(db.session.get(User, user.id))
            db.session.commit()
            vp._calibration_cache.clear()


def test_the_threshold_is_the_calibrated_one_of_the_current_space(space_with_samples):
    space_id = space_with_samples(0.60)
    calibrated_value = vp.calibrated_threshold(space_id)
    # Midway between the voices of one person (1.0) and of two people (0.6).
    assert calibrated_value == pytest.approx(0.80, abs=0.01)
    assert vp.chunk_match_threshold() == calibrated_value
    # The lower suggestion threshold is not the one used.
    assert vp.chunk_match_threshold() > vp.suggestion_threshold(space_id)

    # Two chunks whose voices are 0.76 alike: above the floor, below the calibration.
    order, _, _ = _merge(_chunk(0, {'SPEAKER_00': [1, 0]}), _chunk(1, {'SPEAKER_00': _at(0.76)}))
    assert order == ['SPEAKER_00', 'SPEAKER_01']
    order, _, _ = _merge(_chunk(0, {'SPEAKER_00': [1, 0]}), _chunk(1, {'SPEAKER_00': _at(0.84)}))
    assert order == ['SPEAKER_00', 'SPEAKER_00']


def test_a_calibration_below_the_floor_leaves_the_floor(space_with_samples):
    space_id = space_with_samples(0.0)
    assert vp.calibrated_threshold(space_id) == pytest.approx(0.50, abs=0.01)
    assert vp.chunk_match_threshold() == vp.CHUNK_MATCH_SIMILARITY == 0.70


def test_a_space_without_calibration_uses_the_floor(space_with_samples):
    # No samples were stored for the space.
    assert vp.chunk_match_threshold() == 0.70


def test_a_calibration_that_cannot_be_read_uses_the_floor(monkeypatch):
    def broken(space_id):
        raise RuntimeError('no database')
    monkeypatch.setattr(vp, 'calibrated_threshold', broken)
    assert vp.chunk_match_threshold() == 0.70


@pytest.mark.parametrize('calibration, similarity, same_voice', [
    (None, 0.69, False), (None, 0.71, True),
    (0.55, 0.69, False), (0.55, 0.71, True),      # the floor holds
    (0.80, 0.79, False), (0.80, 0.81, True),      # the calibration is stricter
])
def test_a_voice_just_below_the_threshold_gets_a_new_label(calibrated, calibration, similarity, same_voice):
    calibrated(calibration)
    order, speakers, embeddings = _merge(_chunk(0, {'SPEAKER_00': [1, 0]}),
                                         _chunk(1, {'SPEAKER_00': _at(similarity)}))
    if same_voice:
        assert order == ['SPEAKER_00', 'SPEAKER_00']
        assert speakers == ['SPEAKER_00'] and list(embeddings) == ['SPEAKER_00']
    else:
        assert order == ['SPEAKER_00', 'SPEAKER_01']
        assert embeddings['SPEAKER_00'] == [1, 0]
        assert embeddings['SPEAKER_01'] == pytest.approx(_at(similarity), abs=1e-6)


def test_the_runner_up_margin_still_applies_above_the_calibration(calibrated):
    calibrated(0.80)
    first = _chunk(0, {'SPEAKER_00': [1, 0], 'SPEAKER_01': _at(0.90)})
    # 0.95 to the one voice and 0.99 to the other: both above 0.80, 0.04 apart.
    between = [math.cos(0.31756), math.sin(0.31756)]
    order, _, _ = _merge(first, _chunk(1, {'SPEAKER_00': between}))
    assert order == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02']


# ---------------------------------------------------------------------------
# The speech gate
# ---------------------------------------------------------------------------

def test_a_label_with_little_speech_is_not_matched_and_moves_no_centroid(calibrated):
    first = _chunk(0, {'SPEAKER_00': [1, 0]})
    short = _chunk(1, {'SPEAKER_00': _at(0.80)}, seconds={'SPEAKER_00': SHORT})
    last = _chunk(2, {'SPEAKER_00': [1, 0]})
    order, speakers, embeddings = _merge(first, short, last)
    assert order == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_00']
    assert speakers == ['SPEAKER_00', 'SPEAKER_01']
    # The short turn left the voice of SPEAKER_00 as it was and stored none of its own.
    assert embeddings == {'SPEAKER_00': [1, 0]}

    # The same turn with enough speech is the same voice, and moves the centroid.
    enough = _chunk(1, {'SPEAKER_00': _at(0.80)})
    order, _, embeddings = _merge(first, enough, last)
    assert order == ['SPEAKER_00', 'SPEAKER_00', 'SPEAKER_00']
    assert embeddings['SPEAKER_00'][1] > 0.05


def test_the_gate_is_the_minimum_speech_of_the_voice_profiles(calibrated, monkeypatch):
    chunks = (_chunk(0, {'SPEAKER_00': [1, 0]}),
              _chunk(1, {'SPEAKER_00': [1, 0]}, seconds={'SPEAKER_00': vp.MIN_SPEECH_SECONDS - 0.5}))
    assert _merge(*chunks)[0] == ['SPEAKER_00', 'SPEAKER_01']
    chunks[1]['segments'][0].end_time += 0.5
    assert _merge(*chunks)[0] == ['SPEAKER_00', 'SPEAKER_00']
    # The speech of a label is the sum of its turns in the chunk.
    third = vp.MIN_SPEECH_SECONDS / 3
    turns = _chunk(1, {'SPEAKER_00': [1, 0]}, seconds={'SPEAKER_00': third})
    turns['segments'] += [TranscriptionSegment('more', 'SPEAKER_00', 30.0 * n, 30.0 * n + third) for n in (1, 2)]
    assert _merge(chunks[0], turns)[0] == ['SPEAKER_00'] + ['SPEAKER_00'] * 3
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', vp.MIN_SPEECH_SECONDS * 2)
    assert _merge(chunks[0], turns)[0] == ['SPEAKER_00'] + ['SPEAKER_01'] * 3


def test_overlapping_turns_cannot_push_a_short_voice_past_the_gate(calibrated, monkeypatch):
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 15.0)
    first = _chunk(0, {'SPEAKER_00': [1, 0]})
    second = _chunk(1, {'SPEAKER_00': _at(0.80)}, seconds={'SPEAKER_00': 9})
    # 0-9 and 2-11 cover 11 seconds even though their lengths add up to 18.
    second['segments'].append(TranscriptionSegment('more', 'SPEAKER_00', 2, 11))
    order, _, embeddings = _merge(first, second)
    assert order == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_01']
    assert embeddings == {'SPEAKER_00': [1, 0]}
    second['segments'][-1].end_time = 15
    assert _merge(first, second)[0] == ['SPEAKER_00'] * 3


def test_a_short_label_in_the_first_chunk_starts_no_voice(calibrated):
    first = _chunk(0, {'SPEAKER_00': [1, 0], 'SPEAKER_01': [0, 1]}, seconds={'SPEAKER_00': SHORT})
    order, _, embeddings = _merge(first, _chunk(1, {'SPEAKER_00': [1, 0], 'SPEAKER_01': [0, 1]}))
    assert order == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02', 'SPEAKER_01']
    assert embeddings == {'SPEAKER_01': [0, 1], 'SPEAKER_02': [1, 0]}


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------

def _chunked(tmp_path, *responses, connector=None):
    connector = connector or _FakeConnector(*responses)
    with patch.object(proc, 'chunking_service') as chunker, \
         patch('src.audio_chunking.extract_speaker_samples', return_value={}), \
         patch.object(proc.time, 'sleep'):
        chunker.create_chunks.return_value = _chunks(tmp_path, len(responses))
        return proc.transcribe_chunks_with_connector(
            connector, str(tmp_path / 'long.mp3'), 'long.mp3', 'audio/mpeg', 'en', diarize=True)


def _swapped():
    return (_response({'A': [1, 0], 'B': [0, 1]}), _response({'A': [0, 1], 'B': [1, 0]}))


def test_the_setting_is_on_by_default(calibrated, tmp_path):
    with app.app_context():
        assert system_settings.setting('match_speakers_across_chunks').default is True
        assert system_settings.get('match_speakers_across_chunks') is True
        merged = _chunked(tmp_path, *_swapped())
    assert _stored_speakers(merged) == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_01', 'SPEAKER_00']
    assert merged.speaker_embeddings == {'SPEAKER_00': [1, 0], 'SPEAKER_01': [0, 1]}


def _off_in_env(monkeypatch):
    monkeypatch.setenv('MATCH_SPEAKERS_ACROSS_CHUNKS', 'false')


def _off_saved(monkeypatch):
    system_settings.save('match_speakers_across_chunks', 'false')
    db.session.commit()


@pytest.mark.parametrize('turn_off', [_off_in_env, _off_saved])
def test_with_the_setting_off_each_chunk_is_numbered_after_the_one_before(calibrated, tmp_path, monkeypatch,
                                                                         turn_off):
    with app.app_context():
        try:
            turn_off(monkeypatch)
            assert system_settings.get('match_speakers_across_chunks') is False
            merged = _chunked(tmp_path, *_swapped())
            # A saved value is read by the next merge: no restart.
            system_settings.save('match_speakers_across_chunks', 'true')
            db.session.commit()
            again = _chunked(tmp_path, *_swapped())
        finally:
            system_settings.save('match_speakers_across_chunks', None)
            db.session.commit()
    assert _stored_speakers(merged) == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02', 'SPEAKER_03']
    assert merged.speakers == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02', 'SPEAKER_03']
    assert merged.text.splitlines()[2:] == ['[SPEAKER_02]: turn 0', '[SPEAKER_03]: turn 1']
    assert merged.speaker_embeddings is None
    assert _stored_speakers(again) == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_01', 'SPEAKER_00']


def test_the_numbering_with_the_setting_off_is_that_of_chunks_without_embeddings(calibrated, monkeypatch):
    """Metadata-only labels, a gap in the first chunk and an Unknown turn included."""
    def chunks(with_embeddings):
        first = _chunk(0, {'SPEAKER_00': [1, 0], 'SPEAKER_02': [0, 1]})
        second = _chunk(1, {'SPEAKER_00': [0, 1], 'SPEAKER_01': [1, 0]})
        second['speakers'] = ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_05']
        second['segments'].append(TranscriptionSegment('noise', 'Unknown', 50.0, 51.0))
        for chunk in (first, second):
            if not with_embeddings:
                chunk['speaker_embeddings'] = None
        return first, second

    plain = _merge(*chunks(False))
    assert plain == (['SPEAKER_00', 'SPEAKER_02', 'SPEAKER_03', 'SPEAKER_04', 'Unknown'],
                     ['SPEAKER_00', 'SPEAKER_02', 'SPEAKER_03', 'SPEAKER_04', 'Unknown'], {})
    monkeypatch.setenv('MATCH_SPEAKERS_ACROSS_CHUNKS', 'false')
    assert _merge(*chunks(True)) == plain
    monkeypatch.delenv('MATCH_SPEAKERS_ACROSS_CHUNKS')
    assert _merge(*chunks(True))[0] == ['SPEAKER_00', 'SPEAKER_02', 'SPEAKER_02', 'SPEAKER_00', 'Unknown']


def test_nothing_is_read_or_compared_for_chunks_without_embeddings(monkeypatch):
    first, second = _chunk(0, {'SPEAKER_00': None}), _chunk(1, {'SPEAKER_00': None})
    reads = []
    real = system_settings.get
    monkeypatch.setattr(system_settings, 'get', lambda key, *a, **k: reads.append(key) or real(key, *a, **k))
    with patch.object(vp, 'match_chunk_voices') as match, patch.object(vp, 'chunk_match_threshold') as threshold, \
         patch.object(vp, 'speech_seconds_by_label') as seconds:
        order, _, embeddings = _merge(first, second)
    assert order == ['SPEAKER_00', 'SPEAKER_01'] and embeddings == {}
    match.assert_not_called()
    threshold.assert_not_called()
    seconds.assert_not_called()
    assert 'match_speakers_across_chunks' not in reads
    # The same merge with embeddings reads the setting.
    _merge(_chunk(0, {'SPEAKER_00': [1, 0]}), second)
    assert reads.count('match_speakers_across_chunks') == 1


def test_the_threshold_is_read_once_per_merge_and_not_with_the_setting_off(calibrated, monkeypatch):
    chunks = [_chunk(n, {'SPEAKER_00': [1, 0]}) for n in range(4)]
    with patch.object(vp, 'chunk_match_threshold', return_value=0.70) as threshold:
        assert _merge(*chunks)[0] == ['SPEAKER_00'] * 4
        assert threshold.call_count == 1
        # One chunk with embeddings has no earlier voice to be compared with.
        _merge(chunks[0], _chunk(1, {'SPEAKER_00': None}))
        assert threshold.call_count == 1
        monkeypatch.setenv('MATCH_SPEAKERS_ACROSS_CHUNKS', 'false')
        assert _merge(*chunks)[0] == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_02', 'SPEAKER_03']
        assert threshold.call_count == 1


# ---------------------------------------------------------------------------
# A chunk that failed
# ---------------------------------------------------------------------------

class _FailsOnSecondChunk(_FakeConnector):
    def transcribe(self, request):
        if 'chunk1' in str(getattr(request, 'filename', '')):
            raise RuntimeError('service unavailable')
        return super().transcribe(request)


def test_a_failed_chunk_in_the_middle_does_not_break_the_match(calibrated, tmp_path):
    connector = _FailsOnSecondChunk(_response({'A': [1, 0], 'B': [0, 1]}), _response({'A': [0, 1], 'C': [1, 0]}))
    with app.app_context():
        merged = _chunked(tmp_path, None, None, None, connector=connector)
    assert connector.responses == []
    assert _stored_speakers(merged) == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_01', 'SPEAKER_00']
    lines = merged.text.splitlines()
    assert lines[2].startswith('[Chunk 2 transcription failed')
    assert lines[-2:] == ['[SPEAKER_01]: turn 0', '[SPEAKER_00]: turn 1']
    assert [s.start_time for s in merged.segments] == [0.0, 20.0, 20.0, 40.0]
    assert merged.speakers == ['SPEAKER_00', 'SPEAKER_01']
    assert merged.speaker_embeddings == {'SPEAKER_00': [1, 0], 'SPEAKER_01': [0, 1]}


# ---------------------------------------------------------------------------
# What a chunked run stores on the recording (#806)
# ---------------------------------------------------------------------------

def _run_chunked(recording, tmp_path, *responses):
    connector = _FakeConnector(*responses)

    def run(chunker):
        chunker.create_chunks.return_value = _chunks(tmp_path, len(responses))
        with patch('src.audio_chunking.extract_speaker_samples', return_value={}):
            return proc.transcribe_with_connector(
                app.app_context(), recording.id, recording.path, 'labels.mp3', time.time(),
                mime_type='audio/mpeg')

    _ingest(recording, connector, needs_chunking=True, task=run)
    return _stored(recording.id)


def test_a_chunked_run_stores_the_merged_embeddings_and_the_next_run_replaces_them(
        calibrated, recording, tmp_path, monkeypatch):
    monkeypatch.setattr(proc.time, 'sleep', lambda seconds: None)
    with app.app_context():
        spaces = [VoiceEmbeddingSpace(dimension=2), VoiceEmbeddingSpace(dimension=2)]
        db.session.add_all(spaces)
        db.session.commit()
        first_space, second_space = spaces[0].id, spaces[1].id
        try:
            monkeypatch.setattr(vp, 'current_space_id', lambda: first_space)
            speakers, embeddings = _run_chunked(
                recording, tmp_path, _response({'A': [1, 0], 'B': [0, 1]}),
                _response({'A': [0, 1], 'B': [1, 0], 'C': [-1, 0]}))
            assert speakers == ['SPEAKER_00', 'SPEAKER_01', 'SPEAKER_01', 'SPEAKER_00', 'SPEAKER_02']
            assert embeddings == {'SPEAKER_00': [1, 0], 'SPEAKER_01': [0, 1], 'SPEAKER_02': [-1, 0]}
            rec = db.session.get(Recording, recording.id)
            assert rec.speaker_embeddings_space_id == first_space
            rec.speaker_label_map = {'SPEAKER_02': 'Maha Raj'}
            db.session.commit()

            # The second run hears two voices, in another space.
            monkeypatch.setattr(vp, 'current_space_id', lambda: second_space)
            speakers, embeddings = _run_chunked(
                recording, tmp_path, _response({'A': [0, 1]}), _response({'A': [0, 1], 'B': [1, 0]}))
            assert speakers == ['SPEAKER_00', 'SPEAKER_00', 'SPEAKER_01']
            assert embeddings == {'SPEAKER_00': [0, 1], 'SPEAKER_01': [1, 0]}
            rec = db.session.get(Recording, recording.id)
            assert rec.speaker_embeddings_space_id == second_space
            assert rec.speaker_label_map is None

            # With the setting off, a third run leaves no embeddings and no space.
            monkeypatch.setenv('MATCH_SPEAKERS_ACROSS_CHUNKS', 'false')
            speakers, embeddings = _run_chunked(
                recording, tmp_path, _response({'A': [0, 1]}), _response({'A': [0, 1]}))
            assert speakers == ['SPEAKER_00', 'SPEAKER_01']
            assert not embeddings
            assert db.session.get(Recording, recording.id).speaker_embeddings_space_id is None
        finally:
            db.session.rollback()
            rec = db.session.get(Recording, recording.id)
            rec.speaker_embeddings_space_id = None
            db.session.commit()
            for space_id in (first_space, second_space):
                db.session.delete(db.session.get(VoiceEmbeddingSpace, space_id))
            db.session.commit()
