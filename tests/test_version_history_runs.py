"""Version history under real use: jobs that finish, fail, are canceled or
restarted, several people saving at once, random actions against a reference,
and what merging and the bulk actions leave."""

import json
import os
import random
import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from src.app import app
from src.database import db
from src.models import APIToken, ProcessingJob, Recording, TextVersion
from src.services import version_history as vh
from src.services.job_queue import job_queue
from src.services.transcription.base import TranscriptionResponse, TranscriptionSegment
from src.tasks import processing as proc
from src.utils import system_settings
from src.utils.token_auth import hash_token
from tests.test_version_history import FIRST, _edited, _pause, _save, _texts, _transcript, _versions, case  # noqa: F401
from tests.test_job_cancel import _claim, _run_transcription


@pytest.fixture
def runs(case):  # noqa: F811
    job_queue.init_app(app)
    with app.app_context():
        ProcessingJob.query.filter(ProcessingJob.status == 'queued').update(
            {'status': 'completed', 'completed_at': datetime(2020, 1, 1)}, synchronize_session=False)
        rec = db.session.get(Recording, case[0])
        rec.audio_path, rec.original_filename = 'local://m.wav', 'm.wav'
        db.session.commit()
    yield case
    with app.app_context():
        ProcessingJob.query.filter_by(recording_id=case[0]).delete()
        db.session.commit()


def _connector(answer=None, error=None, during=None):
    connector = MagicMock()
    connector.PROVIDER_NAME = 'fake'
    connector.supports_diarization = True

    def transcribe(*_args, **_kwargs):
        if during:
            during()
        if error:
            raise error
        return answer
    connector.transcribe.side_effect = transcribe
    return connector


def _answer(text):
    return TranscriptionResponse(text=text, segments=[TranscriptionSegment(text=text, speaker='SPEAKER_00', start_time=0.0,
                                                                           end_time=2.0)], provider='fake')


def _reprocess(client, rid, kind='transcription'):
    storage = MagicMock()
    storage.exists.return_value = True
    with patch('src.services.storage.get_storage_service', return_value=storage), \
         patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.llm_config.get_client', return_value=MagicMock()):
        reply = client.post(f'/recording/{rid}/reprocess_{kind}', json={})
    assert reply.status_code == 200, reply.get_json()
    with app.app_context():
        return ProcessingJob.query.filter_by(recording_id=rid).order_by(ProcessingJob.id.desc()).first().id


def _run(job_id, tmp_path, connector):
    with app.app_context():
        claimed = _claim(job_id, ['reprocess_transcription'])
        assert claimed is not None
        _run_transcription(claimed, connector, tmp_path)


# ---- jobs ------------------------------------------------------------------------

def test_a_finished_transcription_keeps_the_text_it_replaced(runs, tmp_path):
    rid, owner, *_ = runs
    job = _reprocess(owner, rid)
    _run(job, tmp_path, _connector(_answer('A new transcript.')))
    with app.app_context():
        assert 'A new transcript.' in db.session.get(Recording, rid).transcription
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)]
    assert [r['kinds'] for r in _versions(owner, rid)] == [['transcribe']]
    assert _texts(rid, 'summary') == ['First summary']


def test_a_failed_transcription_keeps_the_text_once(runs, tmp_path):
    rid, owner, *_ = runs
    job = _reprocess(owner, rid)
    with patch('src.services.job_queue.MAX_RETRIES', 1):
        _run(job, tmp_path, _connector(error=RuntimeError('service is down')))
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)]
    vid = _versions(owner, rid)[0]['id']
    with app.app_context():
        status = db.session.get(Recording, rid).status
        ProcessingJob.query.filter_by(recording_id=rid).delete()
        db.session.commit()
    reply = owner.post(f'/api/recordings/{rid}/versions/{vid}/restore')
    assert reply.status_code == 200, (status, reply.get_json())
    assert vh.canonical(reply.get_json()['recording']['transcription']) == vh.canonical(FIRST)


