"""Version history (src/services/version_history.py, src/api/version_history.py)."""

import json
import random
import secrets
import threading
import time
from datetime import datetime, timedelta

import pytest

from src.app import app
from src.database import db
from src.models import APIToken, InternalShare, Recording, SystemSetting, TextVersion, User
from src.services import version_history as vh
from src.services.text_align import aligned
from src.services.text_compare import compare
from src.utils import system_settings
from src.utils.token_auth import hash_token

SETTINGS = ('enable_version_history', 'version_history_days', 'version_history_max_versions', 'version_history_max_kb')


def _segments(*lines):
    return json.dumps([{'speaker': speaker, 'sentence': text, 'start_time': i * 10.0, 'end_time': i * 10.0 + 8}
                       for i, (speaker, text) in enumerate(lines)])


FIRST = _segments(('Dana', 'The budget goes up by fifty percent.'), ('Lee', 'That is a lot.'), ('Dana', 'Yes.'),
                  ('Lee', 'I will send the numbers.'), ('Dana', 'Thank you.'), ('Lee', 'Goodbye everyone.'))


@pytest.fixture
def case(monkeypatch):
    app.config['WTF_CSRF_ENABLED'] = False
    monkeypatch.setattr('src.app.ENABLE_INTERNAL_SHARING', True, raising=False)
    with app.app_context():
        before = {key: getattr(SystemSetting.query.filter_by(key=key).first(), 'value', None) for key in SETTINGS}
        system_settings.save('enable_version_history', 'true')
        s = secrets.token_hex(4)
        users = [User(username=f'vh_{n}_{s}', email=f'vh_{n}_{s}@local.test', password='x', name=name)
                 for n, name in (('o', 'Olive Owner'), ('e', 'Eddie Editor'), ('x', 'Xena'))]
        db.session.add_all(users)
        db.session.flush()
        rec = Recording(user_id=users[0].id, title='Meeting', status='COMPLETED', participants='Dana, Lee',
                        transcription=FIRST, summary='First summary', notes='First notes',
                        meeting_date=datetime(2026, 9, 1))
        db.session.add(rec)
        db.session.flush()
        db.session.add(InternalShare(recording_id=rec.id, owner_id=users[0].id, shared_with_user_id=users[1].id,
                                     can_edit=True))
        db.session.commit()
        rid, uids = rec.id, [u.id for u in users]
    clients = []
    for uid in uids:
        client = app.test_client()
        with client.session_transaction() as session:
            session['_user_id'], session['_fresh'] = str(uid), True
        clients.append(client)
    yield rid, *clients, uids
    with app.app_context():
        for key, value in before.items():
            system_settings.save(key, value)
        rec = db.session.get(Recording, rid)
        InternalShare.query.filter_by(recording_id=rid).delete()
        APIToken.query.filter(APIToken.user_id.in_(uids)).delete()
        db.session.commit()
        if rec is not None:
            db.session.delete(rec)
            db.session.commit()
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
        for uid in uids:
            db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _save(client, rid, **fields):
    reply = client.post('/save', json={'id': rid, **fields})
    assert reply.status_code == 200, reply.get_json()


def _transcript(client, rid, text):
    reply = client.post(f'/recording/{rid}/update_transcription', json={'transcription': text})
    assert reply.status_code == 200, reply.get_json()


def _versions(client, rid, field='transcript'):
    reply = client.get(f'/api/recordings/{rid}/versions?field={field}')
    assert reply.status_code == 200, reply.get_json()
    return reply.get_json()['versions']


def _texts(rid, field):
    """All stored versions, newest first, as text."""
    with app.app_context():
        rec = db.session.get(Recording, rid)
        return [vh.texts_from(rec, field, v.id)[0] for v in vh.versions_of(rec, field)]


def _pause(rid, minutes=11):
    """The editing session is over."""
    with app.app_context():
        for row in TextVersion.query.filter_by(recording_id=rid):
            row.replaced_at -= timedelta(minutes=minutes)
            row.last_at -= timedelta(minutes=minutes)
        db.session.commit()


def _edited(index, text, source=FIRST):
    data = json.loads(source)
    data[index]['sentence'] = text
    return json.dumps(data, separators=(',', ':'))   # as the browser sends it


# ---- what is kept --------------------------------------------------------------

def test_the_autosaves_of_one_session_make_one_version(case):
    rid, owner, editor, _x, uids = case
    for text in ('One', 'One two', 'One two three'):
        _save(owner, rid, summary=text)
    assert _texts(rid, 'summary') == ['First summary']
    _pause(rid)
    _save(owner, rid, summary='Later')
    assert _texts(rid, 'summary') == ['One two three', 'First summary']
    # Another person makes a version of their own at once
    _save(editor, rid, summary='By the editor')
    rows = _versions(owner, rid, 'summary')
    assert [(r['by'], r['by_me'], r['kinds']) for r in rows] == [
        ('Eddie Editor', False, ['edit']), ('Olive Owner', True, ['edit']), ('Olive Owner', True, ['edit'])]
    # Notes and the title are not the summary
    assert _versions(owner, rid, 'notes') == [] and _versions(owner, rid) == []


def test_corrections_and_renamed_speakers_of_one_session_are_one_version(case):
    rid, owner, *_ = case
    text = FIRST
    for step in range(100):
        data = json.loads(text)
        if step % 2:
            data[0]['speaker'] = f'Person {step}'
        else:
            data[step % len(data)]['sentence'] = f'Word {step}'
        text = json.dumps(data)
        _transcript(owner, rid, text)
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)]
    assert [r['kinds'] for r in _versions(owner, rid)] == [['edit', 'speakers']]
    # A restore is an entry of its own, and so is the edit after it
    version = _versions(owner, rid)[0]['id']
    assert owner.post(f'/api/recordings/{rid}/versions/{version}/restore').status_code == 200
    _transcript(owner, rid, _edited(0, 'After the restore'))
    assert [r['kinds'] for r in _versions(owner, rid)] == [['edit'], ['restore'], ['edit', 'speakers']]


