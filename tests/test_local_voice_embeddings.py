"""Optional speaker vectors through the real worker, without downloading a model.

SHARED-DB: use a unique local model fingerprint per test. Only the spaces
created by the test are removed. The backend's settings are read-only here.
"""

import hashlib
import logging
import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import Recording, Speaker, SystemSetting, VoiceEmbeddingSpace
from src.services import job_control, local_voice_embeddings as local, voice_embedding_check, voice_profiles as vp
from src.services.transcription import TranscriptionResponse, TranscriptionSegment
from src.utils import system_settings
from src.utils.ffmpeg_utils import FFmpegError
from tests.diarization_support import _run_chunked
from tests.diarization_support import (  # noqa: E402,F401  (recording is a fixture)
    _FakeConnector,
    _chunks,
    _incognito,
    _ingest,
    _stored,
    recording,
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv('LOCAL_SPEAKER_EMBEDDING_MODEL', raising=False)
    monkeypatch.delenv('LOCAL_SPEAKER_EMBEDDINGS', raising=False)
    monkeypatch.setattr(local, 'FINGERPRINT', 'local:test:' + uuid.uuid4().hex)
    monkeypatch.setattr(proc.time, 'sleep', lambda seconds: None)
    local._checked.clear()
    local._models.clear()
    # The state of the extractor is read from System Settings: every test
    # runs in an application context, as the worker and the pages do.
    with app.app_context():
        yield
    local._checked.clear()
    local._models.clear()
    with app.app_context():
        db.session.rollback()
        for space in VoiceEmbeddingSpace.query.filter_by(backend_fingerprint=local.FINGERPRINT):
            Recording.query.filter_by(speaker_embeddings_space_id=space.id).update({'speaker_embeddings_space_id': None})
            db.session.delete(space)
        SystemSetting.query.filter_by(key=vp.SETTING_LOCAL_SPACE).delete()
        db.session.commit()
        system_settings.save('local_speaker_embeddings', None)


@pytest.fixture
def model_file(monkeypatch, tmp_path):
    """The switch on, and a path with a file that is not the model."""
    path = tmp_path / 'model.onnx'
    path.write_bytes(b'no real weights')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDINGS', 'true')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', str(path))
    return str(path)


@pytest.fixture
def enabled(monkeypatch, model_file):
    """The extractor as in an image with the package and the expected model."""
    monkeypatch.setattr(local, '_installation_state', lambda path: (local.STATE_ACTIVE, None))
    return model_file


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
    with app.app_context():
        assert system_settings.setting('local_speaker_embeddings').default is False
        assert not local.active() and local.state() == local.STATE_OFF


def _clips(segments):
    return dict(local._windows(segments))


def test_only_speech_of_one_voice_alone_contributes():
    turns = [_segment(0, 30), _segment(1, 2, None), _segment(5, 29, 'SPEAKER_01'),
             _segment(30, 38), _segment(38, 45), _segment(45, 61, 'Unknown'),
             _segment(61, 90, 'An actual name'), _segment(90, 100, 'SPEAKER_01')]
    # SPEAKER_00 is alone from 29 to 45 (the turn that ends at 30, then two
    # whole turns) and around the unnamed voice at the start. SPEAKER_01 is
    # never alone for the speech minimum, and a name is not a diarizer label.
    assert _clips(reversed(turns)) == {'SPEAKER_00': [(29, 16), (2, 3), (0, 1)]}


@pytest.mark.parametrize('start,end', [(None, 5), (0, None), (-1, 10), (5, 4), (0, float('inf')),
                                       (float('nan'), 6), (7, 7)])
def test_a_segment_without_usable_times_is_skipped_and_the_others_count(start, end):
    """An untimed, reversed or zero-length segment among timed ones (F10)."""
    assert _clips([_segment(), _segment(start, end, 'SPEAKER_01'), _segment(30, 50, 'SPEAKER_01')]) == {
        'SPEAKER_00': [(0, 20)], 'SPEAKER_01': [(30, 20)]}


def test_sentence_level_segments_of_one_speaker_get_a_vector():
    """450 seconds of speech in 1.5-second segments with short pauses."""
    turns = [_segment(i * 1.6, i * 1.6 + 1.5) for i in range(300)]
    (clip,) = _clips(turns)['SPEAKER_00']
    assert clip == (0, local.MAX_SECONDS)


