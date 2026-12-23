"""A job asks again right before it stores its result whether the user who
started it may still change the recording (job_control.check_access).

A person with an edit share starts a job; while it waits for the service or
the language model the share ends, or loses its edit right. The result is
dropped, the recording is as it was before the request, and nobody is told of
a failure. While the share lasts, the same job stores its result.

SHARED-DB: the rows are those of tests/test_job_cancel.py's helpers, which
remove them.
"""
import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import text

import src.tasks.processing as proc
from src.app import db
from src.models import Event, InternalShare, ProcessingJob, Recording
from src.services import job_cancel, transcription_translation
from src.services.job_queue import FairJobQueue, job_queue
from tests.test_job_cancel import (SUMMARY, TRANSCRIPT, _assert_no_notice, _claim, _completed_recording,  # noqa: F401
                                   _Connector, _exists, _fresh, _queue_app, _run_transcription, _user, notices)

HOW = pytest.mark.parametrize("how", ["ended", "lowered", "kept"])
NEW = "Text of the new run, long enough to be kept."


@pytest.fixture(autouse=True)
def _sharing_on(monkeypatch):
    monkeypatch.setattr("src.app.ENABLE_INTERNAL_SHARING", True)


@pytest.fixture
def shared():
    """(recording, editor): a completed recording of someone else that the editor may edit."""
    recording, editor = _completed_recording(), _user()
    db.session.add(InternalShare(recording_id=recording.id, owner_id=recording.user_id,
                                 shared_with_user_id=editor.id, can_edit=True))
    db.session.commit()
    yield recording, editor
    db.session.rollback()
    InternalShare.query.filter_by(shared_with_user_id=editor.id).delete()
    db.session.commit()


def _end(recording_id, how):
    """The owner ends the share, or its edit right, on a connection of its own."""
    statement = {"ended": "DELETE FROM internal_share WHERE recording_id = :id",
                 "lowered": "UPDATE internal_share SET can_edit = :no WHERE recording_id = :id"}.get(how)
    if statement:
        with db.engine.begin() as conn:
            conn.execute(text(statement), {"id": recording_id, **({"no": False} if how == "lowered" else {})})


def _start(recording, editor, job_type, kind=None, **params):
    """Queue and claim a job of the editor; with kind, the request cleared that part first."""
    state = job_cancel.snapshot_for_reprocess(recording, kind) if kind else None
    if kind:
        recording.summary = None
        if kind == "transcription":
            recording.transcription = None
        Event.query.filter_by(recording_id=recording.id).delete()
        db.session.commit()
    job_id = job_queue.enqueue(user_id=editor.id, recording_id=recording.id, job_type=job_type,
                               params={"user_id": editor.id, **params}, restore_state=state)
    queue = "transcription" if job_type == "reprocess_transcription" else "summary"
    return job_id, _claim(job_id, [job_type], queue=queue)


def _reply(content):
    reply = MagicMock()
    reply.choices[0].message.content = content
    reply.choices[0].finish_reason = "stop"
    return reply


def _content(recording_id):
    r = _fresh(Recording, recording_id)
    return (r.status, r.transcription, r.summary, r.title,
            [e.title for e in Event.query.filter_by(recording_id=recording_id)])


BEFORE = ("COMPLETED", TRANSCRIPT, SUMMARY, "Launch sync", ["Launch review"])


@HOW
def test_a_new_summary(shared, notices, how):  # noqa: F811
    recording, editor = shared
    job_id, claimed = _start(recording, editor, "reprocess_summary", "summary")

    def llm(**kwargs):
        _end(recording.id, how)
        return _reply(NEW)

    rid = recording.id
    with patch.object(proc.llm_config, "is_configured", return_value=True), \
            patch.object(proc, "call_llm_completion", side_effect=llm):
        job_queue._process_job(claimed)
    if how == "kept":
        assert _content(rid)[2] == NEW and _exists(job_id)[0] == "completed"
        return
    assert _content(rid) == BEFORE and _exists(job_id) is None
    _assert_no_notice(notices)


