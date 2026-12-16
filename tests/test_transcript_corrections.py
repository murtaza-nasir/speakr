"""Account corrections run once on the owner's final ASR result.

SHARED-DB: use the recording fixture's own user. Do not change global defaults.
"""

import json
import time
from unittest.mock import patch

import pytest
from sqlalchemy import select

import src.tasks.processing as proc
from src.app import app, db
from src.models import Recording, User
from src.services import transcript_corrections as rules
from src.services.transcription import TranscriptionResponse, TranscriptionSegment
from src.utils import system_settings
from tests.test_chunk_voice_matching import _run_chunked
from tests.test_diarization_label_normalization import (  # noqa: F401
    _FakeConnector, _chunks, _incognito, _ingest, recording,
)


def plain(text, value):
    return rules.correct_transcript(text, value, segmented=False)[0]


def test_rules_accept_windows_line_endings_and_ignore_blank_lines_and_outer_whitespace():
    assert rules.parse_rules('  A  =>  Alpha \r\n\r\n A B => AB \r\n') == {'A': 'Alpha', 'A B': 'AB'}
    assert rules.parse_rules(None) == {}
    assert rules.parse_rules(' \n\t') == {}


@pytest.mark.parametrize('line', [
    'missing delimiter', 'x =>', ' => y', 'x => y => z', 'a\x00b => c', 'a => b\u2028c',
    'A => duplicate', 'a' * 121 + ' => b', 'a => ' + 'b' * 121,
])
def test_validation_reports_the_physical_line_without_echoing_personal_terms(line):
    with pytest.raises(rules.InvalidCorrection) as caught:
        rules.parse_rules('A => first\n\n' + line)
    assert caught.value.line == 3
    assert line not in str(caught.value)


def test_limits_are_inclusive_and_checked_on_the_server():
    hundred = '\n'.join(f'key{i} => value' for i in range(100))
    assert len(rules.parse_rules(hundred)) == 100
    assert rules.parse_rules('a=>b' + ' ' * 7996) == {'a': 'b'}
    with pytest.raises(rules.InvalidCorrection):
        rules.parse_rules(hundred + '\nextra => value')
    with pytest.raises(rules.InvalidCorrection):
        rules.parse_rules('a=>b' + ' ' * 7997)


def test_literal_longest_match_is_used_once_regardless_of_rule_order():
    lines = ['Acme => Acme Labs', 'Acme Labs => Northwind', r'C++ => C\1$', '.* => literal']
    for order in (lines, reversed(lines)):
        assert plain('Acme Labs, Acme. C++ .*', '\n'.join(order)) == r'Northwind, Acme Labs. C\1$ literal'
    assert plain('Ann Bob ANN', 'Ann => Bob\nBob => Ann') == 'Bob Ann ANN'


def test_word_edges_protect_names_accents_and_identifiers_but_allow_continuous_text():
    assert plain('Ann, Anna, JoAnn, ann, Ann2, Ann_dev.', 'Ann => Anne') == 'Anne, Anna, JoAnn, ann, Ann2, Ann_dev.'
    assert plain('e e\u0301 élève', 'e => E') == 'E e\u0301 élève'
    assert plain('请李名用AI开会。', '李名 => 李明\nAI => 人工智能') == '请李明用人工智能开会。'
    assert plain('スピカで会議', 'スピカ => Speakr') == 'Speakrで会議'
    assert plain('Мария, Марияна', 'Мария => Маша') == 'Маша, Марияна'


def test_korean_particles_and_scripts_without_spaces_need_no_boundary():
    assert plain('김철수는 김철수가 김철수', '김철수 => 김철호') == '김철호는 김철호가 김철호'
    assert plain('สวัสดีครับคุณสมชายมาแล้ว', 'สมชาย => สมศักดิ์') == 'สวัสดีครับคุณสมศักดิ์มาแล้ว'
    # A vowel written above or below still belongs to the consonant before it.
    assert plain('สมิ สม', 'สม => X') == 'สมิ X'
    assert plain('ສະບາຍດີ', 'ບາຍ => X') == 'ສະXດີ'
    assert plain('សួស្តីបងសុខា', 'សុខា => សុភា') == 'សួស្តីបងសុភា'


def test_a_combining_mark_continues_a_word_in_every_script():
    """A vowel sign or a point is no letter for \\w, yet the word goes on."""
    assert plain('राम रामायण', 'राम => श्याम') == 'श्याम रामायण'
    assert plain('שלום שָׁלוֹם', 'ש => X') == 'שלום שָׁלוֹם'
    assert plain('كتب كَتَبَ', 'ك => X') == 'كتب كَتَبَ'
    # Also after a term of a script without spaces: the mark belongs to its last letter.
    assert plain('か\u3099 か', 'か => カ') == 'か\u3099 カ'