def test_sentences_between_other_voices_are_taken_one_by_one_up_to_the_audio_limit():
    turns = []
    for i in range(40):
        turns += [_segment(i * 4, i * 4 + 1.5), _segment(i * 4 + 2, i * 4 + 3.5, 'SPEAKER_01')]
    clips = _clips(turns)
    assert len(clips['SPEAKER_00']) == len(clips['SPEAKER_01']) == local.MAX_SECONDS / 1.5
    assert sum(seconds for _, seconds in clips['SPEAKER_00']) == local.MAX_SECONDS


def test_ten_millisecond_overlaps_at_speaker_changes_cost_ten_milliseconds():
    turns = [_segment(0, 20.01), _segment(20, 40.01, 'SPEAKER_01'), _segment(40, 60)]
    clips = _clips(turns)
    assert clips['SPEAKER_01'] == [(pytest.approx(20.01), pytest.approx(19.99))]
    # The longer stretch first, then the other one up to the audio limit.
    assert clips['SPEAKER_00'] == [(0, 20), (pytest.approx(40.01), pytest.approx(local.MAX_SECONDS - 20))]


def test_the_speech_minimum_and_the_limits_apply(monkeypatch):
    turns = [_segment(i * 4, i * 4 + 2) for i in range(12)]
    assert len(_clips(turns)['SPEAKER_00']) == 12
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 25)
    assert not _clips(turns)
    # A stretch shorter than MIN_CLIP_SECONDS is not decoded.
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 2)
    assert _clips([_segment(0, 3), _segment(10, 10.5)]) == {'SPEAKER_00': [(0, 3)]}


def test_more_speakers_than_the_limit_keep_those_with_the_most_speech(caplog):
    count = local.MAX_SPEAKERS + 3
    many = [_segment(i * 100, i * 100 + 20 + i, f'SPEAKER_{i:02d}') for i in range(count)]
    with caplog.at_level(logging.INFO, logger=local.logger.name):
        clips = _clips(many)
    assert len(clips) == local.MAX_SPEAKERS
    assert set(clips) == {f'SPEAKER_{i:02d}' for i in range(3, count)}
    assert f'{local.MAX_SPEAKERS} of {count} labels' in caplog.text


@pytest.mark.parametrize('amplitude,seconds', [(0, 20), (0.0001, 20), (float('nan'), 20), (0.5, 14)])
def test_silent_or_short_reads_do_not_reach_the_model(enabled, amplitude, seconds):
    with patch.object(local, '_decode', return_value=np.full(local.SAMPLE_RATE * seconds, amplitude)), \
            patch.object(local, '_extractor') as model:
        assert local.extract([('source', [_segment()])], Mock()) is None
        model.return_value.create_stream.assert_not_called()


@pytest.mark.parametrize('output', [[], [1], [0] * 192, [float('nan')] * 192, [float('inf')] * 192])
def test_invalid_vectors_are_discarded(enabled, output):
    with patch.object(local, '_decode', return_value=np.ones(local.SAMPLE_RATE * 20)), \
            patch.object(local, '_extractor') as model:
        model.return_value.compute.return_value = output
        assert local.extract([('source', [_segment()])], Mock()) is None


def test_one_decode_failure_skips_that_clip_and_not_the_recording(enabled):
    turns = [_segment(0, 10), _segment(12, 20, 'SPEAKER_01'), _segment(20, 28)]
    reads = iter([FFmpegError('boom'), np.ones(local.SAMPLE_RATE * 8), np.ones(local.SAMPLE_RATE * 8)])

    def decode(path, start, seconds):
        value = next(reads)
        if isinstance(value, Exception):
            raise value
        return value

    with patch.object(local, '_decode', side_effect=decode), patch.object(local, '_extractor') as model, \
            patch.object(vp, 'MIN_SPEECH_SECONDS', 8):
        model.return_value.compute.return_value = _voice()
        with app.app_context():
            _, (vectors,) = local.extract([('source', turns)], Mock())
    # The first clip of SPEAKER_00 failed; its second clip and SPEAKER_01 gave vectors.
    assert set(vectors) == {'SPEAKER_00', 'SPEAKER_01'}


def _causes(caplog):
    return [r.getMessage() for r in caplog.records if 'not active' in r.getMessage()]


def test_the_package_is_checked_before_the_file_and_the_cause_is_logged_once(model_file, caplog):
    with patch.object(local, 'find_spec', return_value=None), patch.object(local, '_decode') as decode, \
            caplog.at_level(logging.INFO, logger=local.logger.name):
        with app.app_context():
            assert local.state() == local.STATE_NO_PACKAGE
            for _ in range(3):
                assert local.extract([('source', [_segment()])], Mock()) is None
        decode.assert_not_called()
    assert len(_causes(caplog)) == 1 and 'sherpa-onnx package is not installed' in caplog.text


