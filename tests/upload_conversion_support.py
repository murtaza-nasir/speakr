"""Convert-job fixtures and helpers for the upload conversion tests.

Moved verbatim out of tests/test_upload_conversion_job.py so importing tests
no longer depend on that test module. The app.config line mirrors the source
module: tests that imported the helpers from there got CSRF disabled at
import time.
"""
import io
import uuid

import pytest

from src.app import app
from src.database import db
from src.models import ProcessingJob, Recording, User
from src.services.job_queue import CONVERT_JOBS, job_queue
from src.services.storage import get_storage_service

app.config["WTF_CSRF_ENABLED"] = False
@pytest.fixture
def user():
    job_queue.init_app(app)
    with app.app_context():
        stale = ProcessingJob.query.filter(ProcessingJob.status == 'queued').all()
        for job in stale:
            job.status = 'completed'
        db.session.commit()
        s = uuid.uuid4().hex[:8]
        u = User(username=f"conv_{s}", email=f"conv_{s}@local.test", password="x")
        db.session.add(u)
        db.session.commit()
        uid = u.id
    yield uid
    with app.app_context():
        storage = get_storage_service()
        for rec in Recording.query.filter_by(user_id=uid).all():
            storage.delete(rec.audio_path)
        ProcessingJob.query.filter_by(user_id=uid).delete(synchronize_session=False)
        Recording.query.filter_by(user_id=uid).delete(synchronize_session=False)
        db.session.delete(db.session.get(User, uid))
        db.session.commit()


def _upload(uid, payload, filename):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    return client.post("/upload", data={"file": (io.BytesIO(payload), filename)},
                       content_type="multipart/form-data")


def _jobs(rid):
    return [(j.job_type, j.status) for j in ProcessingJob.query.filter_by(recording_id=rid).order_by(ProcessingJob.id)]


def _local_path(locator):
    storage = get_storage_service()
    with storage.materialize(locator) as materialized:
        return materialized.local_path


def _run_convert_job():
    job = job_queue._claim_next_job(CONVERT_JOBS, 'convert')
    assert job is not None
    job_queue._process_job(job)
    db.session.expire_all()
    return db.session.get(ProcessingJob, job.id)