def test_terms_that_start_inside_and_outside_a_word_keep_the_longest_match():
    """The terms are matched in two groups: those that start with a word
    character and the others. The order of the lines changes nothing."""
    lines = ['1 => one', '+1 => plus one', '+ => plus', 'C+ => C plus', 'C => see']
    for order in (lines, reversed(lines)):
        value = '\n'.join(order)
        assert plain('C+1 1 C C+ +', value) == 'C plusone one see C plus plus'
        assert plain('x+1', value) == 'xplus one'


def test_the_number_of_replacements_is_returned_with_the_text():
    value = 'Kora => Cora\nAnn => Anne'
    assert rules.correct_transcript('Kora, Kora and Ann.', value, segmented=False) == ('Cora, Cora and Anne.', 3)
    assert rules.correct_transcript('Nothing to do.', value, segmented=False) == ('Nothing to do.', 0)
    assert rules.correct_transcript('Kora', None, segmented=False) == ('Kora', 0)
    text = json.dumps([{'speaker': 'Kora', 'sentence': 'Kora Kora'}, {'speaker': 'B', 'sentence': 'Ann'},
                       {'speaker': 'B', 'sentence': 'none'}])
    corrected, count = rules.correct_transcript(text, value, segmented=True)
    assert count == 3
    assert [(s['speaker'], s['sentence']) for s in json.loads(corrected)] == [
        ('Kora', 'Cora Cora'), ('B', 'Anne'), ('B', 'none')]
    # A rule with the same text on both sides changes nothing and counts nothing.
    assert rules.correct_transcript('Kora Ann', 'Kora => Kora\nAnn => Anne', segmented=False) == ('Kora Anne', 1)
    assert rules.correct_transcript(text, 'Kora => Kora', segmented=True) == (text, 0)


def test_no_matching_rule_preserves_the_exact_serialization():
    original = '[ { "speaker":"Ann", "sentence":"other", "start_time":1.0 } ]'
    for value in (None, '', 'Ann => Anne'):
        assert rules.correct_transcript(original, value, segmented=True) == (original, 0)
    assert plain(original, 'Ann => Anne') == original.replace('Ann', 'Anne')


def test_bound_expansion_across_segments_and_keep_all_or_none(monkeypatch):
    monkeypatch.setattr(rules, 'MAX_ADDED_CHARACTERS', 3)
    text = json.dumps([{'sentence': 'a'}, {'sentence': 'a'}])
    assert rules.correct_transcript(text, 'a => abc', segmented=True) == (text, 0)
    assert plain('a a', 'a => abc') == 'a a'
    assert plain('a', 'a => abcd') == 'abcd'


def test_an_invalid_stored_value_fails_open_without_logging_the_text(caplog):
    assert plain('private speech', 'private rule') == 'private speech'
    assert 'private' not in caplog.text


@pytest.mark.parametrize('error', [RuntimeError('private rule'), RecursionError(), MemoryError(), KeyError('Kora')])
def test_any_failure_keeps_the_transcript_without_logging_the_text(monkeypatch, caplog, error):
    """The call sits after a paid transcription: no error of the rules may fail it."""
    def fail(terms):
        raise error

    monkeypatch.setattr(rules, '_pattern', fail)
    text = json.dumps([{'sentence': 'Kora speaks'}])
    assert plain('Kora speaks', 'Kora => Cora') == 'Kora speaks'
    assert rules.correct_transcript(text, 'Kora => Cora', segmented=True) == (text, 0)
    assert 'Kora' not in caplog.text and 'private' not in caplog.text


def _set_rules(recording, value):
    row = db.session.get(Recording, recording.id)
    db.session.get(User, row.user_id).transcription_corrections = value
    db.session.commit()


def _stored_text(recording):
    db.session.expire_all()
    return db.session.get(Recording, recording.id).transcription


def _reply(label, sentence):
    return TranscriptionResponse(text=sentence, speakers=[label], segments=[
        TranscriptionSegment(sentence, label, start_time=1.5, end_time=4.25)])


def test_stored_plain_text_is_corrected_before_the_summary_and_never_sent_back_to_asr(recording):
    class Capture(_FakeConnector):
        def transcribe(self, request):
            self.sent = request.hotwords, request.prompt
            return super().transcribe(request)

    _set_rules(recording, 'Kora => Cora\nCora => Cassandra')
    response = TranscriptionResponse(text='Kora will speak.')
    connector = Capture(response)
    seen = []

    def queue(recording_id):
        # A different connection sees the committed transcript.
        with db.engine.connect() as conn:
            seen.append(conn.scalar(select(Recording.transcription).where(Recording.id == recording_id)))

    with patch.object(proc, '_auto_summary_decision', return_value=(True, 'test')), \
            patch.object(proc, 'queue_auto_summary', side_effect=queue):
        _ingest(recording, connector)
    assert seen == ['Cora will speak.']
    assert _stored_text(recording) == 'Cora will speak.'
    assert len(connector.requests) == 1 and connector.sent == (None, None)
    assert response.text == 'Kora will speak.'