def test_a_missing_model_file_is_named_with_its_path_once(monkeypatch, tmp_path, caplog):
    path = str(tmp_path / 'absent.onnx')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDINGS', 'true')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', path)
    with patch.object(local, 'find_spec', return_value=object()), patch.object(local, '_decode') as decode, \
            caplog.at_level(logging.INFO, logger=local.logger.name):
        with app.app_context():
            for _ in range(3):
                assert local.extract([('source', [_segment()])], Mock()) is None
            assert local.state() == local.STATE_NO_MODEL_FILE
        decode.assert_not_called()
    assert _causes(caplog) == [
        f'Local speaker embeddings are not active: model file not found at {path}. '
        'Transcripts are stored without voice vectors.']


def test_a_wrong_file_is_refused_by_its_digest_which_is_computed_once(model_file, caplog):
    with patch.object(local, 'find_spec', return_value=object()), patch.object(local, '_decode') as decode, \
            patch.object(local.hashlib, 'file_digest', wraps=hashlib.file_digest) as digest, \
            caplog.at_level(logging.INFO, logger=local.logger.name):
        with app.app_context():
            for _ in range(3):
                assert local.extract([('source', [_segment()])], Mock()) is None
            assert local.state() == local.STATE_WRONG_MODEL and not local.active()
        decode.assert_not_called()
    assert digest.call_count == 1
    assert len(_causes(caplog)) == 1 and f'the file at {model_file} is not the expected model' in caplog.text


def test_a_model_that_cannot_be_loaded_is_not_tried_for_the_next_recording(enabled, caplog):
    library = Mock()
    library.SpeakerEmbeddingExtractor.side_effect = RuntimeError('bad graph in /private/path')
    with patch.dict('sys.modules', {'sherpa_onnx': library}), patch.object(local, '_decode') as decode, \
            caplog.at_level(logging.INFO, logger=local.logger.name):
        with app.app_context():
            for _ in range(3):
                assert local.extract([('source', [_segment()])], Mock()) is None
            assert local.state() == local.STATE_LOAD_FAILED
        decode.assert_not_called()
    assert library.SpeakerEmbeddingExtractor.call_count == 1
    assert len(_causes(caplog)) == 1 and 'could not be loaded (RuntimeError)' in caplog.text
    assert '/private/path' not in caplog.text


def test_the_switch_turns_the_extractor_off_and_the_saved_value_wins(enabled, recording, monkeypatch):
    with app.app_context():
        assert local.state() == local.STATE_ACTIVE
        # Without a saved value and without the variable, the switch is off.
        monkeypatch.delenv('LOCAL_SPEAKER_EMBEDDINGS')
        assert local.state() == local.STATE_OFF and not local.active()
        system_settings.save('local_speaker_embeddings', 'true')
        assert local.active()
        monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDINGS', 'true')
        system_settings.save('local_speaker_embeddings', 'false')
        assert local.status() == {'state': 'off', 'enabled': False, 'model_path': enabled, 'space_id': None}
    with patch.object(local, '_extract') as infer:
        _ingest(recording, _FakeConnector(_reply()))
        infer.assert_not_called()
    assert _stored(recording.id) == (['SPEAKER_00'], None)


def test_without_the_variable_the_model_is_the_file_of_the_image(monkeypatch, tmp_path, caplog):
    """One switch turns the feature on: no path is configured. Where the
    file of the image is absent (an installation from source), the state
    names that path."""
    assert local.model_path() == local.BUNDLED_MODEL_PATH
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', '   ')
    assert local.model_path() == local.BUNDLED_MODEL_PATH
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDINGS', 'true')
    absent = str(tmp_path / 'image' / 'model.onnx')
    monkeypatch.setattr(local, 'BUNDLED_MODEL_PATH', absent)
    with patch.object(local, 'find_spec', return_value=object()), \
            caplog.at_level(logging.INFO, logger=local.logger.name), app.app_context():
        assert local.state() == local.STATE_NO_MODEL_FILE
        assert local.status()['model_path'] == absent
    assert f'model file not found at {absent}' in caplog.text
    # Another copy of the model is named by the variable.
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', '/srv/models/campplus.onnx')
    assert local.model_path() == '/srv/models/campplus.onnx'


