"""GET /api/v1/recordings/<id>/status: the stage and progress of the job.

The fields of earlier releases (status, queue_position, stage,
error_message, completed_at) are unchanged; processing_stage, stage_detail,
progress, progress_kind, job_started_at and cancel_requested are added.
"""

import os
import secrets
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, ProcessingJob, Recording, User
from src.utils.token_auth import hash_token


@pytest.fixture
def world():
    with app.app_context():
        name = f"v1st_{secrets.token_hex(4)}"
        user = User(username=name, email=f"{name}@local.test", password='x')
        db.session.add(user)
        db.session.commit()
        plain = f"test-token-{secrets.token_urlsafe(16)}"
        db.session.add(APIToken(user_id=user.id, token_hash=hash_token(plain), name='status'))
        db.session.commit()
        uid = user.id
        yield uid, plain
        db.session.rollback()
        ProcessingJob.query.filter_by(user_id=uid).delete(synchronize_session=False)
        Recording.query.filter_by(user_id=uid).delete(synchronize_session=False)
        APIToken.query.filter_by(user_id=uid).delete(synchronize_session=False)
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _recording(uid, status):
    recording = Recording(user_id=uid, title='Sync', status=status, original_filename='s.wav')
    db.session.add(recording)
    db.session.commit()
    return recording.id


def _job(uid, recording_id, status, job_type='transcribe', **fields):
    job = ProcessingJob(user_id=uid, recording_id=recording_id, job_type=job_type, status=status, **fields)
    db.session.add(job)
    db.session.commit()
    return job.id


def _status(plain, recording_id):
    with app.test_client() as client:
        response = client.get(f'/api/v1/recordings/{recording_id}/status',
                              headers={'Authorization': f'Bearer {plain}'})
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    return response.get_json()


def test_a_waiting_recording(world):
    uid, plain = world
    rid = _recording(uid, 'QUEUED')
    _job(uid, rid, 'queued')
    body = _status(plain, rid)
    assert body['status'] == 'QUEUED' and body['stage'] == 'transcription'
    assert body['queue_position'] >= 1
    assert body['processing_stage'] == 'queued'
    assert body['progress'] is None and body['progress_kind'] is None
    assert body['job_started_at'] is None
    assert body['cancel_requested'] is False


def test_a_chunked_transcription_reports_chunks(world):
    uid, plain = world
    rid = _recording(uid, 'PROCESSING')
    _job(uid, rid, 'processing', started_at=datetime(2026, 11, 15, 9, 30, 5),
         progress_done=3, progress_total=8, progress_kind='chunks')
    body = _status(plain, rid)
    assert body['processing_stage'] == 'transcribing'
    assert body['progress'] == {'done': 3, 'total': 8}
    assert body['progress_kind'] == 'chunks'
    assert body['job_started_at'] == '2026-11-15T09:30:05Z'
    assert body['queue_position'] is None


def test_a_measured_fraction_and_the_service_stage(world):
    uid, plain = world
    rid = _recording(uid, 'PROCESSING')
    _job(uid, rid, 'processing', started_at=datetime.utcnow(), progress_done=42, progress_total=100,
         progress_kind='fraction', stage_detail='aligning', cancel_requested_at=datetime.utcnow())
    body = _status(plain, rid)
    assert body['progress'] == {'fraction': 0.42}
    assert body['progress_kind'] == 'fraction'
    assert body['stage_detail'] == 'aligning'
    assert body['cancel_requested'] is True


def test_a_summary_has_a_stage_and_no_number(world):
    uid, plain = world
    rid = _recording(uid, 'SUMMARIZING')
    _job(uid, rid, 'processing', job_type='summarize', started_at=datetime.utcnow())
    body = _status(plain, rid)
    assert body['stage'] == 'summary'
    assert body['processing_stage'] == 'summarizing'
    assert body['progress'] is None and body['progress_kind'] is None


def test_the_summary_step_inside_a_transcription_job(world):
    uid, plain = world
    rid = _recording(uid, 'SUMMARIZING')
    _job(uid, rid, 'processing', started_at=datetime.utcnow(), stage='summarizing')
    body = _status(plain, rid)
    assert body['stage'] == 'transcription'          # the queue of the job, as before
    assert body['processing_stage'] == 'summarizing'  # the step it has reached


def test_a_recording_without_a_job_and_a_translation_beside_it(world):
    uid, plain = world
    rid = _recording(uid, 'COMPLETED')
    # A translation runs beside the recording and is not its stage.
    _job(uid, rid, 'processing', job_type='translate_transcription', started_at=datetime.utcnow(),
         progress_done=1, progress_total=3)
    body = _status(plain, rid)
    assert body['status'] == 'COMPLETED'
    for key in ('stage', 'processing_stage', 'stage_detail', 'progress', 'progress_kind', 'job_started_at',
                'queue_position'):
        assert body[key] is None, key
    assert body['cancel_requested'] is False
    assert set(body) >= {'id', 'status', 'queue_position', 'stage', 'error_message', 'completed_at'}


