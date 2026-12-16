"""Optional speaker vectors through the real worker, without downloading a model.

SHARED-DB: use a unique local model fingerprint per test. Only the spaces
created by the test are removed. The backend's settings are read-only here.
"""

import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import Recording, Speaker, VoiceEmbeddingSpace
from src.services import job_control, local_voice_embeddings as local, voice_embedding_check, voice_profiles as vp
from src.services.transcription import TranscriptionResponse, TranscriptionSegment
from tests.test_chunk_voice_matching import _run_chunked
from tests.test_diarization_label_normalization import (  # noqa: F401
    _FakeConnector, _chunks, _incognito, _ingest, _stored, recording,
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv('LOCAL_SPEAKER_EMBEDDING_MODEL', raising=False)
    monkeypatch.setattr(local, 'FINGERPRINT', 'local:test:' + uuid.uuid4().hex)
    monkeypatch.setattr(proc.time, 'sleep', lambda seconds: None)
    yield
    with app.app_context():
        for space in VoiceEmbeddingSpace.query.filter_by(backend_fingerprint=local.FINGERPRINT):
            Recording.query.filter_by(speaker_embeddings_space_id=space.id).update({'speaker_embeddings_space_id': None})
            db.session.delete(space)
        db.session.commit()


@pytest.fixture
def enabled(monkeypatch, tmp_path):
    path = tmp_path / 'model.onnx'
    path.write_bytes(b'no real weights')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', str(path))
    return str(path)


def _segment(start=0, end=20, label='SPEAKER_00'):
    return TranscriptionSegment('hello', label, start, end)


def _reply(embeddings=None, label='A'):
    return TranscriptionResponse(text='hello', segments=[_segment(label=label)], speakers=[label],
                                 speaker_embeddings=embeddings)


def _voice(index=0):
    return [float(i == index) for i in range(local.DIMENSION)]


def test_off_by_default_does_no_work(recording):
    connector = _FakeConnector(_reply())
    with patch.object(local, '_extract') as infer:
        _ingest(recording, connector)
        infer.assert_not_called()
    assert _stored(recording.id) == (['SPEAKER_00'], None)
    assert not local.configured()


def test_only_complete_uninterrupted_turns_can_contribute():
    turns = [_segment(0, 30), _segment(1, 2, None), _segment(5, 29, 'SPEAKER_01'),
             _segment(30, 38), _segment(38, 45), _segment(45, 61, 'Unknown'),
             _segment(61, 90, 'An actual name'), _segment(90, 100, 'SPEAKER_01')]
    assert list(local._windows(reversed(turns))) == [('SPEAKER_00', [(30, 8), (38, 7)])]


@pytest.mark.parametrize('start,end', [(None, 5), (0, None), (-1, 10), (5, 4), (0, float('inf')), (float('nan'), 6)])
def test_missing_or_invalid_times_preclude_reliable_samples(start, end):
    assert not list(local._windows([_segment(), _segment(start, end, 'SPEAKER_01')]))


def test_both_the_profile_gate_and_the_decoding_limits_apply(monkeypatch):
    turns = [_segment(i * 2, (i + 1) * 2) for i in range(12)]
    assert len(list(local._windows(turns))[0][1]) == local.MAX_TURNS
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 17)
    assert not list(local._windows(turns))
    many = [_segment(i * 60, i * 60 + 60, f'SPEAKER_{i:02d}') for i in range(35)]
    assert len(list(local._windows(many))) == local.MAX_SPEAKERS
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 25)
    assert not list(local._windows(many))


@pytest.mark.parametrize('amplitude,seconds', [(0, 20), (0.0001, 20), (float('nan'), 20), (0.5, 14)])
def test_silent_or_short_reads_do_not_reach_the_model(enabled, amplitude, seconds):
    with patch.object(local, '_decode', return_value=np.full(local.SAMPLE_RATE * seconds, amplitude)), \
            patch.object(local, '_extractor') as model:
        assert local.extract([('source', [_segment()])], Mock()) is None
        model.assert_not_called()


