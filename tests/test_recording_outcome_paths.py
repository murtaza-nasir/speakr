"""The main failure and completion paths end a recording the same way.

Every path sets COMPLETED or FAILED through src/services/recording_outcome.py:
a failure always stores a cleaned error message (paths under the storage
roots redacted, whitespace collapsed, at most 500 characters) and keeps
completed_at, and a completion stores completed_at. The paths driven here:
the job queue's final failure of a transcription and of a summary, the
summary after a transcript that fails (COMPLETED), the end of processing
(finish_processing), a failed stitch, a failed merge, a cancel, the manual
reset and a reprocess that could not be queued.
"""
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import g
from flask.testing import FlaskClient

from src.app import app
from src.database import db
from src.models import ProcessingJob, Recording, User
from src.services.job_queue import MAX_RETRIES, job_queue
from src.services.recording_outcome import (GENERIC_FAILURE_MESSAGE, mark_completed, mark_failed,
                                            restore_status)
from src.utils.error_formatting import ERROR_MESSAGE_MAX_CHARS

app.config["WTF_CSRF_ENABLED"] = False

RAW = "ffmpeg could not read /data/uploads/7/secret-name.mp3\n\n  Traceback:\n   line 1"
CLEAN = "ffmpeg could not read /data/uploads/<path> Traceback: line 1"
EARLIER = datetime(2025, 1, 2, 3, 4, 5)


@pytest.fixture(autouse=True)
def _bind_queue():
    job_queue.init_app(app)
    yield


@pytest.fixture
def made():
    with app.app_context():
        ids = {'users': [], 'recordings': []}
        yield ids
        db.session.rollback()
        for rid in ids['recordings']:
            ProcessingJob.query.filter_by(recording_id=rid).delete()
            Recording.query.filter_by(id=rid).delete()
        for uid in ids['users']:
            User.query.filter_by(id=uid).delete()
        db.session.commit()


_n = {'n': 0}


def _user(made):
    _n['n'] += 1
    stamp = f"{os.getpid()}_{_n['n']}_{datetime.utcnow().timestamp()}"
    user = User(username=f"ro_{_n['n']}_{os.getpid()}"[:20], email=f"ro_{stamp}@example.com")
    db.session.add(user)
    db.session.commit()
    made['users'].append(user.id)
    return user


def _recording(made, user, status='PROCESSING', transcription=None, completed_at=EARLIER):
    rec = Recording(user_id=user.id, title="Outcome", audio_path="/tmp/ro.mp3", status=status,
                    transcription=transcription, completed_at=completed_at)
    db.session.add(rec)
    db.session.commit()
    made['recordings'].append(rec.id)
    return rec


def _fresh(rec_id):
    db.session.expire_all()
    return db.session.get(Recording, rec_id)


def _assert_failed(rec, message):
    assert rec.status == 'FAILED'
    assert rec.error_message == message
    assert rec.completed_at == EARLIER


def _assert_completed(rec, since):
    assert rec.status == 'COMPLETED'
    assert rec.completed_at is not None and rec.completed_at >= since


# ------------------------------------------------------------------ the owner


def test_mark_failed_cleans_the_message_and_keeps_completed_at():
    rec = SimpleNamespace(status='PROCESSING', error_message=None, completed_at=EARLIER)
    assert mark_failed(rec, RuntimeError(RAW)) == CLEAN
    _assert_failed(rec, CLEAN)


def test_mark_failed_caps_the_message():
    rec = SimpleNamespace(status='PROCESSING', error_message=None, completed_at=EARLIER)
    mark_failed(rec, "x" * 5000)
    assert len(rec.error_message) == ERROR_MESSAGE_MAX_CHARS


@pytest.mark.parametrize("error", [None, "", "   "])
def test_mark_failed_always_stores_a_message(error):
    rec = SimpleNamespace(status='PROCESSING', error_message=None, completed_at=EARLIER)
    mark_failed(rec, error)
    _assert_failed(rec, GENERIC_FAILURE_MESSAGE)


def test_mark_completed_stores_completed_at():
    rec = SimpleNamespace(status='SUMMARIZING', error_message="kept", completed_at=None)
    since = datetime.utcnow()
    mark_completed(rec)
    _assert_completed(rec, since)
    assert rec.error_message == "kept"
    at = datetime(2026, 1, 1)
    mark_completed(rec, at)
    assert rec.completed_at == at


def test_restore_status_puts_back_a_settled_status_only():
    rec = SimpleNamespace(status='QUEUED', error_message="old", completed_at=EARLIER)
    restore_status(rec, 'FAILED')
    assert (rec.status, rec.error_message, rec.completed_at) == ('FAILED', "old", EARLIER)
    with pytest.raises(ValueError):
        restore_status(rec, 'PROCESSING')


# ------------------------------------------------------- the job queue


def _final_attempt(made, job_type, params=None, status='PROCESSING', transcription=None):
    user = _user(made)
    rec = _recording(made, user, status=status, transcription=transcription)
    jid = job_queue.enqueue(user.id, rec.id, job_type, params=params)
    from sqlalchemy import update
    db.session.execute(update(ProcessingJob).where(ProcessingJob.id == jid)
                       .values(status='processing', started_at=datetime.utcnow(),
                               retry_count=MAX_RETRIES - 1))
    db.session.commit()
    job = db.session.get(ProcessingJob, jid)
    db.session.refresh(job)
    return rec.id, job