def test_the_kinds_of_one_save(case):
    rid, owner, *_ = case
    first = json.loads(FIRST)
    both = [dict(s) for s in first]
    both[0]['sentence'], both[-1]['speaker'] = 'Other words', 'Somebody else'
    renamed = [dict(s, speaker='Somebody else') for s in first]
    moved = [dict(s, end_time=s['end_time'] + .5) for s in first]
    for new, kinds in ((both, ['edit', 'speakers']), (first[1:], ['edit']), (renamed, ['speakers']), (moved, ['times']),
                       ([dict(s, speaker='Somebody else') for s in first[1:]], ['edit', 'speakers'])):
        assert sorted(vh._edits(vh.canonical(FIRST), vh.canonical(json.dumps(new)))) == kinds
    assert vh._edits('plain text', 'other text') == {'edit'}
    _transcript(owner, rid, json.dumps(both))
    assert [r['kinds'] for r in _versions(owner, rid)] == [['edit', 'speakers']]


def test_every_version_is_read_back_exactly(case):
    rid, owner, *_ = case
    rng = random.Random(7)
    expected, text = [], FIRST
    for step in range(12):
        expected.insert(0, vh.canonical(text))
        data = json.loads(text)
        for _ in range(rng.randint(1, 3)):
            index = rng.randrange(len(data))
            kind = rng.choice(('text', 'speaker', 'drop', 'add'))
            if kind == 'text':
                data[index]['sentence'] += f' word{step} "quoted", {{braces}} é预算\\'
            elif kind == 'speaker':
                data[index]['speaker'] = f'Person {step}'
            elif kind == 'drop' and len(data) > 3:
                del data[index]
            else:
                data.insert(index, {'speaker': 'New', 'sentence': f'Line {step}\nwith a break', 'start_time': step + .5,
                                    'end_time': step + 1.0})
        text = json.dumps(data, ensure_ascii=bool(step % 2))
        _transcript(owner, rid, text)
        _pause(rid)
    assert _texts(rid, 'transcript') == expected
    with app.app_context():
        whole = [v.is_whole for v in TextVersion.query.filter_by(recording_id=rid).order_by(TextVersion.id.desc())]
    assert whole[0] is True and not all(whole)


def test_a_correction_in_a_long_transcript_takes_little_space(case):
    rid, owner, *_ = case
    rng = random.Random(1)
    words = 'budget review plan team number travel meeting before after nothing every person'.split()
    long = _segments(*[(f'Speaker {i % 4}', ' '.join(rng.choices(words, k=14))) for i in range(4000)])
    with app.app_context():
        db.session.get(Recording, rid).transcription = long
        db.session.commit()
    _transcript(owner, rid, _edited(2000, 'Corrected.', long))
    _pause(rid)
    renamed = json.dumps([{**s, 'speaker': 'Dana' if s['speaker'] == 'Speaker 1' else s['speaker']}
                          for s in json.loads(_edited(2000, 'Corrected.', long))])
    _transcript(owner, rid, renamed)
    _pause(rid)
    _transcript(owner, rid, _edited(10, 'Again.', renamed))
    with app.app_context():
        rows = TextVersion.query.filter_by(recording_id=rid).order_by(TextVersion.id).all()
        assert [r.reason for r in rows] == ['edit', 'speakers', 'edit']
        assert rows[0].size < 600 and rows[1].size < 12000 and rows[2].is_whole
        # The rows never hold a copy more than once
        assert sum(r.size for r in rows) < len(long) / 4


def test_the_same_transcript_in_other_json_is_no_version(case):
    rid, owner, *_ = case
    _transcript(owner, rid, json.dumps(json.loads(FIRST), separators=(',', ':')).replace('10.0', '10'))
    linked = [{**seg, 'speaker_id': 5} for seg in json.loads(FIRST)]
    _transcript(owner, rid, json.dumps(linked))
    assert _versions(owner, rid) == []


def test_errors_and_the_work_of_the_server_are_not_kept(case):
    rid, owner, *_ = case
    with app.app_context():
        rec = db.session.get(Recording, rid)
        rec.transcription = _edited(0, 'The worker labels speakers')   # no request: processing
        db.session.commit()
        rec.summary = 'A new summary of the worker'
        db.session.commit()
        rec.summary = '[Summary skipped: OpenRouter client not configured]'
        db.session.commit()
        rec.summary = 'And one after the note'
        db.session.commit()
    assert _versions(owner, rid) == []
    assert _texts(rid, 'summary') == ['A new summary of the worker', 'First summary']
    assert [r['kinds'] for r in _versions(owner, rid, 'summary')] == [['summarize']] * 2


def test_a_canceled_run_leaves_no_version(case):
    rid, owner, *_ = case
    _transcript(owner, rid, _edited(0, 'An edit'))
    before = _texts(rid, 'transcript')
    with app.app_context():
        rec = db.session.get(Recording, rid)
        text = rec.transcription
        vh.because(rec, 'transcribe')
        rec.transcription = None
        db.session.commit()
        assert TextVersion.query.filter_by(recording_id=rid).count() == 2
        rec.transcription = text
        db.session.commit()
    assert _texts(rid, 'transcript') == before


def test_a_token_is_named_to_its_own_user_only(case):
    rid, owner, _editor, _x, uids = case
    with app.app_context():
        for uid, name in ((uids[0], 'Archive'), (uids[1], 'Secret name')):
            db.session.add(APIToken(user_id=uid, name=name, token_hash=hash_token(f'vh-{rid}-{uid}'), scopes=json.dumps(['read', 'write'])))
        db.session.commit()
    for uid, text in ((uids[0], 'By my token'), (uids[1], 'By their token')):
        reply = app.test_client().patch(f'/api/v1/recordings/{rid}', json={'summary': text},
                                        headers={'Authorization': f'Bearer vh-{rid}-{uid}'})
        assert reply.status_code == 200, reply.get_json()
    rows = _versions(owner, rid, 'summary')
    assert [(r['by'], r['token']) for r in rows] == [('Eddie Editor', None), ('Olive Owner', 'Archive')]


# ---- on and off ----------------------------------------------------------------