@HOW
def test_the_failure_of_a_new_summary(shared, notices, how):  # noqa: F811
    recording, editor = shared
    job_id, claimed = _start(recording, editor, "reprocess_summary", "summary")

    def llm(**kwargs):
        _end(recording.id, how)
        raise RuntimeError("invalid_api_key")

    rid = recording.id
    with patch.object(proc.llm_config, "is_configured", return_value=True), \
            patch.object(proc, "call_llm_completion", side_effect=llm):
        job_queue._process_job(claimed)
    if how == "kept":
        assert _content(rid)[2] not in (None, SUMMARY)
        return
    assert _content(rid) == BEFORE and _exists(job_id) is None
    _assert_no_notice(notices)


@HOW
def test_the_events_after_a_follow_up_summary(shared, how):
    """This summary follows an edit and has no copy of the old state: the
    earlier events come back when the access ends during their extraction."""
    recording, editor = shared
    recording.owner.extract_events = True
    db.session.commit()
    rid = recording.id
    job_id, claimed = _start(recording, editor, "summarize")

    def llm(**kwargs):
        if kwargs.get("operation_type") == "event_extraction":
            _end(rid, how)
            return _reply(json.dumps({"events": [{"title": "New event", "start_datetime": "2026-12-05T10:00:00"}]}))
        return _reply(NEW)

    with patch.object(proc.llm_config, "is_configured", return_value=True), \
            patch.object(proc, "call_llm_completion", side_effect=llm) as called:
        job_queue._process_job(claimed)
    assert called.call_count == 2, [c.kwargs.get("operation_type") for c in called.call_args_list]
    status, _, summary, _, events = _content(rid)
    # The summary was stored while the editor could edit
    assert (status, summary) == ("COMPLETED", NEW)
    assert events == (["New event"] if how == "kept" else ["Launch review"])


@HOW
def test_a_new_transcription(shared, notices, tmp_path, how):  # noqa: F811
    recording, editor = shared
    rid = recording.id
    job_id, claimed = _start(recording, editor, "reprocess_transcription", "transcription")
    connector = _Connector(on_call=lambda n: _end(rid, how))
    ran = _run_transcription(claimed, connector, tmp_path)
    assert connector.calls == 1
    if how == "kept":
        assert ran.title.called and _content(rid)[1] not in (None, TRANSCRIPT)
        return
    assert not ran.title.called
    assert _content(rid) == BEFORE and _exists(job_id) is None
    _assert_no_notice(notices)


@HOW
def test_a_translation(shared, notices, monkeypatch, how):  # noqa: F811
    recording, editor = shared
    rid = recording.id
    recording.transcription = json.dumps([{"speaker": "A", "sentence": "We agreed.", "start_time": 0, "end_time": 1}])
    db.session.commit()
    job_id, claimed = _start(recording, editor, "translate_transcription", target_language="Italian")

    def llm(messages, user_id):
        _end(rid, how)
        content = messages[-1]["content"]
        payload = json.loads(content[content.find("{"):content.rfind("}") + 1])
        return json.dumps({k: v + " [it]" for k, v in payload.items()})

    monkeypatch.setattr(transcription_translation, "_call_llm", llm)
    job_queue._process_job(claimed)
    assert bool(_fresh(Recording, rid).transcription_translation) is (how == "kept")
    if how != "kept":
        assert _exists(job_id) is None
        _assert_no_notice(notices)


def test_a_job_that_fails_after_the_access_ended_leaves_no_error(shared, notices):  # noqa: F811
    recording, editor = shared
    rid = recording.id
    job_id, claimed = _start(recording, editor, "reprocess_transcription", "transcription")

    def fail(job_row, rec, params, job_type=None):
        _end(rid, "ended")
        raise RuntimeError("the service went away")

    with patch.object(FairJobQueue, "_run_audio_job", side_effect=fail):
        job_queue._process_job(claimed)
    assert _content(rid) == BEFORE and _exists(job_id) is None
    _assert_no_notice(notices)


def test_a_job_of_the_owner_needs_no_share(notices):  # noqa: F811
    recording = _completed_recording()
    rid = recording.id
    job_id, claimed = _start(recording, recording.owner, "reprocess_summary", "summary")
    with patch.object(proc.llm_config, "is_configured", return_value=True), \
            patch.object(proc, "call_llm_completion", return_value=_reply(NEW)):
        job_queue._process_job(claimed)
    assert _content(rid)[2] == NEW
    assert db.session.get(ProcessingJob, job_id).status == "completed"
    assert datetime.utcnow() >= db.session.get(ProcessingJob, job_id).completed_at
