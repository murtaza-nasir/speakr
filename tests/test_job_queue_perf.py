"""Performance behaviour of the job queue (PERF-1).

Workers skip the fair-order queries when no job is claimable, leave the large
payload columns out of the ordering query, load only the winning job's params
when claiming it, and wake from their idle wait when this process enqueues a
job. A queue-order index backs the waiting-job reads and is added to existing
databases by startup migration 0017.

SHARED-DB: every test removes its users, recordings and jobs, and marks any
leftover queued jobs completed before it starts.
"""

import json
import threading
import time as clock
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, inspect, text

from src.app import app, db
from src.models import ProcessingJob, Recording, User
from src.services import job_queue as jq
from src.services.job_queue import job_queue


@pytest.fixture
def queue():
    """Makes users, recordings and jobs, and removes them afterwards."""
    users, recordings = [], []
    previous_app = job_queue._app
    previous_owner, previous_running = job_queue._is_owner, job_queue._running
    job_queue.init_app(app)
    with app.app_context():
        # Jobs left behind by another test file would compete for a claim.
        ProcessingJob.query.filter(ProcessingJob.status == 'queued').update(
            {'status': 'completed'}, synchronize_session=False)
        db.session.commit()

        class Make:
            @staticmethod
            def user():
                token = uuid.uuid4().hex[:8]
                user = User(username=f'qp_{token}', email=f'qp_{token}@local.test', password='x')
                db.session.add(user)
                db.session.commit()
                users.append(user.id)
                return user.id

            @staticmethod
            def recording(user_id=None, **fields):
                fields.setdefault('status', 'COMPLETED')
                fields.setdefault('title', 'Queue perf recording')
                rec = Recording(user_id=user_id or Make.user(), audio_path='/tmp/qp.mp3', **fields)
                db.session.add(rec)
                db.session.commit()
                recordings.append(rec.id)
                return rec

            @staticmethod
            def job(recording, job_type, status='queued', **fields):
                job = ProcessingJob(user_id=recording.user_id, recording_id=recording.id,
                                    job_type=job_type, status=status, **fields)
                db.session.add(job)
                db.session.commit()
                return job

        try:
            yield Make
        finally:
            db.session.rollback()
            if recordings:
                ProcessingJob.query.filter(
                    ProcessingJob.recording_id.in_(recordings)
                ).delete(synchronize_session=False)
                Recording.query.filter(
                    Recording.id.in_(recordings)
                ).delete(synchronize_session=False)
            if users:
                User.query.filter(
                    User.id.in_(users)
                ).delete(synchronize_session=False)
            db.session.commit()
            job_queue._app = previous_app
            job_queue._is_owner, job_queue._running = previous_owner, previous_running


class _Statements:
    """SQL statements executed while the listener is attached."""

    def __init__(self):
        self.texts = []

    def __call__(self, conn, cursor, statement, parameters, context, executemany):
        self.texts.append(statement)


def _capture_sql(fn):
    statements = _Statements()
    event.listen(db.engine, 'before_cursor_execute', statements)
    try:
        result = fn()
    finally:
        event.remove(db.engine, 'before_cursor_execute', statements)
    return result, statements.texts


def test_idle_claim_skips_turn_order_and_runs_one_limited_query(queue):
    with patch.object(job_queue, 'turn_order',
                      side_effect=AssertionError('turn_order must not run for an empty queue')):
        claimed, statements = _capture_sql(
            lambda: job_queue._claim_next_job(['transcribe'], 'transcription'))

    assert claimed is None
    queries = [sql for sql in statements if 'processing_job' in sql.lower()]
    assert len(queries) == 1, queries
    upper = queries[0].upper()
    assert 'EXISTS' in upper or 'LIMIT' in upper
    assert 'ORDER BY' not in upper


def test_claim_skips_turn_order_when_only_delayed_jobs_are_waiting(queue):
    rec = queue.recording()
    queue.job(rec, 'transcribe',
              retry_after_at=datetime.utcnow() + timedelta(minutes=5))
    with patch.object(job_queue, 'turn_order',
                      side_effect=AssertionError('turn_order must not run without a claimable job')):
        assert job_queue._claim_next_job(['transcribe'], 'transcription') is None


def test_turn_order_leaves_payload_columns_unloaded(queue):
    rec = queue.recording()
    job = queue.job(rec, 'transcribe',
                    params=json.dumps({'language': 'en'}),
                    restore_state=json.dumps({'kind': 'summary'}))

    with app.app_context():
        order = job_queue.turn_order(['transcribe'])
        ids = [queued.id for queued in order]
        unloaded = inspect(order[0]).unloaded

    assert ids == [job.id]
    assert {'params', 'restore_state'} <= unloaded