def test_off_by_default_and_for_a_user(case):
    rid, owner, editor, _x, uids = case
    assert system_settings.setting('enable_version_history').default is False
    _save(owner, rid, summary='Kept')
    with app.app_context():
        system_settings.save('enable_version_history', 'false')
    _save(owner, rid, notes='Not kept')
    assert owner.get(f'/api/recordings/{rid}/versions').status_code == 404
    with app.app_context():
        system_settings.save('enable_version_history', 'true')
    assert _versions(owner, rid, 'notes') == [] and len(_versions(owner, rid, 'summary')) == 1
    # The form without the checkbox leaves the choice alone
    owner.post('/account', data={'preferences_form': '1', 'ui_language': 'en'})
    assert len(_versions(owner, rid, 'summary')) == 1
    # Turning it off deletes what is stored; an editor's changes are not kept either
    owner.post('/account', data={'preferences_form': '1', 'ui_language': 'en', 'keep_version_history_shown': '1'})
    with app.app_context():
        assert db.session.get(User, uids[0]).keep_version_history is False
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
    _save(editor, rid, summary='By the editor')
    assert owner.get(f'/api/recordings/{rid}/versions').status_code == 404
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0


def test_the_limits_remove_the_oldest(case):
    rid, owner, *_ = case
    with app.app_context():
        system_settings.save('version_history_max_versions', '3')
    for i in range(6):
        _save(owner, rid, summary=f'Summary {i}')
        _pause(rid)
    assert _texts(rid, 'summary') == ['Summary 4', 'Summary 3', 'Summary 2']
    with app.app_context():
        system_settings.save('version_history_max_kb', '4')
    noise = [''.join(random.Random(i).choices('abcdefghijklmnopqrstuvwxyz0123456789', k=2500)) for i in range(4)]
    for text in noise:
        _save(owner, rid, notes=text)
        _pause(rid)
    with app.app_context():
        assert sum(r.size for r in TextVersion.query.filter_by(recording_id=rid)) <= 4 * 1024
    # The notes take the space, so the notes give it up
    assert _texts(rid, 'notes') == noise[2:0:-1] and len(_versions(owner, rid, 'summary')) == 3


def test_old_versions_are_hidden_and_removed(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    _pause(rid, 60 * 24 * 60)
    _save(owner, rid, summary='Third')
    _pause(rid, 60 * 24 * 40)
    assert _texts(rid, 'summary') == ['Second']
    with app.app_context():
        assert vh.prune() >= 1
        assert TextVersion.query.filter_by(recording_id=rid).count() == 1
    assert _texts(rid, 'summary') == ['Second']


# ---- reading and restoring -------------------------------------------------------

def test_only_the_owner_sees_the_history(case):
    rid, owner, editor, stranger, _uids = case
    _save(owner, rid, summary='Second')
    vid = _versions(owner, rid, 'summary')[0]['id']
    base = f'/api/recordings/{rid}/versions'
    for client in (editor, stranger, app.test_client()):
        for call in (client.get(base), client.get(f'{base}/{vid}'), client.post(f'{base}/{vid}/restore'),
                     client.delete(base)):
            assert call.status_code in (302, 401, 404), call.status_code
            assert b'First summary' not in call.data
    assert len(_versions(owner, rid, 'summary')) == 1
    # A version is found only under its own recording
    with app.app_context():
        other = Recording(user_id=_uids[0], title='Other', status='COMPLETED', summary='x')
        db.session.add(other)
        db.session.commit()
        oid = other.id
    assert owner.get(f'/api/recordings/{oid}/versions/{vid}').status_code == 404
    assert owner.post(f'/api/recordings/{oid}/versions/{vid}/restore').status_code == 404
    assert owner.get(f'{base}?field=title').status_code == 404
    with app.app_context():
        db.session.delete(db.session.get(Recording, oid))
        db.session.commit()


def test_a_version_compared_with_the_current_text_and_with_its_edit(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='The first line\nis better')
    _pause(rid)
    _save(owner, rid, summary='The first line\nis best')
    newest, oldest = _versions(owner, rid, 'summary')
    url = f'/api/recordings/{rid}/versions/'
    restore = owner.get(f"{url}{oldest['id']}").get_json()
    assert ''.join(t for r in restore['rows'] for k, t in r['text'] if k != '-') == 'First summary'
    edit = owner.get(f"{url}{newest['id']}?compare=edit").get_json()
    assert edit['rows'][1]['text'] == [['=', 'is '], ['-', 'better'], ['+', 'best']] and edit['changes'] == 1


def test_restore_and_undo(case):
    rid, owner, *_ = case
    changed = _edited(0, 'The budget goes up by fifteen percent.')
    changed = json.dumps([{**s, 'speaker': 'Leigh' if s['speaker'] == 'Lee' else s['speaker']} for s in json.loads(changed)])
    _transcript(owner, rid, changed)
    _pause(rid)
    vid = _versions(owner, rid)[0]['id']
    reply = owner.post(f'/api/recordings/{rid}/versions/{vid}/restore').get_json()
    assert vh.canonical(reply['recording']['transcription']) == vh.canonical(FIRST)
    assert reply['recording']['participants'] == 'Dana, Lee'
    rows = _versions(owner, rid)
    assert [r['kinds'] for r in rows] == [['restore'], ['edit', 'speakers']] and reply['undo'] == rows[0]['id']
    undone = owner.post(f"/api/recordings/{rid}/versions/{reply['undo']}/restore", json={'undo': True}).get_json()
    assert vh.canonical(undone['recording']['transcription']) == vh.canonical(changed) and undone['undo'] is None
    assert [r['id'] for r in _versions(owner, rid)] == [vid]
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)]


