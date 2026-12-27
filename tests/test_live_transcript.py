"""The live text of a recording as its transcript (src/services/live_transcript.py)."""

import io
import json
import os
import wave
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from src.app import app, db
from src.models import LiveText, LiveTextSegment, Recording, TranscriptionUsage
from src.services import live_text, live_transcript
from src.services.transcription import TranscriptionRequest, TranscriptionResponse, TranscriptionSegment
from src.services.transcription.base import BaseTranscriptionConnector, TranscriptionCapability
from tests.request_body_support import make_world

RATE = 16000


def sound(*parts):
    """Samples of (seconds, loud) parts."""
    rng = np.random.default_rng(1)
    return np.concatenate([rng.normal(0, 0.1 if loud else 0.0002, int(seconds * RATE)) for seconds, loud in parts])


def write(path, samples):
    with wave.open(str(path), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
    return str(path)


class Service(BaseTranscriptionConnector):
    PROVIDER_NAME = 'fake'
    CAPABILITIES = {TranscriptionCapability.DIARIZATION}

    def __init__(self):
        self.config, self.requests, self.turns, self.error = {}, [], None, None

    def _validate_config(self):
        pass

    def health_check(self):
        return True

    @classmethod
    def get_config_schema(cls):
        return {}

    def transcribe(self, request):
        data = request.audio_file.read()
        with wave.open(io.BytesIO(data)) as wav:
            self.requests.append((request, wav.getnframes() / RATE))
        if self.error:
            raise self.error
        return TranscriptionResponse(text='late words', segments=[
            TranscriptionSegment(text='late words', start_time=0.5, end_time=1.5)])

    def can_label_speakers(self):
        return self.turns is not None

    def label_speakers(self, request):
        assert request.audio_file.read(4) == b'RIFF'
        return self.turns


class Job:
    def check_cancel(self):
        pass


@pytest.fixture(scope='module')
def world():
    with make_world() as ids:
        yield ids


@pytest.fixture
def settings():
    values = {'enable_live_text': True, 'disable_browser_recording': False, 'live_text_as_transcript': True}
    real = live_text.system_settings.get
    with patch.object(live_text.system_settings, 'get', side_effect=lambda k: values[k] if k in values else real(k)):
        yield values


@pytest.fixture
def make(world, settings, tmp_path):
    """make(samples, covered=..., rows=...) -> (recording, path, service, request)."""
    made = []

    def build(samples, covered, rows=(), length_ms=None, language='en', key=None, diarize=False):
        service = Service()
        recording = Recording(user_id=world['owner'], title='t', status='PENDING')
        db.session.add(recording)
        db.session.flush()
        live = LiveText(user_id=world['owner'], recording_id=recording.id, language=language,
                        covered=json.dumps(covered if isinstance(covered, dict) else {'': covered}),
                        length_ms=round(len(samples) / RATE * 1000) if length_ms is None else length_ms,
                        settings_key=key or live_transcript.settings_key(service, None, 'en', None, None))
        db.session.add(live)
        db.session.flush()
        for start, end, text, *words in rows:
            db.session.add(LiveTextSegment(live_text_id=live.id, piece=1, start_ms=start, end_ms=end, text=text,
                                           words=json.dumps(words[0]) if words else None))
        db.session.commit()
        made.append(recording.id)
        request = TranscriptionRequest(audio_file=None, filename='a.wav', language='en', diarize=diarize)
        return recording, write(tmp_path / f'{recording.id}.wav', samples), service, request

    with app.app_context():
        yield build
        db.session.rollback()
        for rid in made:
            live_transcript.forget(rid)
            Recording.query.filter_by(id=rid).delete()
        db.session.commit()


def run(recording, path, service, request):
    sent = []
    return live_transcript.from_live_text(recording, path, service, request, Job(), sent.append), sent


ROWS = [(0, 9000, 'one two'), (9000, 18000, 'three')]


def test_a_complete_live_text_is_the_transcript_without_a_request(make):
    recording, path, service, request = make(sound((18, True)), [[0, 18000]], ROWS)
    response, sent = run(recording, path, service, request)
    assert response.text == 'one two three' and not response.has_diarization()
    assert service.requests == [] and sent == []


def test_only_the_missing_sound_is_sent_and_its_text_is_put_in_place(make):
    recording, path, service, request = make(
        sound((10, True), (1, False), (3, True), (2, False), (10, True)), [[0, 10000], [16000, 26000]],
        [(0, 9000, 'first'), (16000, 25000, 'last')])
    response, sent = run(recording, path, service, request)
    assert response.text == 'first late words last'
    ((gap, seconds),) = service.requests
    assert seconds == pytest.approx(3.6, abs=0.1) and sent == [pytest.approx(3.6, abs=0.1)]
    assert gap.language == 'en' and gap.diarize is False


def test_silence_that_was_left_out_is_not_sent(make):
    recording, path, service, request = make(
        sound((8, True), (30, False), (8, True)), [[0, 8100], [37900, 46000]],
        [(0, 8000, 'one two'), (38000, 45000, 'three')])
    assert run(recording, path, service, request)[0].text == 'one two three'
    assert service.requests == []


def test_a_short_click_in_a_gap_is_not_sent():
    heard = np.zeros(500, dtype=bool)
    heard[200:210] = True       # 200 ms
    assert live_transcript.missing([[0, 1000], [9000, 10000]], heard, 10000) == []


def test_gaps_across_a_piece_stay_apart_and_across_silence_are_joined():
    heard = np.ones(1000, dtype=bool)
    assert len(live_transcript.missing([[5000, 6000]], heard, 20000)) == 2
    heard = np.zeros(1000, dtype=bool)
    heard[100:200] = heard[250:350] = True
    assert len(live_transcript.missing([], heard, 20000)) == 1


def test_a_long_gap_is_cut_at_a_quiet_place():
    levels = np.full(400 * 50, 0.1)
    levels[295 * 50] = 0.0
    assert list(live_transcript._parts(0, 400000, levels)) == [(0, 295000), (295000, 400000)]


@pytest.mark.parametrize('case', [
    dict(length_ms=12000), dict(key='x' * 64), dict(covered=[[0, 8000]]), dict(covered=[], rows=[])],
    ids=['other length', 'other settings', 'most missing', 'nothing'])
def test_a_live_text_that_does_not_fit_is_not_used(make, case):
    case = {'covered': [[0, 18000]], 'rows': ROWS, **case}
    recording, path, service, request = make(sound((18, True)), **case)
    assert run(recording, path, service, request) == (None, [])


def test_off_or_without_live_text_nothing_is_read(make, settings):
    recording, path, service, request = make(sound((18, True)), [[0, 18000]], ROWS)
    settings['live_text_as_transcript'] = False
    assert run(recording, path, service, request)[0] is None
    settings['live_text_as_transcript'] = True
    live_transcript.forget(recording.id)
    assert run(recording, '/does/not/exist', service, request)[0] is None


def test_an_error_leads_to_the_full_transcription_and_its_text_is_not_logged(make, caplog):
    recording, path, service, request = make(
        sound((18, True), (3, True)), [[0, 18000]], ROWS)
    service.error = RuntimeError('said something private')
    assert run(recording, path, service, request)[0] is None
    assert 'private' not in caplog.text


def turns(*items):
    return TranscriptionResponse(text='', segments=[
        TranscriptionSegment(text='', speaker=s, start_time=a, end_time=b) for a, b, s in items],
        speaker_embeddings={'SPEAKER_00': [1.0], 'SPEAKER_01': [2.0], 'SPEAKER_09': [3.0]})


def test_speakers_come_from_the_whole_recording(make):
    words = [[0, 400, 'Shall'], [400, 900, 'we?'], [5000, 5400, 'Yes.'], [6000, 9000, 'Good.']]
    recording, path, service, request = make(
        sound((9, True)), [[0, 9000]], [(0, 9000, 'Shall we? Yes. Good.', words)], diarize=True)
    service.turns = turns((0, 4, 'SPEAKER_00'), (4.8, 5.5, 'SPEAKER_01'), (5.8, 9, 'SPEAKER_00'))
    response, _ = run(recording, path, service, request)
    assert [(s.speaker, s.text, s.start_time) for s in response.segments] == [
        ('SPEAKER_00', 'Shall we?', 0.0), ('SPEAKER_01', 'Yes.', 5.0), ('SPEAKER_00', 'Good.', 6.0)]
    assert set(response.speaker_embeddings) == {'SPEAKER_00', 'SPEAKER_01'}
    assert json.loads(response.to_storage_format())[1]['sentence'] == 'Yes.'


def test_with_overlap_the_shorter_turn_gets_the_word():
    rows = [(5000, 5400, 'Yes', [[5000, 5400, 'Yes']])]
    (segment,) = live_transcript.with_speakers(rows, turns((0, 9, 'A'), (4.9, 5.5, 'B')).segments)
    assert segment.speaker == 'B'


def test_a_service_that_cannot_label_speakers_alone_gets_the_full_recording(make):
    recording, path, service, request = make(sound((18, True)), [[0, 18000]], ROWS, diarize=True)
    assert run(recording, path, service, request)[0] is None
    service.turns = turns()
    assert run(recording, path, service, request)[0] is None


def test_attach_takes_only_an_own_live_text_and_only_once(make, world):
    recording, *_ = make(sound((1, True)), [])
    live_transcript.forget(recording.id)
    own, other = LiveText(user_id=world['owner']), LiveText(user_id=world['admin'])
    db.session.add_all([own, other])
    db.session.commit()
    try:
        for live_id, length in ((other.id, 1000), ('nothing', 1000), (None, 1000), (5, 1000), (own.id, None),
                                (own.id, 'x'), (own.id, -1), (own.id, float('inf'))):
            assert live_transcript.attach(recording, live_id, length) is False
        assert live_transcript.attach(recording, own.id, '1000') is True
        assert live_transcript.attach(recording, own.id, 1000) is False
        db.session.commit()
        assert LiveText.query.filter_by(id=own.id).populate_existing().one().ended_at <= datetime.utcnow()
    finally:
        LiveText.query.filter(LiveText.id.in_([own.id, other.id])).delete()
        db.session.commit()


def test_the_job_stores_the_live_text_and_counts_only_the_missing_part(make, world):
    from src.tasks import processing
    recording, path, service, _ = make(
        sound((18, True), (1, False), (3, True)), [[0, 18000]], ROWS)
    rid = recording.id
    before = sum(u.audio_duration_seconds for u in TranscriptionUsage.query.filter_by(user_id=world['owner']))
    with patch.object(processing, '_resolve_transcription_connector', return_value=(service, None)), \
            patch.object(processing, 'generate_title_task'), \
            patch.object(processing, '_auto_summary_decision', return_value=(False, 'test')):
        processing.transcribe_with_connector(app.app_context(), rid, path, 'a.wav', datetime.utcnow(),
                                             mime_type='audio/wav', language='en', diarize=False)
    db.session.expire_all()
    stored = db.session.get(Recording, rid)
    assert stored.transcription == 'one two three late words'
    assert LiveText.query.filter_by(recording_id=rid).count() == 0
    after = sum(u.audio_duration_seconds for u in TranscriptionUsage.query.filter_by(user_id=world['owner']))
    assert after - before == 4 and len(service.requests) == 1
    TranscriptionUsage.query.filter_by(user_id=world['owner']).delete()
    db.session.commit()


@pytest.mark.parametrize('text, words, expected', [
    ('今天开会。好的。', '今 天 开 会 。 好 的 。'.split(), ['今天开会。', '好的。']),
    ('Hello  there. Yes, "ok".', ['Hello', 'there.', 'Yes,', '"ok".'], ['Hello  there.', 'Yes, "ok".']),
    ('other text', ['今', '天', '好', '的'], ['今天', '好的'])], ids=['chinese', 'spaces', 'words not in the text'])
def test_the_text_keeps_its_own_spaces(text, words, expected):
    """WhisperX returns every Chinese and Japanese character as a word."""
    half = len(words) // 2 if len(words) < 8 else 5
    times = [[i * 100 + (1000 if i >= half else 0), i * 100 + 90 + (1000 if i >= half else 0), w] for i, w in enumerate(words)]
    found = live_transcript.with_speakers([(0, 3000, text, times)], turns(
        (0, half / 10, 'A'), (half / 10 + 1, 3, 'B')).segments)
    assert [(s.speaker, s.text) for s in found] == list(zip('AB', expected))


def test_texts_are_joined_without_a_space_in_chinese():
    assert live_transcript.joined_text(['今天。', ' 好的', 'OK', '', 'yes']) == '今天。好的 OK yes'


def test_a_piece_stored_while_the_worker_reads_is_not_in_the_transcript_twice(make):
    """Its text was seen, but not yet its place: the place is transcribed again and the text is left out."""
    recording, path, service, request = make(sound((18, True)), [[0, 10000]],
                                             [(0, 9000, 'first'), (10500, 17000, 'second')])
    assert run(recording, path, service, request)[0].text == 'first late words'


def test_a_quiet_speaker_who_was_left_out_by_the_browser_is_transcribed(make):
    samples = sound((10, True), (12, False), (10, True))
    rng = np.random.default_rng(2)
    samples[13 * RATE:18 * RATE] = rng.normal(0, 0.0018, 5 * RATE)
    recording, path, service, request = make(samples, [[0, 10000], [22000, 32000]], ROWS)
    response, _ = run(recording, path, service, request)
    ((_, seconds),) = service.requests
    assert seconds == pytest.approx(5.6, abs=0.2) and 'late words' in response.text


def test_a_piece_in_another_language_is_transcribed_again(make):
    recording, path, service, request = make(
        sound((60, True)), {'en': [[0, 30000], [36000, 60000]], 'cy': [[30000, 36000]]},
        [(0, 29000, 'one'), (30000, 36000, 'wrong'), (36000, 59000, 'two')])
    request.language = None
    with patch.object(live_transcript, 'settings_key', side_effect=lambda *a: LiveText.query.one().settings_key):
        response, _ = run(recording, path, service, request)
    assert response.text == 'one late words two' and response.language == 'en'
    assert service.requests[0][0].language == 'en'


def test_two_languages_are_transcribed_in_full(make):
    recording, path, service, request = make(
        sound((60, True)), {'en': [[0, 30000]], 'de': [[30000, 60000]]}, [(0, 29000, 'one'), (30000, 59000, 'zwei')])
    request.language = None
    with patch.object(live_transcript, 'settings_key', side_effect=lambda *a: LiveText.query.one().settings_key):
        assert run(recording, path, service, request)[0] is None


def test_a_recording_longer_than_the_service_takes_is_not_sent_for_speakers(make):
    from src.services.transcription.base import ConnectorSpecifications
    recording, path, service, request = make(sound((18, True)), [[0, 18000]], ROWS, diarize=True)
    service.turns = turns((0, 18, 'SPEAKER_00'))
    assert run(recording, path, service, request)[0] is not None
    service.SPECIFICATIONS = ConnectorSpecifications(max_duration_seconds=10)
    assert run(recording, path, service, request)[0] is None


def job(recording, path, service):
    from src.tasks import processing
    with patch.object(processing, '_resolve_transcription_connector', return_value=(service, None)), \
            patch.object(processing, 'generate_title_task'), \
            patch.object(processing, '_auto_summary_decision', return_value=(False, 'test')):
        processing.transcribe_with_connector(app.app_context(), recording.id, path, 'a.wav', datetime.utcnow(),
                                             mime_type='audio/wav', language='en', diarize=False)
    db.session.expire_all()
    return recording


@pytest.mark.parametrize('covered, status, text', [([[0, 18000]], None, 'one two three'), ([[0, 9000]], 'FAILED', None)],
                         ids=['complete', 'incomplete'])
def test_a_complete_live_text_is_used_when_the_pieces_used_up_the_budget(make, covered, status, text):
    from src.services import budget
    recording, path, service, _ = make(sound((18, True)), covered, ROWS)
    with patch.object(budget, 'check_budget', return_value=(False, 100, 'used up')):
        recording = job(recording, path, service)
    assert recording.transcription == text and service.requests == []
    assert status is None or recording.status == status