@pytest.mark.parametrize("job_type,runner", [("transcribe", "_run_audio_job"),
                                             ("summarize", "_run_summarization")])
def test_a_final_job_failure_stores_the_cleaned_message(made, job_type, runner):
    rid, job = _final_attempt(made, job_type)
    with patch.object(job_queue, runner, side_effect=RuntimeError(RAW)), \
            patch.object(job_queue, '_emit_failure_webhook'), \
            patch.object(job_queue, '_emit_failure_email'):
        job_queue._process_job(job)
    _assert_failed(_fresh(rid), CLEAN)


def test_a_failed_summary_after_the_transcript_completes_the_recording(made):
    rid, job = _final_attempt(made, "summarize", params={'after_transcription': True},
                              status='SUMMARIZING', transcription="Hello there, this is the transcript.")
    since = datetime.utcnow() - timedelta(seconds=1)
    with patch.object(job_queue, '_run_summarization', side_effect=RuntimeError(RAW)), \
            patch.object(job_queue, '_emit_failure_webhook'), \
            patch.object(job_queue, '_emit_failure_email'), \
            patch("src.tasks.processing.apply_team_tag_auto_shares"):
        job_queue._process_job(job)
    rec = _fresh(rid)
    _assert_completed(rec, since)
    assert rec.error_message == CLEAN


def test_finish_processing_completes_with_completed_at(made):
    from src.tasks.processing import finish_processing
    user = _user(made)
    rec = _recording(made, user, status='SUMMARIZING', transcription="Hello there, this is the transcript.")
    since = datetime.utcnow() - timedelta(seconds=1)
    with patch("src.tasks.processing.apply_team_tag_auto_shares"):
        finish_processing(rec.id, extract_events=False)
    _assert_completed(_fresh(rec.id), since)


def test_a_failed_stitch_stores_its_error(made):
    from src.services.recording_stitch import StitchError
    user = _user(made)
    rec = _recording(made, user, status='STITCHING')
    job = SimpleNamespace(id=0, recording_id=rec.id)
    with patch("src.services.recording_stitch.stitch_recording_session", side_effect=StitchError(RAW)):
        with pytest.raises(StitchError):
            job_queue._run_stitch(job, rec, {'session_id': 'no-such-session'})
    _assert_failed(_fresh(rec.id), CLEAN)


def test_a_failed_merge_stores_the_cleaned_error(made):
    from src.services.recording_merge import MergeError
    user = _user(made)
    rec = _recording(made, user, status='QUEUED')
    with patch("src.services.recording_merge.run_merge_job", side_effect=MergeError(RAW)):
        with pytest.raises(MergeError):
            job_queue._run_merge(SimpleNamespace(id=0), rec, {})
    _assert_failed(_fresh(rec.id), CLEAN)


# ------------------------------------------------------------------ cancel


def test_a_canceled_first_transcription_fails_as_canceled(made):
    from src.services.job_cancel import CANCELED_MESSAGE, settle_recording
    user = _user(made)
    rec = _recording(made, user, status='PROCESSING')
    job = SimpleNamespace(job_type='transcribe', restore_state=None, params=None)
    assert settle_recording(rec, job, ran=True) == 'canceled'
    db.session.commit()
    _assert_failed(_fresh(rec.id), CANCELED_MESSAGE)


def test_a_canceled_summary_of_a_transcribed_recording_completes_it(made):
    from src.services.job_cancel import settle_recording
    user = _user(made)
    rec = _recording(made, user, status='SUMMARIZING', transcription="Hello there, this is the transcript.")
    since = datetime.utcnow() - timedelta(seconds=1)
    job = SimpleNamespace(job_type='reprocess_summary', restore_state=None, params=None)
    assert settle_recording(rec, job, ran=False) == 'kept'
    db.session.commit()
    _assert_completed(_fresh(rec.id), since)


# ------------------------------------------------------ routes and services


class _Client(FlaskClient):
    def open(self, *args, **kwargs):
        g.pop('_login_user', None)
        return super().open(*args, **kwargs)


def test_the_manual_reset_fails_with_its_message(made):
    user = _user(made)
    rec = _recording(made, user, status='PROCESSING')
    client = _Client(app, app.response_class)
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    resp = client.post(f"/recording/{rec.id}/reset_status")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    _assert_failed(_fresh(rec.id), "Manually reset from stuck or failed state.")


def test_a_reprocess_that_cannot_be_queued_fails_with_the_cleaned_error(made):
    from src.services.reprocessing import ReprocessError, queue_transcription_reprocess
    user = _user(made)
    rec = _recording(made, user, status='COMPLETED', transcription="Hello there, this is the transcript.")
    with app.test_request_context(), \
            patch("src.services.job_queue.job_queue.enqueue", side_effect=RuntimeError(RAW)), \
            patch("src.services.storage.get_storage_service"):
        with pytest.raises(ReprocessError):
            queue_transcription_reprocess(rec, user)
    _assert_failed(_fresh(rec.id), "Could not queue reprocessing: " + CLEAN)