def _old_route_values(rid):
    """The fields that depend on the job, computed the way the route did
    before #728: three separate lookups."""
    from src.services.job_queue import job_queue
    from src.utils.dates import utc_iso
    with app.app_context():
        job = job_queue.get_active_job(rid)
        return {
            'queue_position': job_queue.get_position_in_queue(rid),
            'stage': job_queue.get_stage(rid),
            'processing_stage': job.job_stage() if job else None,
            'stage_detail': job.stage_detail if job and job.status == 'processing' else None,
            'progress': job.progress() if job else None,
            'progress_kind': job.progress_kind_or_default() if job else None,
            'job_started_at': utc_iso(job.started_at) if job else None,
            'cancel_requested': bool(job and job.cancel_requested_at is not None),
        }


def test_one_job_read_gives_the_same_fields_as_the_three_lookups(world, monkeypatch):
    """The route reads the active jobs in one query and derives the rest (#728);
    every field keeps the value the three separate lookups gave."""
    from src.services.job_queue import job_queue
    uid, plain = world
    with app.app_context():
        name = f"v1o_{secrets.token_hex(4)}"
        other = User(username=name, email=f"{name}@local.test", password='x')
        db.session.add(other)
        db.session.commit()
        other_id = other.id
    try:
        with app.app_context():
            # Another user's job waits ahead, so a position of 2 is visible.
            ahead = _recording(other_id, 'QUEUED')
            _job(other_id, ahead, 'queued')
            cases = {}
            cases['waiting'] = _recording(uid, 'QUEUED')
            _job(uid, cases['waiting'], 'queued')
            cases['waiting_summary'] = _recording(uid, 'COMPLETED')
            _job(uid, cases['waiting_summary'], 'queued', job_type='summarize')
            cases['running'] = _recording(uid, 'PROCESSING')
            _job(uid, cases['running'], 'processing', started_at=datetime(2026, 11, 15, 9, 30, 5),
                 progress_done=2, progress_total=5, progress_kind='chunks', stage_detail='aligning',
                 cancel_requested_at=datetime(2026, 11, 15, 9, 31))
            # A transcription queues its summary while it still runs.
            cases['summary_behind_transcription'] = _recording(uid, 'PROCESSING')
            _job(uid, cases['summary_behind_transcription'], 'processing', started_at=datetime.utcnow())
            _job(uid, cases['summary_behind_transcription'], 'queued', job_type='summarize')
            # An older job still waits while a newer one of another type runs.
            cases['waiting_behind_a_newer_job'] = _recording(uid, 'PROCESSING')
            _job(uid, cases['waiting_behind_a_newer_job'], 'queued', job_type='summarize')
            _job(uid, cases['waiting_behind_a_newer_job'], 'processing', started_at=datetime.utcnow())
            cases['translation_only'] = _recording(uid, 'COMPLETED')
            _job(uid, cases['translation_only'], 'processing', job_type='translate_transcription',
                 started_at=datetime.utcnow())
            cases['no_job'] = _recording(uid, 'FAILED')

        expected = {name: _old_route_values(rid) for name, rid in cases.items()}
        # At least the other user's job waits ahead. Jobs that other tests
        # left queued in the shared database (a retry waits out its delay,
        # #756) can wait ahead as well, so only a position above 1 is required.
        assert expected['waiting']['queue_position'] >= 2
        assert expected['running']['progress'] == {'done': 2, 'total': 5}
        assert expected['summary_behind_transcription']['stage'] == 'summary'

        assert expected['waiting_behind_a_newer_job']['queue_position'] is not None
        assert expected['waiting_behind_a_newer_job']['stage'] == 'transcription'

        reads = []
        real_active = job_queue.get_active_jobs
        monkeypatch.setattr(job_queue, 'get_active_jobs', lambda rid: reads.append(rid) or real_active(rid))
        for helper in ('get_stage', 'get_position_in_queue', 'get_active_job'):
            monkeypatch.setattr(job_queue, helper, lambda *a, _h=helper: pytest.fail(f'{_h} called'))

        for name, rid in cases.items():
            reads.clear()
            body = _status(plain, rid)
            assert {key: body[key] for key in expected[name]} == expected[name], name
            assert reads == [rid], name
    finally:
        with app.app_context():
            ProcessingJob.query.filter_by(user_id=other_id).delete(synchronize_session=False)
            Recording.query.filter_by(user_id=other_id).delete(synchronize_session=False)
            db.session.delete(db.session.get(User, other_id))
            db.session.commit()