@pytest.mark.parametrize('output', [[], [1], [0] * 192, [float('nan')] * 192, [float('inf')] * 192])
def test_invalid_vectors_are_discarded(enabled, output):
    with patch.object(local, '_decode', return_value=np.ones(local.SAMPLE_RATE * 20)), \
            patch.object(local, '_extractor') as model:
        model.return_value.compute.return_value = output
        assert local.extract([('source', [_segment()])], Mock()) is None


def test_checksum_is_verified_before_loading_the_optional_library(enabled):
    with pytest.raises(ValueError, match='checksum'):
        local._extractor(enabled, os.stat(enabled).st_mtime_ns)


def test_a_single_recording_uses_normalized_labels_and_its_own_space(enabled, recording):
    connector = _FakeConnector(_reply())
    connector.responses[0].segments[0].end_time = 1234
    before = vp.current_space_id(), vp.legacy_space_id()
    with patch.object(local, '_decode', return_value=np.ones(24 * local.SAMPLE_RATE)) as decode, \
            patch.object(local, '_extractor') as model:
        model.return_value.compute.return_value = [x * 2 for x in _voice()]
        _ingest(recording, connector)
    decode.assert_called_once_with(recording.path, 0, 24)
    assert _stored(recording.id) == (['SPEAKER_00'], {'SPEAKER_00': _voice()})
    row = db.session.get(Recording, recording.id)
    assert row.speaker_embeddings_space_id == local._space_id()
    assert row.speaker_embeddings_space_id not in before
    assert before == (vp.current_space_id(), vp.legacy_space_id())

    # Reprocessing with native vectors must retire the old space, even at 192 dimensions.
    with patch.object(local, '_extract') as infer:
        _ingest(recording, _FakeConnector(_reply({'A': _voice(1)})))
        infer.assert_not_called()
    assert _stored(recording.id)[1] == {'SPEAKER_00': _voice(1)}
    assert row.speaker_embeddings_space_id == before[0]


@pytest.mark.parametrize('error', [FileNotFoundError('private.wav'), ImportError(), subprocess.TimeoutExpired('ffmpeg', 15)])
def test_enrichment_failure_keeps_asr_and_does_not_repeat_it(enabled, recording, error, caplog):
    connector = _FakeConnector(_reply())
    with patch.object(local, '_extract', side_effect=error):
        _ingest(recording, connector)
    assert len(connector.requests) == 1
    assert _stored(recording.id) == (['SPEAKER_00'], None)
    assert 'private.wav' not in caplog.text


def test_no_vectors_without_a_space(enabled, recording):
    with patch.object(local, '_extract', return_value={'SPEAKER_00': _voice()}), \
            patch.object(local, '_space_id', side_effect=RuntimeError('unavailable')):
        _ingest(recording, _FakeConnector(_reply()))
    assert _stored(recording.id) == (['SPEAKER_00'], None)


def test_identical_legacy_voice_of_the_same_dimension_is_not_a_local_match(enabled, recording):
    user_id = db.session.get(Recording, recording.id).user_id
    person = Speaker(user_id=user_id, name='Avery', average_embedding=vp.to_bytes(_voice()), embedding_count=3)
    db.session.add(person)
    db.session.commit()
    try:
        with patch.object(local, '_extract', return_value={'SPEAKER_00': _voice()}):
            _ingest(recording, _FakeConnector(_reply()))
        db.session.expire_all()
        row = db.session.get(Recording, recording.id)
        assert vp.find_matches(_voice(), user_id, vp.legacy_space_id(), threshold=.70)
        assert vp.find_matches(_voice(), user_id, row.speaker_embeddings_space_id, threshold=.70) == []
    finally:
        db.session.delete(person)
        db.session.commit()