def test_segmented_text_keeps_speaker_keys_embeddings_and_times(recording):
    _set_rules(recording, 'Kora => Cora\nSPEAKER_00 => other\n1 => one')
    response = _reply('A', 'Kora, 1 minute.')
    response.speaker_embeddings = {'A': [.4, .8]}
    _ingest(recording, _FakeConnector(response))
    assert json.loads(_stored_text(recording)) == [{
        'speaker': 'SPEAKER_00', 'sentence': 'Cora, one minute.', 'start_time': 1.5, 'end_time': 4.25}]
    assert db.session.get(Recording, recording.id).speaker_embeddings == {'SPEAKER_00': [.4, .8]}


def test_merged_segments_apply_once_with_no_match_across_speakers(recording, tmp_path, monkeypatch):
    monkeypatch.setattr(proc.time, 'sleep', lambda duration: None)
    _set_rules(recording, 'Kora => Cora\nCora => Cassandra\nAcme Labs => Northwind')
    _run_chunked(recording, tmp_path, _reply('A', 'Kora Acme'), _reply('A', 'Labs Kora'))
    assert json.loads(_stored_text(recording)) == [
        {'speaker': 'SPEAKER_00', 'sentence': 'Cora Acme', 'start_time': 1.5, 'end_time': 4.25},
        {'speaker': 'SPEAKER_01', 'sentence': 'Labs Cora', 'start_time': 11.5, 'end_time': 14.25}]


def test_plain_chunks_use_the_final_merged_text_once(recording, tmp_path, monkeypatch):
    monkeypatch.setattr(proc.time, 'sleep', lambda duration: None)
    _set_rules(recording, 'Acme Labz => Acme Labs\nAcme Labs => wrong')
    connector = _FakeConnector(TranscriptionResponse(text='Acme'), TranscriptionResponse(text='Labz'))
    connector.default_diarize = False

    def run(chunker):
        chunker.create_chunks.return_value = _chunks(tmp_path, 2)
        chunker.merge_transcriptions.side_effect = lambda parts: ' '.join(p['transcription'] for p in parts)
        return proc.transcribe_with_connector(
            app.app_context(), recording.id, recording.path, 'labels.mp3', time.time(), mime_type='audio/mpeg')

    _ingest(recording, connector, needs_chunking=True, task=run)
    assert len(connector.requests) == 2
    assert _stored_text(recording) == 'Acme Labs'


def _applied(recording):
    db.session.expire_all()
    row = db.session.get(Recording, recording.id)
    return row.transcript_corrections_applied, row.to_dict(include_html=False)['transcript_corrections_applied']


def test_the_number_of_replacements_is_kept_with_the_recording(recording):
    _set_rules(recording, 'Kora => Cora\nAnn => Anne')
    _ingest(recording, _FakeConnector(_reply('A', 'Kora, Ann and Kora.')))
    assert _applied(recording) == (3, 3)
    # A transcription in which no rule matches has no count, and neither has
    # the next one after the rules are removed.
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Nobody of that name.')))
    assert _applied(recording) == (None, None)
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
    assert _applied(recording) == (1, 1)
    _set_rules(recording, None)
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
    assert _applied(recording) == (None, None)


def test_a_failed_transcription_has_no_count_of_the_transcript_it_replaced(recording):
    _set_rules(recording, 'Kora => Cora')
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
    assert _applied(recording) == (1, 1)
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='')))
    assert _stored_text(recording) is None
    assert _applied(recording) == (None, None)


def test_changing_rules_only_affects_the_next_asr_run(recording):
    _set_rules(recording, 'Kora => Cora')
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
    _set_rules(recording, None)
    assert _stored_text(recording) == 'Cora'
    _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
    assert _stored_text(recording) == 'Kora'


def _off_in_env(monkeypatch):
    monkeypatch.setenv('TRANSCRIPT_CORRECTIONS', 'false')


def _off_saved(monkeypatch):
    system_settings.save('transcript_corrections', 'false')
    db.session.commit()


@pytest.mark.parametrize('turn_off', [_off_in_env, _off_saved])
def test_with_the_admin_switch_off_the_rules_are_kept_and_not_applied(recording, monkeypatch, turn_off):
    _set_rules(recording, 'Kora => Cora')
    try:
        turn_off(monkeypatch)
        assert system_settings.get('transcript_corrections') is False
        with patch.object(rules, 'correct_transcript') as correct:
            _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
        correct.assert_not_called()
        assert _stored_text(recording) == 'Kora'
        row = db.session.get(Recording, recording.id)
        assert db.session.get(User, row.user_id).transcription_corrections == 'Kora => Cora'
        # A saved value is read by the next transcription: no restart.
        system_settings.save('transcript_corrections', 'true')
        db.session.commit()
        _ingest(recording, _FakeConnector(TranscriptionResponse(text='Kora')))
        assert _stored_text(recording) == 'Cora'
    finally:
        system_settings.save('transcript_corrections', None)
        db.session.commit()


def test_incognito_does_not_apply_rules(tmp_path):
    with patch.object(rules, 'correct_transcript') as correct:
        result = _incognito(tmp_path, _FakeConnector(TranscriptionResponse(text='Kora')))
    assert result['error'] is None and result['transcription'] == 'Kora'
    correct.assert_not_called()
