"""Queue status counts are read with one grouped query."""

import os
from contextlib import contextmanager
from datetime import datetime

import pytest
from sqlalchemy import event

from src.app import app
from src.database import db
from src.models import ProcessingJob, Recording, User
from src.services.job_queue import job_queue


@pytest.fixture
def queued_jobs():
    with app.app_context():
        stamp = f"{os.getpid()}_{datetime.utcnow().timestamp()}"
        user = User(username=f"qsc_{os.getpid()}"[:20], email=f"qsc_{stamp}@example.com")
        db.session.add(user)
        db.session.commit()
        job_queue.init_app(app)
        baseline = job_queue.get_queue_status()
        job_types = [
            ('transcribe', 'queued'),
            ('merge', 'processing'),
            ('summarize', 'queued'),
            ('translate_transcription', 'processing'),
            ('trim', 'queued'),
            ('meeting_bot_fetch', 'processing'),
            ('index_chunks', 'queued'),
            ('index_chunks', 'processing'),
            ('transcribe', 'completed'),
        ]
        jobs = []
        for index, (job_type, status) in enumerate(job_types):
            recording = Recording(
                user_id=user.id, title=f"Queue counts {index}", status="PENDING",
                audio_path=f"/tmp/qsc_{index}.mp3", original_filename=f"qsc_{index}.mp3")
            db.session.add(recording)
            db.session.flush()
            jobs.append(ProcessingJob(user_id=user.id, recording_id=recording.id,
                                      job_type=job_type, status=status))
        db.session.add_all(jobs)
        db.session.commit()
        user_id = user.id
    yield user_id, baseline
    with app.app_context():
        ProcessingJob.query.filter_by(user_id=user_id).delete()
        Recording.query.filter_by(user_id=user_id).delete()
        User.query.filter_by(id=user_id).delete()
        db.session.commit()


@contextmanager
def _capture_queue_queries():
    statements = []
    with app.app_context():
        engine = db.engine

    def _before(conn, cursor, statement, parameters, context, executemany):
        if 'FROM processing_job' in statement:
            statements.append(statement)

    event.listen(engine, 'before_cursor_execute', _before)
    try:
        yield statements
    finally:
        event.remove(engine, 'before_cursor_execute', _before)


def test_queue_status_count_matches_each_queue_and_uses_one_query(queued_jobs):
    _, before = queued_jobs
    with app.app_context():
        with _capture_queue_queries() as statements:
            after = job_queue.get_queue_status()

    assert len(statements) == 1
    expected = {
        'transcription_queue': ('transcription', {'queued': 1, 'processing': 1}),
        'summary_queue': ('summary', {'queued': 1, 'processing': 1}),
        'convert_queue': ('convert', {'queued': 1, 'processing': 1}),
        'index_queue': ('index', {'queued': 1, 'processing': 1}),
    }
    for response_name, (_, delta) in expected.items():
        for status, amount in delta.items():
            assert after[response_name][status] == before[response_name][status] + amount
        assert after[response_name]['workers'] == before[response_name]['workers']
    assert after['is_running'] == before['is_running']
