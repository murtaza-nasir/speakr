"""Regression tests for Recording.error_message persistence.

Three sites in src/tasks/processing.py used to write to a non-existent
``recording.error_msg`` attribute (model defines ``error_message``).
SQLAlchemy declarative doesn't reject unmapped attribute writes, so the
value was set on the Python instance and silently never persisted; the
UI showed FAILED with no detail across every code path that surfaced an
ffmpeg or budget error.

These tests pin the column name across the three call sites by
exercising the actual write-and-commit pattern through the model.
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import User, Recording


def _make_user(prefix):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{prefix[:11]}_{suffix}",
        email=f"{prefix}_{suffix}@local.test",
        password='placeholder-bcrypt-hash',
    )
    db.session.add(user)
    db.session.commit()
    return user


def _make_recording(user_id):
    recording = Recording(
        user_id=user_id,
        title='err-persist',
        audio_path='/tmp/nonexistent.mp3',
        status='PENDING',
    )
    db.session.add(recording)
    db.session.commit()
    return recording


def test_recording_error_message_persists_when_set():
    """Smoke test for the column itself. If the rename was incomplete
    or someone re-introduces the error_msg typo, the round-trip after
    commit will read back None instead of the assigned text."""
    with app.app_context():
        user = _make_user('err_smoke')
        recording = _make_recording(user.id)
        rec_id = recording.id
        user_id = user.id
        recording.status = 'FAILED'
        recording.error_message = 'budget exceeded for the month'
        db.session.commit()

        # Drop the cached instance and read back via fresh query so we
        # observe what actually landed in the row, not the instance state.
        db.session.expire_all()
        refetched = Recording.query.filter_by(id=rec_id).first()
        assert refetched.status == 'FAILED'
        assert refetched.error_message == 'budget exceeded for the month'

        db.session.delete(refetched)
        db.session.delete(db.session.get(User, user_id))
        db.session.commit()


def test_a_failed_summary_after_the_transcript_stores_its_error():
    """The one direct write of error_message in src/tasks/processing.py; the
    other failures go through mark_failed (test_cov_processing.py checks
    test_summary_error_path_sets_failed)."""
    from unittest.mock import patch
    import pytest
    import src.tasks.processing as proc
    from src.services.error_classification import SummaryStepFailed
    with app.app_context():
        user = _make_user('err_after')
        recording = _make_recording(user.id)
        recording.transcription = 'word ' * 50
        recording.status = 'SUMMARIZING'
        db.session.commit()
        recording_id = recording.id
        with patch.object(proc.llm_config, 'is_configured', return_value=True), \
                patch.object(proc, 'call_llm_completion', side_effect=RuntimeError('LLM boom')):
            with pytest.raises(SummaryStepFailed):
                proc.generate_summary_only_task(app.app_context(), recording_id, after_transcription=True)
        db.session.expire_all()
        assert db.session.get(Recording, recording_id).error_message == '[Summary generation failed: LLM boom]'