def test_voice_matching_uses_the_local_calibration_and_the_actual_chunk_paths(enabled, recording, tmp_path):
    paths = []

    def infer(model_path, path, segments, job):
        paths.append(os.path.basename(path))
        assert model_path == enabled and segments[0].start_time == 0
        return {segments[0].speaker: _voice()}

    with patch.object(local, '_extract', side_effect=infer), patch.object(vp, 'calibrated_threshold', return_value=.85) as threshold:
        speakers, vectors = _run_chunked(recording, tmp_path, _reply(), _reply(label='B'))
    assert paths == ['chunk0.mp3', 'chunk1.mp3']
    assert speakers == ['SPEAKER_00', 'SPEAKER_00']
    assert vectors == {'SPEAKER_00': _voice()}
    assert db.session.get(Recording, recording.id).speaker_embeddings_space_id == local._space_id()
    threshold.assert_called_once_with(local._space_id())


def test_a_native_vector_in_the_last_chunk_rules_out_local_inference_everywhere(enabled, recording, tmp_path):
    with patch.object(local, '_extract') as infer:
        speakers, vectors = _run_chunked(recording, tmp_path, _reply(), _reply({'A': _voice()}))
        infer.assert_not_called()
    assert speakers == ['SPEAKER_00', 'SPEAKER_01']
    assert vectors == {'SPEAKER_01': _voice()}


def test_disabling_cross_chunk_matching_skips_local_work(enabled, recording, tmp_path, monkeypatch):
    monkeypatch.setenv('MATCH_SPEAKERS_ACROSS_CHUNKS', 'false')
    with patch.object(local, '_extract') as infer:
        assert _run_chunked(recording, tmp_path, _reply(), _reply()) == (['SPEAKER_00', 'SPEAKER_01'], None)
        infer.assert_not_called()


@pytest.mark.parametrize('chunked', [False, True])
def test_incognito_never_invokes_the_extractor(enabled, tmp_path, chunked):
    chunker = MagicMock()
    chunker.create_chunks.return_value = _chunks(tmp_path, 2)
    with patch.object(local, 'extract') as extract, patch('src.audio_chunking.extract_speaker_samples', return_value={}):
        result = _incognito(tmp_path, _FakeConnector(_reply(), _reply()), needs_chunking=chunked, chunker=chunker)
    assert result['error'] is None
    extract.assert_not_called()


def test_cancellation_still_propagates(enabled):
    job = Mock()
    job.check_cancel.side_effect = job_control.JobCanceled(1)
    with pytest.raises(job_control.JobCanceled):
        local.extract([('audio', [_segment()])], job)


def test_concurrent_first_use_creates_one_space_and_leaves_native_initialization_possible():
    def allocate(_):
        with app.app_context():
            return local._space_id()

    with ThreadPoolExecutor(max_workers=4) as workers:
        ids = list(workers.map(allocate, range(8)))
    assert len(set(ids)) == 1
    with app.app_context():
        space = VoiceEmbeddingSpace.query.filter_by(backend_fingerprint=local.FINGERPRINT).one()
        assert space.id == ids[0] and space.dimension == 192 and space.canary_embedding is None
        backend = Mock()
        with patch('src.models.VoiceEmbeddingSpace') as spaces:
            spaces.query.all.return_value = [space]
            voice_embedding_check._initialize_spaces(backend, {'embedding': _voice(), 'backend_fingerprint': 'host'})
            backend.register_space.assert_called_once_with(_voice(), 'host')


@pytest.mark.skipif(not os.environ.get('SPEAKR_TEST_CAMPLUS'), reason='optional local CAM++ weights')
def test_real_extractor_on_the_bundled_canary(monkeypatch):
    """Set SPEAKR_TEST_CAMPLUS to the read-only model path to run this offline."""
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', os.environ['SPEAKR_TEST_CAMPLUS'])
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 10)
    assert local.configured()
    with app.app_context():
        sid, (vectors,) = local.extract([(voice_embedding_check.CANARY_PATH, [_segment(end=12)])], Mock())
        assert sid == local._space_id()
        vector = vectors['SPEAKER_00']
        assert len(vector) == 192 and np.linalg.norm(vector) == pytest.approx(1)