@pytest.mark.parametrize('when', ['waiting', 'running'])
def test_a_canceled_transcription_leaves_the_history_as_it_was(runs, tmp_path, when):
    rid, owner, *_ = runs
    _transcript(owner, rid, _edited(0, 'An edit'))
    before = {f: _texts(rid, f) for f in ('transcript', 'summary')}
    job = _reprocess(owner, rid)
    assert len(_texts(rid, 'transcript')) == 2
    if when == 'waiting':
        assert owner.delete(f'/api/recordings/jobs/{job}').status_code in (200, 202)
    else:
        def cancel():
            with app.app_context():
                db.session.execute(db.update(ProcessingJob).where(ProcessingJob.id == job).values(cancel_requested_at=datetime.utcnow()))
                db.session.commit()
        _run(job, tmp_path, _connector(_answer('Dropped.'), during=cancel))
    with app.app_context():
        assert vh.canonical(db.session.get(Recording, rid).transcription) == vh.canonical(_edited(0, 'An edit'))
    assert {f: _texts(rid, f) for f in before} == before


def test_a_restart_in_the_middle_makes_no_second_version(runs, tmp_path):
    rid, owner, *_ = runs
    job = _reprocess(owner, rid)
    with app.app_context():
        assert _claim(job, ['reprocess_transcription']) is not None
        job_queue.recover_orphaned_jobs()
        db.session.expire_all()
        assert db.session.get(ProcessingJob, job).status == 'queued'
    _run(job, tmp_path, _connector(_answer('After the restart.')))
    assert _texts(rid, 'transcript') == [vh.canonical(FIRST)] and _texts(rid, 'summary') == ['First summary']


def test_a_new_summary_keeps_the_one_it_replaced(runs):
    rid, owner, *_ = runs
    job = _reprocess(owner, rid, 'summary')
    reply = MagicMock()
    reply.choices = [MagicMock(message=MagicMock(content='A generated summary'), finish_reason='stop')]
    with app.app_context():
        claimed = _claim(job, ['reprocess_summary'], queue='summary')
        with patch.object(proc.llm_config, 'is_configured', return_value=True), \
             patch.object(proc, 'call_llm_completion', return_value=reply):
            job_queue._process_job(claimed)
    with app.app_context():
        assert db.session.get(Recording, rid).summary == 'A generated summary'
    assert _texts(rid, 'summary') == ['First summary']
    assert [r['kinds'] for r in _versions(owner, rid, 'summary')] == [['summarize']]


# ---- several people at once --------------------------------------------------------

def test_people_and_a_token_saving_at_once(case):  # noqa: F811
    rid, _owner, _editor, _x, uids = case
    with app.app_context():
        system_settings.save('version_history_max_versions', '1000')
        db.session.add(APIToken(user_id=uids[0], name='Script', token_hash=hash_token(f'run-{rid}'),
                                scopes=json.dumps(['read', 'write'])))
        db.session.commit()
    written = {'summary': {'First summary'}, 'transcript': {vh.canonical(FIRST)}}
    lock, wrong, saved, start = threading.Lock(), [], [], threading.Barrier(5)

    def work(kind, number):
        client = app.test_client()
        if kind != 'token':
            with client.session_transaction() as session:
                session['_user_id'], session['_fresh'] = str(uids[0] if kind == 'owner' else uids[1]), True
        start.wait()
        for i in range(25):
            summary, text = f'{kind} {number} {i}', vh.canonical(_edited(i % 6, f'{kind} {number} {i}'))
            with lock:
                written['summary'].add(summary)
                written['transcript'].add(text)
            if kind == 'token':
                reply = client.patch(f'/api/v1/recordings/{rid}', json={'summary': summary},
                                     headers={'Authorization': f'Bearer run-{rid}'})
            elif i % 2:
                reply = client.post(f'/recording/{rid}/update_transcription', json={'transcription': text})
            else:
                reply = client.post('/save', json={'id': rid, 'summary': summary})
            saved.append(reply.status_code)
            if reply.status_code != 200:
                wrong.append((kind, reply.status_code, reply.get_data(as_text=True)[:200]))

    def clean():
        client = app.test_client()
        with client.session_transaction() as session:
            session['_user_id'], session['_fresh'] = str(uids[0]), True
        start.wait()
        for _ in range(8):
            time.sleep(.15)
            reply = client.delete(f'/api/recordings/{rid}/versions')
            if reply.status_code != 200:
                wrong.append(('delete', reply.status_code, reply.get_data(as_text=True)[:200]))

    threads = [threading.Thread(target=work, args=a) for a in (('owner', 1), ('owner', 2), ('editor', 1), ('token', 1))]
    threads.append(threading.Thread(target=clean))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not wrong and len(saved) == 100, wrong[:5]
    for field in written:
        assert set(_texts(rid, field)) <= written[field]
    _save(_owner, rid, summary='The last one')
    assert set(_texts(rid, 'summary')) <= written['summary']