def test_the_job_shows_the_step_while_the_vectors_are_computed(enabled):
    job = Mock()
    with patch.object(local, '_decode', return_value=np.ones(local.SAMPLE_RATE * 20)), \
            patch.object(local, '_extractor') as model:
        model.return_value.compute.return_value = _voice()
        with app.app_context():
            assert local.extract([('source', [_segment()])], job)
    assert job.detail.call_args_list[0].args == (local.STAGE_DETAIL,)
    assert {call.args for call in job.detail.call_args_list} == {('voices',)}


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
    assert row.speaker_embeddings_space_id == local.space_id()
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
    with patch.object(local, '_extract', side_effect=error), patch.object(local, '_extractor'):
        _ingest(recording, connector)
    assert len(connector.requests) == 1
    assert _stored(recording.id) == (['SPEAKER_00'], None)
    assert 'private.wav' not in caplog.text


def test_no_vectors_without_a_space(enabled, recording):
    with patch.object(local, '_extract', return_value={'SPEAKER_00': _voice()}), \
            patch.object(local, '_extractor'), \
            patch.object(local, 'space_id', side_effect=RuntimeError('unavailable')):
        _ingest(recording, _FakeConnector(_reply()))
    assert _stored(recording.id) == (['SPEAKER_00'], None)


def test_identical_legacy_voice_of_the_same_dimension_is_not_a_local_match(enabled, recording):
    user_id = db.session.get(Recording, recording.id).user_id
    person = Speaker(user_id=user_id, name='Avery', average_embedding=vp.to_bytes(_voice()), embedding_count=3)
    db.session.add(person)
    db.session.commit()
    try:
        with patch.object(local, '_extract', return_value={'SPEAKER_00': _voice()}), patch.object(local, '_extractor'):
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

    def infer(model, path, segments, job):
        paths.append(os.path.basename(path))
        assert segments[0].start_time == 0
        return {segments[0].speaker: _voice()}

    with patch.object(local, '_extract', side_effect=infer), patch.object(local, '_extractor'), \
            patch.object(vp, 'calibrated_threshold', return_value=.85) as threshold:
        speakers, vectors = _run_chunked(recording, tmp_path, _reply(), _reply(label='B'))
    assert paths == ['chunk0.mp3', 'chunk1.mp3']
    assert speakers == ['SPEAKER_00', 'SPEAKER_00']
    assert vectors == {'SPEAKER_00': _voice()}
    assert db.session.get(Recording, recording.id).speaker_embeddings_space_id == local.space_id()
    threshold.assert_called_once_with(local.space_id())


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
    with patch.object(local, '_extractor'), pytest.raises(job_control.JobCanceled), app.app_context():
        local.extract([('audio', [_segment()])], job)


def test_concurrent_first_use_creates_one_space_and_leaves_native_initialization_possible():
    def allocate(_):
        with app.app_context():
            return local.space_id(create=True)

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


# ---------------------------------------------------------------------------
# Automatic labelling of a recording with local vectors
# ---------------------------------------------------------------------------

@pytest.fixture
def labelled(enabled, recording):
    """run(vectors, model_names): a two-speaker recording of a user with
    automatic labelling on, the voice profile "Ana" in the local space and
    the saved speaker "Bea" without a voice. vectors are what the extractor
    returns; model_names is the answer of the contextual match. Returns the
    stored speakers and the candidate names of each contextual call."""
    from src.models import SpeakerSnippet, SpeakerVoiceSample, User
    row = db.session.get(Recording, recording.id)
    user = db.session.get(User, row.user_id)
    # The space is registered through a connection of its own: before this
    # session writes, as in the worker.
    space = local.space_id(create=True)
    user.auto_speaker_labelling = True
    ana = Speaker(user_id=user.id, name='Ana', use_count=1)
    db.session.add_all([ana, Speaker(user_id=user.id, name='Bea', use_count=1)])
    db.session.flush()
    db.session.add(SpeakerVoiceSample(
        user_id=user.id, speaker_id=ana.id, embedding=vp.to_bytes(np.asarray(_voice(0), dtype=np.float32)),
        dimension=local.DIMENSION, space_id=space, source='confirmed', weight=1.0))
    db.session.commit()
    vp._calibration_cache.clear()
    user_id = user.id

    def run(vectors, model_names, native=None):
        asked = []

        def contextual(transcription, user_id, candidate_names=None, recording=None):
            asked.append(list(candidate_names))
            return dict(model_names)

        reply = TranscriptionResponse(
            text='one two', speakers=['A', 'B'], speaker_embeddings=native,
            segments=[_segment(0, 20, 'A'), _segment(20, 40, 'B')])
        with patch.object(local, '_extract', return_value=vectors), patch.object(local, '_extractor'), \
                patch('src.services.speaker_identification.identify_speakers_from_transcript', side_effect=contextual), \
                patch('src.services.speaker_snippets.create_speaker_snippets', return_value=0):
            _ingest(recording, _FakeConnector(reply))
        samples = sorted((sample.speaker.name, sample.label, sample.source) for sample in
                         SpeakerVoiceSample.query.filter_by(user_id=user_id, recording_id=recording.id))
        return _stored(recording.id)[0], asked, samples

    yield run
    db.session.rollback()
    speakers = [speaker.id for speaker in Speaker.query.filter_by(user_id=user_id)]
    SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speakers)).delete(synchronize_session=False)
    SpeakerVoiceSample.query.filter_by(user_id=user_id).delete()
    Speaker.query.filter_by(user_id=user_id).delete()
    db.session.commit()


