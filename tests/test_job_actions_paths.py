"""The owner's routes and the admin routes give the same outcome for retry,
cancel and delete, on a job in every state.

The owner acts on a job of their own through /api/recordings/jobs; a full
administrator acts on the same kind of job of another account through
/admin/jobs. Both go through src/services/job_actions.py, so the status, the
error code and what is left in the database must match.

SHARED-DB: see tests/admin_jobs_support.py.
"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from tests.admin_jobs_support import (  # noqa: F401  (jobs_world is an autouse fixture)
    ago, client, db, fresh, job, jobs_world, recording, user,
)
from src.models import ProcessingJob, Recording

# name -> (recording status, job fields, an older job of the same type that blocks a retry)
STATES = {
    'waiting': ('QUEUED', {'status': 'queued'}, False),
    'retrying': ('QUEUED', {'status': 'queued', 'retry_count': 1,
                            'retry_after_at': datetime.utcnow() + timedelta(minutes=5)}, False),
    'running': ('PROCESSING', {'status': 'processing'}, False),
    'canceling': ('PROCESSING', {'status': 'processing', 'cancel_requested_at': ago(seconds=10)}, False),
    'completed': ('COMPLETED', {'status': 'completed'}, False),
    'failed': ('FAILED', {'status': 'failed', 'error_message': 'boom'}, False),
    'failed_new_upload': ('FAILED', {'status': 'failed', 'error_message': 'bad file', 'is_new_upload': True}, False),
    'failed_blocked': ('FAILED', {'status': 'failed', 'error_message': 'boom'}, True),
    'stitch_waiting': ('STITCHING', {'status': 'queued', 'job_type': 'stitch'}, False),
}


def _make(owner, state):
    rec_status, fields, blocked = STATES[state]
    rec = recording(owner, status=rec_status)
    fields = dict(fields)
    job_type = fields.pop('job_type', 'transcribe')
    if blocked:
        job(rec, job_type=job_type, status='queued')
    return rec.id, job(rec, job_type=job_type, **fields)


def _outcome(response, job_id, recording_id):
    body = response.get_json() or {}
    db.session.expire_all()
    row = db.session.get(ProcessingJob, job_id)
    return {
        'status': response.status_code,
        'code': body.get('code') if response.status_code >= 400 else 'ok',
        'job': None if row is None else (row.status, row.retry_count, row.retry_after_at is None,
                                         row.cancel_requested_at is not None),
        'recording': db.session.get(Recording, recording_id) is not None,
    }


ACTIONS = {
    # action -> (owner request, admin request)
    'retry': (lambda c, j: c.post(f'/api/recordings/jobs/{j}/retry'),
              lambda c, j: c.post(f'/admin/jobs/{j}/retry', json={})),
    'delete': (lambda c, j: c.delete(f'/api/recordings/jobs/{j}'),
               lambda c, j: c.delete(f'/admin/jobs/{j}')),
}


@pytest.mark.parametrize('state', sorted(STATES))
@pytest.mark.parametrize('action', sorted(ACTIONS))
def test_the_owner_and_an_administrator_get_the_same_outcome(state, action):
    owner, other, admin = user(prefix='own'), user(prefix='oth'), user(admin=True)
    own_rec, own_job = _make(owner, state)
    other_rec, other_job = _make(other, state)
    owner_request, admin_request = ACTIONS[action]
    with patch('src.services.job_actions.get_storage_service', return_value=MagicMock()):
        mine = _outcome(owner_request(client(owner), own_job), own_job, own_rec)
        theirs = _outcome(admin_request(client(admin), other_job), other_job, other_rec)
    assert mine == theirs, (state, action)


@pytest.mark.parametrize('state', sorted(STATES))
def test_cancel_by_the_owner_and_by_an_administrator_match(state):
    """The owner cancels with DELETE; the tab has its own cancel route, which
    for an ended job refuses where DELETE would delete."""
    owner, other, admin = user(prefix='own'), user(prefix='oth'), user(admin=True)
    own_rec, own_job = _make(owner, state)
    other_rec, other_job = _make(other, state)
    active = STATES[state][1]['status'] in ('queued', 'processing')
    mine = _outcome(client(owner).delete(f'/api/recordings/jobs/{own_job}'), own_job, own_rec)
    theirs = _outcome(client(admin).post(f'/admin/jobs/{other_job}/cancel', json={}), other_job, other_rec)
    if active:
        assert mine == theirs, state
    else:
        assert theirs['status'] == 409 and theirs['code'] == 'job_already_finished'
        assert fresh(other_job) is not None


def test_a_stranger_is_refused_on_both_paths_and_nothing_changes():
    owner, stranger = user(prefix='own'), user(prefix='str')
    rec_id, failed = _make(owner, 'failed')
    for response in (client(stranger).post(f'/api/recordings/jobs/{failed}/retry'),
                     client(stranger).delete(f'/api/recordings/jobs/{failed}')):
        assert response.status_code == 403 and response.get_json()['code'] == 'access_denied'
    assert client(stranger).post(f'/admin/jobs/{failed}/retry', json={}).status_code == 403
    assert fresh(failed).status == 'failed'
    assert client(owner).post('/api/recordings/jobs/987654321/retry').status_code == 404


def test_the_owner_routes_answer_as_before():
    owner = user(prefix='own')
    _, failed = _make(owner, 'failed')
    assert client(owner).post(f'/api/recordings/jobs/{failed}/retry').get_json() == {
        'success': True, 'message': 'Job queued for retry'}
    _, waiting = _make(owner, 'waiting')
    assert client(owner).delete(f'/api/recordings/jobs/{waiting}').get_json() == {
        'success': True, 'canceled': True, 'cancel_requested': False, 'message': 'Job canceled'}
    _, running = _make(owner, 'running')
    response = client(owner).delete(f'/api/recordings/jobs/{running}')
    assert response.status_code == 202 and response.get_json() == {
        'success': True, 'canceled': False, 'cancel_requested': True, 'message': 'The job is being canceled'}
    _, done = _make(owner, 'completed')
    assert client(owner).delete(f'/api/recordings/jobs/{done}').get_json() == {'success': True, 'message': 'Job deleted'}
    _make(owner, 'completed')
    _make(owner, 'failed')
    assert client(owner).post('/api/recordings/jobs/clear-completed').get_json() == {'success': True, 'deleted': 1}
    assert client(owner).post('/api/recordings/jobs/clear-failed').get_json() == {'success': True, 'deleted': 1}