# ---- random actions against a reference ----------------------------------------------

class _Reference:
    """What the history should hold, kept in the plainest way: whole texts."""

    def __init__(self, most):
        self.text = {'transcript': vh.canonical(FIRST), 'summary': 'First summary', 'notes': 'First notes'}
        self.kept = {field: [] for field in self.text}      # newest first: [text, reasons, who, replaced, last]
        self.most, self.now = most, 0

    def replace(self, field, new, reason, who):
        old, rows = self.text[field], self.kept[field]
        self.text[field] = new
        if old == new:
            return
        if reason in ('edit', 'speakers') and rows and rows[0][2] == who \
                and rows[0][1] <= {'edit', 'speakers'} and self.now - rows[0][4] < 10 and self.now - rows[0][3] < 60:
            rows[0][1].add(reason)
            rows[0][4] = self.now
            return
        if rows and rows[0][2] == 'editor' and len(rows) >= self.most:
            rows[0][1].add(reason)
            rows[0][2], rows[0][4] = who, self.now
            return
        rows.insert(0, [old, {reason}, who, self.now, self.now])
        del rows[self.most:]


@pytest.mark.parametrize('seed', range(int(os.environ.get('VH_SEEDS', 8))))
def test_random_actions_match_a_plain_reference(case, seed):  # noqa: F811
    rid, owner, editor, *_ = case
    rng = random.Random(seed)
    most = rng.choice((3, 5, 50))
    with app.app_context():
        system_settings.save('version_history_max_versions', str(most))
    ref, names, step = _Reference(most), ('Dana', 'Lee', 'Kim', 'Ravi'), 0
    done = {}
    for step in range(90):
        who = rng.choice(('owner', 'owner', 'editor'))
        client = owner if who == 'owner' else editor
        action = rng.choice(('summary', 'notes', 'line', 'line', 'rename', 'add', 'drop', 'pause', 'pause', 'long pause',
                             'restore', 'restore', 'undo', 'same', 'cancel', 'delete'))
        done[action] = done.get(action, 0) + 1
        data = json.loads(ref.text['transcript'])
        if action == 'summary' or action == 'notes' and who == 'owner':
            field, new = action, f'{action} {step}\n' + 'line é\n' * rng.randint(0, 4)
            _save(client, rid, **{field: new})
            ref.replace(field, owner.get(f'/api/recordings/{rid}').get_json()[field], 'edit', who)
        elif action in ('line', 'rename', 'add', 'drop'):
            index, before = rng.randrange(len(data)), ref.text['transcript']
            if action == 'line':
                data[index]['sentence'] = f'Line {step} "x" \\ {{}}'
            elif action == 'add':
                data.insert(index, {'speaker': 'Dana', 'sentence': f'New {step}', 'start_time': step + .25, 'end_time': step + .5})
            elif action == 'drop' and len(data) > 2:
                del data[index]
            else:
                old, action = data[index]['speaker'], 'rename'
                new = rng.choice([n for n in names if n != old])
                data = [{**s, 'speaker': new if s['speaker'] == old else s['speaker']} for s in data]
            _transcript(client, rid, json.dumps(data, ensure_ascii=bool(step % 2)))
            new = vh.canonical(json.dumps(data))
            ref.replace('transcript', new, 'speakers' if action == 'rename' and new != before else 'edit', who)
        elif action in ('pause', 'long pause'):
            minutes = 11 if action == 'pause' else 61
            _pause(rid, minutes)
            ref.now += minutes
        elif action in ('restore', 'undo'):
            field = rng.choice(('transcript', 'summary', 'notes'))
            rows = _versions(owner, rid, field)
            assert len(rows) == len(ref.kept[field])
            if not rows:
                continue
            at = 0 if action == 'undo' else rng.randrange(len(rows))
            text = ref.kept[field][at][0]
            reply = owner.post(f"/api/recordings/{rid}/versions/{rows[at]['id']}/restore", json={'undo': action == 'undo'})
            assert reply.status_code == 200, reply.get_json()
            if action == 'undo':
                del ref.kept[field][0]
                ref.text[field] = text
            else:
                ref.replace(field, text, 'restore', 'owner')
        elif action == 'same':
            _transcript(client, rid, json.dumps(data, separators=(' ,', ' : ')))
        elif action == 'cancel':
            # A run clears the transcript and puts it back
            with app.app_context():
                full = len(ref.kept['transcript']) >= most
                if full:
                    continue
                rec = db.session.get(Recording, rid)
                text = rec.transcription
                vh.because(rec, 'transcribe')
                rec.transcription = None
                db.session.commit()
                rec.transcription = text
                db.session.commit()
        elif action == 'delete' and rng.random() < .15:
            assert owner.delete(f'/api/recordings/{rid}/versions').status_code == 200
            ref.kept = {field: [] for field in ref.kept}
        for field in ref.kept:
            assert _texts(rid, field) == [row[0] for row in ref.kept[field]], (seed, step, action, who, field)
    for field in ref.kept:
        assert [set(r['kinds']) for r in _versions(owner, rid, field)] == [row[1] for row in ref.kept[field]]
    assert len(done) >= 12