def test_a_restore_does_not_replace_a_newer_text_unnoticed(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    vid = _versions(owner, rid, 'summary')[0]['id']
    base = owner.get(f'/api/recordings/{rid}').get_json()['text_versions']
    _save(owner, rid, summary='Third')
    url = f'/api/recordings/{rid}/versions/{vid}/restore'
    refused = owner.post(url, json={'base_versions': base})
    assert refused.status_code == 409 and refused.get_json()['code'] == 'text_changed'
    assert owner.post(url, json={'base_versions': refused.get_json()['versions']}).status_code == 200


def test_no_restore_of_a_transcript_while_it_is_made(case):
    rid, owner, *_ = case
    _transcript(owner, rid, _edited(0, 'Changed'))
    vid = _versions(owner, rid)[0]['id']
    with app.app_context():
        db.session.get(Recording, rid).status = 'PROCESSING'
        db.session.commit()
    assert owner.post(f'/api/recordings/{rid}/versions/{vid}/restore').status_code == 400


def test_the_history_can_be_deleted(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second', notes='Second notes')
    assert owner.delete(f'/api/recordings/{rid}/versions').status_code == 200
    assert _versions(owner, rid, 'summary') == [] and _versions(owner, rid, 'notes') == []


# ---- the comparison ---------------------------------------------------------------

def test_compare_shows_the_lines_around_a_change():
    old = _segments(*[('Dana', f'Line number {i}.') for i in range(40)])
    data = json.loads(old)
    data[20]['sentence'] = 'Line number twenty.'
    data[30]['speaker'] = 'Lee'
    found = compare(old, json.dumps(data))
    assert found['changes'] == 2 and found['cut'] is False
    assert [r.get('skipped') for r in found['rows']] == [19, None, None, None, 7, None, None, None, 8]
    assert found['rows'][2]['text'] == [['=', 'Line number '], ['-', '20'], ['+', 'twenty'], ['=', '.']]
    assert found['rows'][6]['speaker'] == [['-', 'Dana'], ['+', 'Lee']] and found['rows'][2]['time'] == 200.0


def test_compare_of_two_different_transcripts_is_cut():
    old = _segments(*[('A', f'alpha {i} {"x" * (i % 7)}') for i in range(3000)])
    new = _segments(*[('B', f'other words {i}') for i in range(2500)])
    found = compare(old, new)
    assert found['cut'] is True and len(found['rows']) == 400 and found['changes'] == 3000


@pytest.mark.parametrize('old, new', [('', 'Text'), ('Text', ''), (None, 'a\nb'), ('a\r\nb', 'a\nb'), ('预算很高', '预算很低')])
def test_compare_of_short_texts(old, new):
    rows = compare(old, new)['rows']
    lines = [''.join(t for k, t in r['text'] if k != '-') for r in rows if 'text' in r]
    assert '\n'.join(lines).strip() == new


def test_a_flush_in_between_does_not_lose_the_reason(case):
    rid, _owner, *_ = case
    with app.app_context():
        rec = db.session.get(Recording, rid)
        vh.because(rec, None)
        rec.title = 'Another title'
        db.session.flush()
        rec.summary = 'Not kept'
        db.session.commit()
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
        rec.summary = 'Kept again'
        db.session.commit()
        assert TextVersion.query.filter_by(recording_id=rid).count() == 1


def _random_lists(rng):
    pool = [f'line {i}' for i in range(rng.choice((2, 6, 40)))]
    a = [rng.choice(pool) for _ in range(rng.randint(0, 60))]
    b = list(a) if rng.random() < .7 else [rng.choice(pool) for _ in range(rng.randint(0, 60))]
    for _ in range(rng.randint(0, 6)):
        at = rng.randint(0, len(b))
        b[at:at + rng.randint(0, 3)] = [rng.choice(pool) for _ in range(rng.randint(0, 3))]
    return a, b


def test_the_opcodes_make_one_list_from_the_other():
    rng = random.Random(3)
    for _ in range(3000):
        a, b = _random_lists(rng)
        codes, made, i, j = aligned(a, b), [], 0, 0
        for tag, i1, i2, j1, j2 in codes:
            assert (i1, j1) == (i, j) and (tag != 'equal' or a[i1:i2] == b[j1:j2])
            made += a[i1:i2] if tag == 'equal' else b[j1:j2]
            i, j = i2, j2
        assert (i, j) == (len(a), len(b)) and made == b
        assert all((x[0] == 'equal') != (y[0] == 'equal') for x, y in zip(codes, codes[1:]))
        source, target = '\n'.join(a), '\n'.join(b)
        assert vh._apply(source, json.loads(json.dumps(vh._changes(source, target)))) == target


def test_long_texts_with_repeated_lines_are_compared_in_time():
    rng = random.Random(5)
    few = ['yes', 'no', 'a b a b a b a b', 'word ' * 300]
    texts = ['\n'.join(rng.choices(few[:3], k=20000)) for _ in range(2)] + [
        '\n'.join(rng.choices(few, k=2000)) for _ in range(2)] + ['word ' * 40000, 'word other ' * 20000]
    started = time.monotonic()
    for old, new in zip(texts[::2], texts[1::2]):
        assert vh._apply(new, vh._changes(new, old)) == old
        assert compare(old, new)['changes'] > 0
    assert time.monotonic() - started < 20


def test_a_save_works_when_the_history_does_not(case, monkeypatch):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    _pause(rid)
    with app.app_context():
        TextVersion.query.filter_by(recording_id=rid).update({'data': b'damaged'})
        db.session.commit()
    _save(owner, rid, summary='Third')
    assert owner.get(f'/api/recordings/{rid}').get_json()['summary'] == 'Third'


def test_a_version_deleted_meanwhile_does_not_fail_the_save(case, monkeypatch):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    _pause(rid)
    pack = vh._changes

    def deleted_meanwhile(*args):
        db.session.execute(TextVersion.__table__.delete().where(TextVersion.__table__.c.recording_id == rid))
        return pack(*args)
    monkeypatch.setattr(vh, '_changes', deleted_meanwhile)
    _save(owner, rid, summary='Third')
    monkeypatch.undo()
    assert _texts(rid, 'summary') == ['Second']


def test_a_long_session_makes_a_version_each_hour(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    with app.app_context():
        TextVersion.query.filter_by(recording_id=rid).update({'replaced_at': datetime.utcnow() - timedelta(minutes=61)})
        db.session.commit()
    _save(owner, rid, summary='Third')
    assert _texts(rid, 'summary') == ['Second', 'First summary']


def test_an_editor_does_not_push_out_the_versions_of_the_owner(case):
    rid, owner, editor, *_ = case
    with app.app_context():
        system_settings.save('version_history_max_versions', '3')
        system_settings.save('version_history_max_kb', '8')
    _save(owner, rid, notes='Second notes')
    _transcript(owner, rid, _edited(0, 'By the owner'))
    mine = vh.canonical(_edited(0, 'By the owner'))
    rng = random.Random(2)
    for i in range(6):
        junk = ''.join(rng.choices('abcdefghijklmnopqrstuvwxyz0123456789', k=6000))
        _transcript(editor, rid, _edited(1, junk))
        _pause(rid, 61)
    assert mine in _texts(rid, 'transcript') and vh.canonical(FIRST) in _texts(rid, 'transcript')
    assert _texts(rid, 'notes') == ['First notes']
    # A text of the owner written since then is kept when the editor replaces it
    _transcript(owner, rid, _edited(0, 'Again by the owner'))
    _transcript(editor, rid, _edited(0, 'Replaced'))
    assert vh.canonical(_edited(0, 'Again by the owner')) in _texts(rid, 'transcript')


def test_a_transcript_with_odd_values_is_shown(case):
    rid, owner, *_ = case
    odd = '[{"speaker":5,"sentence":"x","start_time":NaN},{"speaker":{"a":1},"sentence":"y","start_time":1' + '0' * 400 + '}]'
    with app.app_context():
        db.session.get(Recording, rid).transcription = odd
        db.session.commit()
    _transcript(owner, rid, FIRST)
    vid = _versions(owner, rid)[0]['id']
    for mode in ('', '?compare=edit'):
        reply = owner.get(f'/api/recordings/{rid}/versions/{vid}{mode}')
        assert reply.status_code == 200 and b'NaN' not in reply.data
    assert vh.canonical('[' * 100000) == '[' * 100000


def test_notes_are_kept_as_they_were_written(case):
    rid, owner, *_ = case
    first = '[{"a": 1.0, "a": 2}]'
    _save(owner, rid, notes=first, summary='[Summary of the call](https://example.com)')
    _pause(rid)
    _save(owner, rid, notes='Processing failed twice', summary='Second')
    _pause(rid)
    _save(owner, rid, notes='Third')
    assert _texts(rid, 'notes')[:2] == ['Processing failed twice', first]
    assert _texts(rid, 'summary')[0] == '[Summary of the call](https://example.com)'


def test_a_restore_of_the_same_text_has_no_undo(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    url = f'/api/recordings/{rid}/versions/'
    vid = _versions(owner, rid, 'summary')[0]['id']
    assert owner.post(f'{url}{vid}/restore').get_json()['undo']
    assert owner.post(f'{url}{vid}/restore').get_json()['undo'] is None


def test_an_expired_version_is_not_found_and_a_hidden_history_can_be_deleted(case):
    rid, owner, editor, *_ = case
    _save(owner, rid, summary='Second')
    vid = _versions(owner, rid, 'summary')[0]['id']
    _pause(rid, 60 * 24 * 91)
    assert owner.get(f'/api/recordings/{rid}/versions/{vid}').status_code == 404
    with app.app_context():
        system_settings.save('enable_version_history', 'false')
    assert editor.delete(f'/api/recordings/{rid}/versions').status_code == 404
    assert owner.delete(f'/api/recordings/{rid}/versions').status_code == 200
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0


def test_alternating_lines_and_blank_lines_are_compared_in_time():
    pairs = [('a\nb\n' * 1000, 'a\nc\nb\n' * 700),
             ('\n\n'.join(f'old {i} words' for i in range(5000)), '\n\n'.join(f'new {i} text' for i in range(5000))),
             ('a b ' * 750, 'a a b b ' * 375), ('\n'.join(['a b ' * 60] * 400), '\n'.join(['a a b b ' * 30] * 400))]
    started = time.monotonic()
    for old, new in pairs:
        assert vh._apply(new, vh._changes(new, old)) == old
        compare(old, new)
    assert time.monotonic() - started < 20


def test_a_deleted_account_is_no_longer_named(case):
    rid, owner, editor, stranger, uids = case
    _save(editor, rid, summary='By the editor')
    assert _versions(owner, rid, 'summary')[0]['by'] == 'Eddie Editor'
    with app.app_context():
        db.session.get(User, uids[2]).is_admin = True
        extra = User(username=f'vh_gone_{rid}_{uids[0]}', email=f'gone_{rid}_{uids[0]}@local.test', password='x')
        db.session.add(extra)
        db.session.flush()
        TextVersion.query.filter_by(recording_id=rid).update({'user_id': extra.id})
        gone = extra.id
        db.session.commit()
    assert stranger.delete(f'/admin/users/{gone}').status_code == 200
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).one().user_id is None
    assert _versions(owner, rid, 'summary')[0]['by'] is None


def test_a_restore_updates_the_participants_that_came_from_the_transcript(case):
    rid, owner, *_ = case
    labels = json.dumps([{**seg, 'speaker': 'SPEAKER_00' if seg['speaker'] == 'Dana' else 'SPEAKER_01'} for seg in json.loads(FIRST)])
    for entered, after in (('Dana, Lee', ''), ('Dana, Lee, a guest', 'Dana, Lee, a guest')):
        with app.app_context():
            vh.forget([rid])
            db.session.get(Recording, rid).transcription = labels
            db.session.commit()
        _transcript(owner, rid, FIRST)
        with app.app_context():
            db.session.get(Recording, rid).participants = entered
            db.session.commit()
        vid = _versions(owner, rid)[0]['id']
        reply = owner.post(f'/api/recordings/{rid}/versions/{vid}/restore').get_json()
        assert (reply['recording']['participants'] or '') == after


def test_the_list_opens_on_the_text_changed_last(case):
    rid, owner, *_ = case
    url = f'/api/recordings/{rid}/versions'
    reply = owner.get(url).get_json()
    assert reply == {'field': 'transcript', 'counts': {'transcript': 0, 'summary': 0, 'notes': 0}, 'versions': []}
    _save(owner, rid, summary='Second')
    _pause(rid)
    _save(owner, rid, summary='Third')
    _pause(rid)
    _save(owner, rid, notes='Second notes')
    reply = owner.get(url).get_json()
    assert reply['field'] == 'notes' and len(reply['versions']) == 1
    assert reply['counts'] == {'transcript': 0, 'summary': 2, 'notes': 1}
    _save(owner, rid, summary='Fourth')
    assert owner.get(url).get_json()['field'] == 'summary'
    assert owner.get(url + '?field=transcript').get_json()['field'] == 'transcript'


def test_notes_cleared_in_the_session_that_wrote_them_are_kept(case):
    rid, owner, *_ = case
    with app.app_context():
        db.session.get(Recording, rid).notes = None
        db.session.commit()
    for text in ('Call', 'Call Sam about the budget', 'Call Sam about the budget on Monday', ''):
        _save(owner, rid, notes=text)
    assert _texts(rid, 'notes') == ['Call Sam about the budget on Monday', '']
    # A restore over the empty notes is an entry of its own and can be undone
    vid = _versions(owner, rid, 'notes')[0]['id']
    url = f'/api/recordings/{rid}/versions/'
    reply = owner.post(f'{url}{vid}/restore').get_json()
    rows = _versions(owner, rid, 'notes')
    assert rows[0]['kinds'] == ['restore'] and reply['undo'] == rows[0]['id'] and len(rows) == 3
    assert owner.get(f"{url}{rows[0]['id']}").get_json()['changes'] == 1
    undone = owner.post(f"{url}{reply['undo']}/restore", json={'undo': True}).get_json()
    assert (undone['recording']['notes'] or '') == '' and len(_versions(owner, rid, 'notes')) == 2


def test_notes_replaced_by_a_chat_in_the_session_that_wrote_them_are_kept(case):
    rid, owner, *_ = case
    with app.app_context():
        db.session.get(Recording, rid).notes = None
        db.session.commit()
    chat = '## Ambrose chat\n\n' + 'A sentence of the answer. ' * 30
    for text in ('Call', 'Call Sam on Monday'):
        _save(owner, rid, notes=text)
    # The new text is longer, so its length does not show that something is gone
    _save(owner, rid, notes=chat, replaces_notes=True)
    assert _texts(rid, 'notes') == ['Call Sam on Monday', '']
    # What follows is a session again, and nothing is left over from the replacement
    _save(owner, rid, notes=chat + 'More.')
    assert _texts(rid, 'notes') == ['Call Sam on Monday', '']
    # Only true counts, and only together with notes
    _save(owner, rid, notes='Other notes of the same length. ' * 30, replaces_notes='yes')
    _save(owner, rid, title='A title', replaces_notes=True)
    assert _texts(rid, 'notes') == ['Call Sam on Monday', '']


def test_most_of_a_text_deleted_within_a_session_is_kept(case):
    rid, owner, *_ = case
    long = 'One sentence of the summary. ' * 30
    for text in (long, long + 'More.', long[:200], long[:150]):
        _save(owner, rid, summary=text)
    assert _texts(rid, 'summary') == [long + 'More.', 'First summary']


def test_a_change_of_the_times_is_shown_and_restored(case):
    rid, owner, *_ = case
    moved = [dict(s) for s in json.loads(FIRST)]
    moved[1]['start_time'] += .25
    _transcript(owner, rid, json.dumps(moved))
    version = _versions(owner, rid)[0]
    assert version['kinds'] == ['times']
    url = f"/api/recordings/{rid}/versions/{version['id']}"
    now, was = moved[1]['start_time'], json.loads(FIRST)[1]['start_time']
    found = owner.get(url).get_json()
    assert found['changes'] == 1
    changed = [row for row in found['rows'] if row.get('changed')]
    assert [(row['times'][0][0], row['times'][1][0]) for row in changed] == [(now, was)]
    assert owner.get(url + '?compare=edit').get_json()['changes'] == 1
    assert owner.post(url + '/restore').status_code == 200
    with app.app_context():
        assert vh.canonical(db.session.get(Recording, rid).transcription) == vh.canonical(FIRST)


@pytest.mark.parametrize('entered', ['Dana, Lee', 'Dana', 'A guest, Dana', ''])
def test_undo_puts_the_participants_back(case, entered):
    """Names that a person entered stay, and Undo brings back exactly what was there."""
    rid, owner, *_ = case
    _transcript(owner, rid, json.dumps([{**s, 'speaker': 'Kim' if s['speaker'] == 'Lee' else s['speaker']} for s in json.loads(FIRST)]))
    for start in (entered, 'Dana, Kim'):
        with app.app_context():
            db.session.get(Recording, rid).participants = start
            db.session.commit()
        vid = _versions(owner, rid)[-1]['id']
        url = f'/api/recordings/{rid}/versions/'
        reply = owner.post(f'{url}{vid}/restore').get_json()
        assert (reply['recording']['participants'] or '') == ('Dana, Lee' if start == 'Dana, Kim' else start)
        undone = owner.post(f"{url}{reply['undo']}/restore",
                            json={'undo': True, 'participants': reply.get('participants_before')}).get_json()
        assert (undone['recording']['participants'] or '') == start


def test_a_changed_name_is_shown_whole():
    old, new = _segments(('Dana Lee', 'Same.')), _segments(('Dana Kim', 'Same.'))
    assert compare(old, new)['rows'][0]['speaker'] == [['-', 'Dana Lee'], ['+', 'Dana Kim']]


def test_a_newer_text_that_is_saved_over_is_kept(case):
    rid, owner, *_ = case
    base = owner.get(f'/api/recordings/{rid}').get_json()['text_versions']
    _save(owner, rid, summary='From the first tab')
    refused = owner.post('/save', json={'id': rid, 'summary': 'From the second tab', 'base_versions': base})
    newer = refused.get_json()['versions']['summary']
    # The version alone is an ordinary next save; a wrong one is refused with the mark too
    wrong = {'id': rid, 'summary': 'From the second tab', 'base_versions': {'summary': 'over:' + base['summary']}}
    assert owner.post('/save', json=wrong).status_code == 409
    _save(owner, rid, summary='From the second tab', base_versions={'summary': f'over:{newer}'})
    _save(owner, rid, summary='And one more word')
    assert _texts(rid, 'summary') == ['From the first tab', 'First summary']


# ---- the findings of the review before v0.12.20 ---------------------------------

def _words(first, count, second):
    """Characters without spaces, every other one the same in two such texts."""
    return ''.join(chr(first + i) + chr(second + i) for i in range(count))


@pytest.mark.parametrize('old, new', [
    (_words(0x3400, 6000, 0x5000), _words(0x3400, 6000, 0x7000)),              # all different, one line
    ('a b ' * 40000, 'b a ' * 40000),
    ('\n'.join(f'{i % 9000}' for i in range(40000)), '\n'.join(f'{i % 9000} x' if i % 2 else f'{i % 9000}' for i in range(40000))),
    ('\n'.join('a b ' * 500 + str(i) for i in range(400)), '\n'.join('b a ' * 500 + str(i) for i in range(400))),
])
def test_texts_made_to_be_slow_are_compared_in_time(old, new):
    started = time.monotonic()
    compare(old, new)
    assert vh._apply(new, vh._changes(new, old)) == old
    assert time.monotonic() - started < 25   # 1 to 2 s; minutes without the limit


def test_a_long_paragraph_is_still_compared_word_by_word():
    words = [f'word{i % 700}' for i in range(6000)]
    changed = words[:3000] + ['inserted'] + words[3001:]
    row = compare(' '.join(words), ' '.join(changed))['rows'][0]
    assert ['-', words[3000]] in row['text'] and ['+', 'inserted'] in row['text']


@pytest.mark.parametrize('field', ['transcription', 'transcription_translation'])
def test_a_transcript_must_be_text(case, field):
    rid, _owner, editor, *_ = case
    reply = editor.post(f'/recording/{rid}/update_transcription', json={field: 5})
    assert reply.status_code == 400 and reply.get_json()['code'] == 'field_must_be_string'


@pytest.mark.parametrize('text', ['[' * 200000, '[{"a":' * 50000, '[1]', '{}'])
def test_no_text_keeps_the_replaced_transcript_out_of_the_history(case, text):
    rid, _owner, editor, *_ = case
    _transcript(editor, rid, text)
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)]


def test_a_damaged_version_does_not_lose_the_replaced_text(case):
    rid, owner, *_ = case
    _save(owner, rid, summary='Second')
    _pause(rid)
    with app.app_context():
        TextVersion.query.filter_by(recording_id=rid).update({'data': b'damaged'})
        db.session.commit()
    _save(owner, rid, summary='Third')
    with app.app_context():
        newest = TextVersion.query.filter_by(recording_id=rid).order_by(TextVersion.id.desc()).first()
        assert vh._unpack(newest.data) == 'Second'


def _new_summary(rid, user_id, text, **options):
    """As a job writes it."""
    with app.app_context(), vh.job_of(user_id, **options):
        db.session.get(Recording, rid).summary = text
        db.session.commit()


def test_summaries_an_editor_asks_for_do_not_push_out_those_of_the_owner(case):
    rid, owner, _editor, _x, uids = case
    with app.app_context():
        system_settings.save('version_history_max_versions', '3')
    _save(owner, rid, summary='By the owner')
    for i in range(6):
        _new_summary(rid, uids[1], f'AI {i}')
        _pause(rid, 61)
    texts = _texts(rid, 'summary')
    assert 'By the owner' in texts and 'First summary' in texts
    newest = _versions(owner, rid, 'summary')[0]
    assert newest['by'] == 'Eddie Editor' and newest['kinds'] == ['summarize']


def test_a_new_summary_after_a_trim_removes_the_earlier_ones(case):
    rid, owner, _editor, _x, uids = case
    _save(owner, rid, summary='About the cut part')
    _new_summary(rid, uids[0], '[Summary generation failed: timeout]', keep_summary=False)
    assert 'About the cut part' in _texts(rid, 'summary')
    _new_summary(rid, uids[0], 'About the rest', keep_summary=False)
    assert _texts(rid, 'summary') == []


def test_a_text_saved_by_another_request_meanwhile_is_kept(case):
    rid, owner, _editor, _x, uids = case
    with app.app_context():
        rec = db.session.get(Recording, rid)
        assert rec.summary == 'First summary'
        with app.app_context():
            other = db.session.get(Recording, rid)
            other.summary = 'Saved meanwhile'
            db.session.commit()
        rec.summary = 'Third'
        db.session.commit()
    assert _texts(rid, 'summary') == ['Saved meanwhile', 'First summary']


def test_turning_the_history_off_is_in_the_audit_log(case):
    from src.models import AuditEvent
    rid, owner, _editor, _x, uids = case
    _save(owner, rid, summary='Second')
    for keep in ({}, {'keep_version_history': 'on'}):
        owner.post('/account', data={'preferences_form': '1', 'keep_version_history_shown': '1', **keep})
    with app.app_context():
        rows = AuditEvent.query.filter_by(event='auth.version_history.changed', actor_user_id=uids[0]).order_by(
            AuditEvent.id).all()
        details = [row.details if isinstance(row.details, dict) else json.loads(row.details) for row in rows]
    assert details[-2:] == [{'enabled': False, 'count': 1}, {'enabled': True, 'count': 0}]


def test_an_automatic_summary_is_recorded_for_the_person_who_asked_for_the_transcription(case, monkeypatch):
    """Junk that an editor saves while the recording is transcribed again is
    replaced by the automatic summary: that is no change of the owner."""
    from src.services.job_queue import job_queue
    from src.tasks.processing import queue_auto_summary
    rid, owner, editor, _x, uids = case
    queued = []
    monkeypatch.setattr(job_queue, 'enqueue', lambda *args, **kw: queued.append((args[0], kw['params'])))
    for asker in uids[:2]:
        with app.app_context(), vh.job_of(asker):
            queue_auto_summary(rid)
    assert [user_id for user_id, _params in queued] == [uids[0]] * 2
    assert [params.get('asked_by') for _user_id, params in queued] == [None, uids[1]]

    with app.app_context():
        system_settings.save('version_history_max_versions', '3')
    _save(owner, rid, summary='By the owner')
    for i in range(6):
        _save(editor, rid, summary=f'junk {i}')
        _pause(rid, 61)
        _new_summary(rid, queued[1][1]['asked_by'], f'AI {i}')
        _pause(rid, 61)
    texts = _texts(rid, 'summary')
    assert 'By the owner' in texts and 'First summary' in texts


def test_the_job_runner_names_the_person_who_asked():
    """The params win over the owner of the job, whose id an automatic summary has."""
    import inspect
    from src.services import job_queue as module
    assert "params.get('asked_by') or params.get('user_id') or job.user_id" in inspect.getsource(module)


def test_a_save_during_a_deletion_does_not_write_into_a_newer_version(case, monkeypatch):
    """SQLite gives the ids of deleted versions to the next ones. A save that
    had read a version before the deletion must not change such a new one."""
    rid, owner, editor, *_ = case
    written = [FIRST] + [_edited(i, f'Text number {i}') for i in range(5)]
    # Two changed segments: with the changes of another version, one of them is wrong
    written[3] = _edited(0, 'Somebody else wrote this', written[3])
    _transcript(owner, rid, written[1])
    _pause(rid)
    store, reading = vh._store_as_changes, threading.Event()

    def slowly(*args):
        if not reading.is_set():
            reading.set()
            time.sleep(1.5)
        return store(*args)
    monkeypatch.setattr(vh, '_store_as_changes', slowly)
    replies = []
    slow = threading.Thread(target=lambda: replies.append(
        owner.post(f'/recording/{rid}/update_transcription', json={'transcription': written[2]}).status_code))
    slow.start()
    assert reading.wait(20)
    with app.app_context():
        vh.forget([rid])
        db.session.commit()
    _transcript(editor, rid, written[3])
    with app.app_context():
        TextVersion.query.filter_by(recording_id=rid).update({'last_at': datetime(2026, 1, 1)})
        db.session.commit()
    _transcript(editor, rid, written[4])
    slow.join()
    assert replies == [200]
    assert set(_texts(rid, 'transcript')) <= {vh.canonical(text) for text in written}


# ---- notes exported from a recording chat ------------------------------------

def _notes_base(client, rid):
    return client.get(f'/api/recordings/{rid}').get_json()['text_versions']['notes']


def test_one_notes_only_export_save_keeps_the_replaced_owner_notes(case):
    rid, owner, *_ = case
    reply = owner.post('/save', json={'id': rid, 'notes': '## Ambrose chat\n\nExported',
                                      'base_versions': {'notes': _notes_base(owner, rid)}})
    assert reply.status_code == 200
    assert reply.get_json()['recording']['notes'] == '## Ambrose chat\n\nExported'
    assert _texts(rid, 'notes') == ['First notes']
    rows = _versions(owner, rid, 'notes')
    assert len(rows) == 1 and rows[0]['kinds'] == ['edit'] and rows[0]['by_me'] is True
    assert _versions(owner, rid, 'summary') == []


def test_notes_export_creates_no_version_when_history_is_off_or_for_a_recipient(case):
    rid, owner, editor, _x, uids = case
    with app.app_context():
        system_settings.save('enable_version_history', 'false')
    _save(owner, rid, notes='Exported with history off')
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
    assert owner.get(f'/api/recordings/{rid}/versions').status_code == 404
    with app.app_context():
        system_settings.save('enable_version_history', 'true')
    with app.app_context():
        user = db.session.get(User, uids[0])
        user.keep_version_history = False
        db.session.commit()
    _save(owner, rid, notes='Exported with owner history off')
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
    with app.app_context():
        user = db.session.get(User, uids[0])
        user.keep_version_history = True
        db.session.commit()
    reply = editor.post('/save', json={'id': rid, 'notes': 'Recipient export'})
    assert reply.status_code == 200 and reply.get_json()['recording']['notes'] == 'Recipient export'
    with app.app_context():
        assert TextVersion.query.filter_by(recording_id=rid).count() == 0
        assert db.session.get(Recording, rid).notes == 'Exported with owner history off'
    assert _versions(owner, rid, 'notes') == []


def test_exports_in_one_editing_session_make_one_version(case):
    rid, owner, *_ = case
    for text in ('Export one', 'Export two'):
        _save(owner, rid, notes=text, base_versions={'notes': _notes_base(owner, rid)})
    assert _texts(rid, 'notes') == ['First notes']
    _pause(rid)
    _save(owner, rid, notes='Export three', base_versions={'notes': _notes_base(owner, rid)})
    assert _texts(rid, 'notes') == ['Export two', 'First notes']
    rows = _versions(owner, rid, 'notes')
    assert len(rows) == 2 and all(r['kinds'] == ['edit'] for r in rows)


def test_mostly_removed_or_cleared_export_notes_follow_the_existing_rule(case):
    rid, owner, *_ = case
    long = 'One sentence of the notes. ' * 30
    for text in (long, long + 'More.', long[:200], long[:150]):
        _save(owner, rid, notes=text)
    assert _texts(rid, 'notes') == [long + 'More.', 'First notes']
    _pause(rid)
    _save(owner, rid, notes='')
    assert _texts(rid, 'notes')[0] == long[:150]
    with app.app_context():
        assert db.session.get(Recording, rid).notes == ''


def test_a_pre_export_notes_version_can_be_restored(case):
    rid, owner, *_ = case
    _save(owner, rid, notes='Exported chat', base_versions={'notes': _notes_base(owner, rid)})
    vid = _versions(owner, rid, 'notes')[0]['id']
    reply = owner.post(f'/api/recordings/{rid}/versions/{vid}/restore')
    assert reply.status_code == 200
    body = reply.get_json()
    assert body['recording']['notes'] == 'First notes'
    assert body['undo']
    with app.app_context():
        assert db.session.get(Recording, rid).notes == 'First notes'