def test_a_speaker_without_a_voice_match_is_labelled_from_the_context(labelled):
    """The voice names SPEAKER_00. The contextual match is asked for the rest:
    the name the voice gave is not a candidate, and an answer for the voice
    that has a name is not applied."""
    speakers, asked, samples = labelled({'SPEAKER_00': _voice(0), 'SPEAKER_01': _voice(5)},
                                        {'SPEAKER_00': 'Bea', 'SPEAKER_01': 'Bea'})
    assert speakers == ['Ana', 'Bea']
    assert asked == [['Bea']]
    # Only the voice match trains a profile: a name from the context is a guess.
    assert samples == [('Ana', 'SPEAKER_00', 'auto')]


def test_no_voice_match_at_all_leaves_the_labelling_to_the_context(labelled):
    speakers, asked, samples = labelled({'SPEAKER_00': _voice(7), 'SPEAKER_01': _voice(5)},
                                        {'SPEAKER_00': '', 'SPEAKER_01': 'Bea'})
    assert speakers == ['SPEAKER_00', 'Bea']
    assert asked == [['Ana', 'Bea']]
    assert samples == []


def test_the_context_is_not_asked_when_the_voice_named_every_speaker(labelled):
    from src.models import SpeakerVoiceSample
    bea = Speaker.query.filter_by(name='Bea').order_by(Speaker.id.desc()).first()
    db.session.add(SpeakerVoiceSample(
        user_id=bea.user_id, speaker_id=bea.id, embedding=vp.to_bytes(np.asarray(_voice(5), dtype=np.float32)),
        dimension=local.DIMENSION, space_id=local.space_id(), source='confirmed', weight=1.0))
    db.session.commit()
    speakers, asked, _ = labelled({'SPEAKER_00': _voice(0), 'SPEAKER_01': _voice(5)}, {'SPEAKER_01': 'Ana'})
    assert speakers == ['Ana', 'Bea']
    assert asked == []


def test_vectors_of_the_transcription_service_never_reach_the_contextual_match(labelled):
    """As before the local vectors: a recording with vectors of the service
    is labelled by voice alone."""
    speakers, asked, _ = labelled(None, {'SPEAKER_00': 'Bea', 'SPEAKER_01': 'Bea'},
                                  native={'A': _voice(1), 'B': _voice(2)})
    assert speakers == ['SPEAKER_00', 'SPEAKER_01']
    assert asked == []


def _real_model():
    """The model file for the test below: SPEAKR_TEST_CAMPLUS, else the file of the image."""
    path = os.environ.get('SPEAKR_TEST_CAMPLUS') or local.BUNDLED_MODEL_PATH
    return path if os.path.isfile(path) else None


@pytest.mark.skipif(not (_real_model() and local.find_spec('sherpa_onnx')),
                    reason='needs the sherpa-onnx package (requirements-voice.lock) and the CAM++ model file: '
                           'both are in the Docker images; elsewhere set SPEAKR_TEST_CAMPLUS to the path of the file')
def test_real_extractor_on_the_bundled_canary(monkeypatch):
    """Runs where the package and the model are: in an image, or with
    SPEAKR_TEST_CAMPLUS set to the path of the model file. The test jobs
    install requirements.lock alone and download no model, so it is skipped
    there; the image smoke job runs the same extraction in the built image
    (scripts/check_speaker_model.py)."""
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDINGS', 'true')
    monkeypatch.setenv('LOCAL_SPEAKER_EMBEDDING_MODEL', _real_model())
    monkeypatch.setattr(vp, 'MIN_SPEECH_SECONDS', 10)
    with app.app_context():
        assert local.active()
        sid, (vectors,) = local.extract([(voice_embedding_check.CANARY_PATH, [_segment(end=12)])], Mock())
        assert sid == local.space_id()
        vector = vectors['SPEAKER_00']
        assert len(vector) == 192 and np.linalg.norm(vector) == pytest.approx(1)
