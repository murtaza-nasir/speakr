"""Helpers of the admin Jobs tab tests (tests/test_admin_jobs*.py, tests/test_job_actions_paths.py).

SHARED-DB: every row a test makes is listed in MADE and removed after the
test; jobs that other files left waiting are ended first, so a worker of
another file's test does not claim them and the counts stay the test's own.
"""

import os
import sys
import uuid
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import Group, GroupMembership, ProcessingJob, Recording, User  # noqa: E402
from src.services.job_queue import job_queue  # noqa: E402

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True

MADE = {'users': [], 'recordings': [], 'jobs': [], 'groups': []}


def drop_made_rows():
    db.session.rollback()
    for jid in MADE['jobs']:
        row = db.session.get(ProcessingJob, jid)
        if row is not None:
            db.session.delete(row)
    db.session.commit()
    for rid in MADE['recordings']:
        ProcessingJob.query.filter_by(recording_id=rid).delete()
        row = db.session.get(Recording, rid)
        if row is not None:
            db.session.delete(row)
    db.session.commit()
    for gid in MADE['groups']:
        GroupMembership.query.filter_by(group_id=gid).delete()
        row = db.session.get(Group, gid)
        if row is not None:
            db.session.delete(row)
    db.session.commit()
    for uid in MADE['users']:
        ProcessingJob.query.filter_by(user_id=uid).delete()
        row = db.session.get(User, uid)
        if row is not None:
            db.session.delete(row)
    db.session.commit()
    for ids in MADE.values():
        ids.clear()


@pytest.fixture(autouse=True)
def jobs_world():
    job_queue.init_app(app)
    with app.app_context():
        # Jobs other files left waiting or running are ended (as test_job_cancel.py does).
        ProcessingJob.query.filter(ProcessingJob.status.in_(('queued', 'processing'))).update(
            {'status': 'completed', 'completed_at': datetime(2020, 1, 1)}, synchronize_session=False)
        db.session.commit()
        try:
            yield
        finally:
            drop_made_rows()


def user(admin=False, prefix='aj'):
    suffix = uuid.uuid4().hex[:8]
    row = User(username=f'{prefix}_{suffix}', email=f'{prefix}_{suffix}@local.test', password='x', is_admin=admin)
    db.session.add(row)
    db.session.commit()
    MADE['users'].append(row.id)
    return row


def group_admin():
    """A user who administers a group: a team admin, not a full admin."""
    member = user(prefix='ga')
    group = Group(name=f'aj group {uuid.uuid4().hex[:8]}')
    db.session.add(group)
    db.session.commit()
    MADE['groups'].append(group.id)
    db.session.add(GroupMembership(group_id=group.id, user_id=member.id, role='admin'))
    db.session.commit()
    return member


def recording(owner, status='QUEUED', **fields):
    fields.setdefault('title', 'Board meeting')
    fields.setdefault('original_filename', 'board.wav')
    row = Recording(user_id=owner.id, audio_path='local://aj.wav', status=status, **fields)
    db.session.add(row)
    db.session.commit()
    MADE['recordings'].append(row.id)
    return row


def job(rec, job_type='transcribe', status='queued', **fields):
    row = ProcessingJob(user_id=rec.user_id, recording_id=rec.id, job_type=job_type, status=status, **fields)
    if status == 'processing' and 'started_at' not in fields:
        row.started_at = datetime.utcnow()
    if status in ('completed', 'failed') and 'completed_at' not in fields:
        row.completed_at = datetime.utcnow()
    db.session.add(row)
    db.session.commit()
    MADE['jobs'].append(row.id)
    return row.id


def ago(**delta):
    return datetime.utcnow() - timedelta(**delta)


def client(person=None):
    """A test client signed in as person (None: not signed in)."""
    from flask import g, has_app_context
    if has_app_context():
        g.pop('_login_user', None)
    test_client = app.test_client()
    if person is not None:
        with test_client.session_transaction() as session:
            session['_user_id'] = str(person.id)
            session['_fresh'] = True
    return test_client


def fresh(job_id):
    db.session.expire_all()
    return db.session.get(ProcessingJob, job_id)