# ---- merge, bulk actions, automatic deletion ----------------------------------------

def test_bulk_delete_and_automatic_deletion_leave_nothing(case):  # noqa: F811
    _rid, owner, _editor, _x, uids = case
    from src.services import retention
    ids = []
    for _ in range(2):
        with app.app_context():
            rec = Recording(user_id=uids[0], title='Extra', status='COMPLETED', transcription=FIRST, summary='One',
                            created_at=datetime.utcnow() - timedelta(days=400), completed_at=datetime.utcnow() - timedelta(days=400))
            db.session.add(rec)
            db.session.commit()
            ids.append(rec.id)
        _save(owner, ids[-1], summary='Two')
        assert len(_versions(owner, ids[-1], 'summary')) == 1
    with patch('src.api.recordings.USERS_CAN_DELETE', True, create=True):
        reply = owner.delete('/api/recordings/bulk', json={'recording_ids': [ids[0]]})
    assert reply.status_code == 200, reply.get_json()
    with app.app_context(), patch.object(retention, 'ENABLE_AUTO_DELETION', True), \
            patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30), patch.object(retention, 'DELETION_MODE', 'full_recording'):
        retention.process_auto_deletion()
        assert Recording.query.filter(Recording.id.in_(ids)).count() == 0
        assert TextVersion.query.filter(TextVersion.recording_id.in_(ids)).count() == 0


def test_a_merged_recording_starts_without_a_history(case):  # noqa: F811
    from tests.merge_export_support import _endpoint_mocks
    rid, owner, _editor, _x, uids = case
    _save(owner, rid, summary='Second')
    with app.app_context():
        other = Recording(user_id=uids[0], title='Other', status='COMPLETED', transcription=FIRST, summary='x',
                          audio_path='local://b.wav')
        db.session.add(other)
        db.session.get(Recording, rid).audio_path = 'local://a.wav'
        db.session.commit()
        oid = other.id
    with _endpoint_mocks():
        reply = owner.post('/api/recordings/merge', json={'recording_ids': [rid, oid]})
    assert reply.status_code in (200, 202), reply.get_json()
    with app.app_context():
        new = Recording.query.filter(Recording.user_id == uids[0], Recording.id.notin_([rid, oid])).one()
        assert TextVersion.query.filter_by(recording_id=new.id).count() == 0
        assert TextVersion.query.filter_by(recording_id=rid).count() == 1
        for row in (new, db.session.get(Recording, oid)):
            db.session.delete(row)
        db.session.commit()


def test_a_bulk_reprocess_keeps_one_version_of_each(runs):
    rid, owner, *_ = runs
    with patch('src.services.llm_config.is_configured', return_value=True), \
         patch('src.services.llm_config.get_client', return_value=MagicMock()):
        reply = owner.post('/api/recordings/bulk-reprocess', json={'recording_ids': [rid], 'type': 'summary'})
    assert reply.get_json()['queued_ids'] == [rid], reply.get_json()
    assert _texts(rid, 'summary') == ['First summary']


def test_off_and_on_again_keeps_the_chain_readable(case):  # noqa: F811
    rid, owner, *_ = case
    for text in ('Two', 'Three'):
        _save(owner, rid, summary=text)
        _pause(rid)
    with app.app_context():
        system_settings.save('enable_version_history', 'false')
    for text in ('Not kept 1', 'Not kept 2'):
        _save(owner, rid, summary=text)
    with app.app_context():
        system_settings.save('enable_version_history', 'true')
    _save(owner, rid, summary='Four')
    assert _texts(rid, 'summary') == ['Not kept 2', 'Two', 'First summary']