def test_claim_loads_params_but_not_restore_state_for_the_winner(queue):
    rec = queue.recording(status='QUEUED')
    params = {'language': 'fr', 'tag_id': 7}
    job = queue.job(
        rec, 'transcribe',
        params=json.dumps(params),
        restore_state=json.dumps({'v': 1, 'kind': 'transcription'}),
        progress_done=3, progress_total=10, progress_kind='chunks',
        stage='transcribing', stage_detail='aligning',
    )

    claimed, statements = _capture_sql(
        lambda: job_queue._claim_next_job(['transcribe'], 'transcription'))

    assert claimed is not None and claimed.id == job.id
    assert json.loads(claimed.params) == params
    assert claimed.status == 'processing'
    assert claimed.started_at is not None
    assert claimed.retry_after_at is None
    assert claimed.progress_done is None
    assert claimed.progress_total is None
    assert claimed.progress_kind is None
    assert claimed.stage is None
    assert claimed.stage_detail is None
    assert claimed.user_id == rec.user_id
    assert claimed.recording_id == rec.id
    assert claimed.job_type == 'transcribe'
    assert 'params' not in inspect(claimed).unloaded
    assert 'restore_state' in inspect(claimed).unloaded

    processing = [sql for sql in statements if 'processing_job' in sql.lower()]
    assert any('params' in sql.lower() for sql in processing), processing
    assert all('restore_state' not in sql.lower() for sql in processing), processing


def test_wake_returns_a_sleeper_whose_mark_is_older_than_the_wake():
    sleeper = jq._WakeableSleep()
    sleeper.mark()
    sleeper.wake()

    started = clock.monotonic()
    sleeper.sleep(5)

    assert clock.monotonic() - started < 1


def test_wake_interrupts_a_sleeper_for_its_full_timeout():
    sleeper = jq._WakeableSleep()
    entered = threading.Event()
    finished = threading.Event()

    def wait():
        sleeper.mark()
        entered.set()
        sleeper.sleep(10)
        finished.set()

    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    try:
        assert entered.wait(5)
        sleeper.wake()
        assert finished.wait(5), 'sleep did not wake when woken'
        thread.join(5)
        assert not thread.is_alive()
    finally:
        sleeper.wake()


def test_sleeper_still_returns_after_the_fallback_timeout():
    sleeper = jq._WakeableSleep()
    sleeper.mark()

    started = clock.monotonic()
    sleeper.sleep(0.02)
    elapsed = clock.monotonic() - started

    assert 0.005 <= elapsed < 2


def test_enqueue_wakes_workers_after_committing_the_job(queue):
    rec = queue.recording(status='PENDING')
    seen = []

    def wake():
        with app.app_context():
            seen.append(ProcessingJob.query.filter_by(
                recording_id=rec.id, job_type='transcribe').count())

    with patch.object(jq._wakeable_sleep, 'wake', side_effect=wake) as wake_mock:
        job_queue.enqueue(rec.user_id, rec.id, 'transcribe')

    assert wake_mock.call_count == 1
    assert seen == [1]


def test_a_delayed_job_keeps_its_place_in_the_turn_order(queue):
    user_a, user_b = queue.user(), queue.user()
    rec_a1 = queue.recording(user_a, status='QUEUED')
    rec_a2 = queue.recording(user_a, status='QUEUED')
    rec_b1 = queue.recording(user_b, status='QUEUED')
    rec_b2 = queue.recording(user_b, status='QUEUED')
    base = datetime(2026, 1, 1)
    delayed = queue.job(
        rec_a1, 'transcribe', created_at=base,
        retry_after_at=datetime.utcnow() + timedelta(minutes=5))
    b1 = queue.job(rec_b1, 'transcribe', created_at=base + timedelta(seconds=1))
    b2 = queue.job(rec_b2, 'transcribe', created_at=base + timedelta(seconds=2))
    a2 = queue.job(rec_a2, 'transcribe', created_at=base + timedelta(seconds=3))

    claimed = []
    for _ in range(2):
        job = job_queue._claim_next_job(['transcribe'], 'transcription')
        assert job is not None
        claimed.append(job.id)
    assert claimed == [b1.id, b2.id]

    delayed.retry_after_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    claimed = []
    for _ in range(2):
        job = job_queue._claim_next_job(['transcribe'], 'transcription')
        assert job is not None
        claimed.append(job.id)
    assert claimed == [delayed.id, a2.id]


def test_queue_order_index_is_declared_and_created_by_migration(queue, tmp_path):
    from src.init_db import _add_processing_job_queue_order_index

    names = {index['name']: index['column_names']
             for index in inspect(db.engine).get_indexes('processing_job')}
    assert names.get('ix_processing_job_queue_order') == ['status', 'created_at', 'id']
    assert db.session.execute(text(
        "SELECT COUNT(*) FROM schema_migrations WHERE migration_id = "
        "'0017_processing_job_queue_order_index'")).scalar() == 1

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            'CREATE TABLE processing_job (id INTEGER PRIMARY KEY, status VARCHAR(20), '
            'created_at DATETIME)'))
    _add_processing_job_queue_order_index(engine, app)
    _add_processing_job_queue_order_index(engine, app)
    created = {index['name']: index['column_names']
               for index in inspect(engine).get_indexes('processing_job')}
    assert created.get('ix_processing_job_queue_order') == ['status', 'created_at', 'id']
