"""End-to-end tests for sliced uploads of files already on disk.

A sliced upload reuses the recording-session endpoints to carry a file in
fixed-size byte slices past a reverse proxy whose body limit is below the
file size, then finalizes through /finalize-upload. That endpoint answers
with a placeholder recording and enqueues an ingest job, which byte-joins
the slices and runs them through the same ingestion pipeline POST /upload
uses. A join part is the exception and still runs in the request, because
the part that completes the group must return the joined recording id.

The external effects of that pipeline (codec probe, conversion, storage,
job queue) are mocked with the harness the /upload tests already use, and
the queued job is run by hand, so these tests assert the parts that are
specific to slicing: the session is recognisable as a file upload, the
request answers before hashing or probing, the reassembled bytes are the
original bytes, the recorder's stitch path is kept away from them, and an
abandoned one is expired rather than assembled into a truncated
recording.
"""

import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import ClientUpload, ProcessingJob, Recording, RecordingSession
from src.models.upload_join import UploadJoinPart
from src.services.job_queue import job_queue
from src.services.storage_quota import StorageQuotaExceeded
from src.api.recording_sessions import (
    _beat_until_stopped,
    _ingest_heartbeat_seconds,
    _touch_session,
    cleanup_expired_sessions,
)

from tests.recordings_write_support import _cleanup, _mk_user, _upload_mocks
from tests.support import login_clearing as _login

app.config["WTF_CSRF_ENABLED"] = False

SLICE_BYTES = 4096


def _tmp_upload_folder():
    return tempfile.mkdtemp(prefix="speakr-test-sliced-")


def _payload(size):
    return bytes(range(256)) * (size // 256) + b"\xab" * (size % 256)


def _open_session(client, filename="talk.mp4", mime_type="video/mp4", total_bytes=SLICE_BYTES):
    response = client.post("/upload/session", json={
        "filename": filename,
        "mime_type": mime_type,
        "total_bytes": total_bytes,
    })
    assert response.status_code == 201, response.data
    return response.get_json()


def _send_slices(client, session_id, payload, slice_bytes=SLICE_BYTES):
    for index, start in enumerate(range(0, len(payload), slice_bytes), start=1):
        response = client.post(
            f"/upload/session/{session_id}/chunks/{index}",
            data=payload[start:start + slice_bytes],
            content_type="application/octet-stream",
        )
        assert response.status_code == 204, (index, response.data)


def _run_ingest_upload(recording_id, user_id):
    """Claim and run the deferred ingest, as the queue worker would."""
    job_queue.init_app(app)
    job = (ProcessingJob.query
           .filter_by(recording_id=recording_id, job_type="ingest_upload", user_id=user_id)
           .order_by(ProcessingJob.id.desc())
           .first())
    assert job is not None, "finalize-upload did not enqueue an ingest job"
    job_id = job.id
    job.status = "processing"
    job.started_at = datetime.utcnow()
    db.session.commit()
    job_queue._process_job(job)
    db.session.expire_all()
    return db.session.get(ProcessingJob, job_id)


def _params_of(recording_id, job_type, user_id):
    job = (ProcessingJob.query
           .filter_by(recording_id=recording_id, job_type=job_type, user_id=user_id)
           .order_by(ProcessingJob.id.desc())
           .first())
    assert job is not None, f"no {job_type} job for recording {recording_id}"
    return json.loads(job.params) if job.params else {}


def _cleanup_jobs(user):
    ProcessingJob.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    db.session.commit()


def test_create_session_with_filename_marks_it_a_file_upload():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_create")
        client = app.test_client()
        _login(client, user)

        body = _open_session(client, total_bytes=4096)
        assert body["kind"] == "sliced_upload"
        assert body["upload_filename"] == "talk.mp4"
        session = db.session.get(RecordingSession, body["session_id"])
        assert session.is_sliced_upload
        assert session.upload_filename == "talk.mp4"
        assert session.upload_total_bytes == 4096

        client.delete(f"/upload/session/{body['session_id']}")
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_create_session_with_filename_skips_the_recorder_mime_whitelist():
    """A user's own file can be any container ffmpeg reads, so the whitelist
    that guards the recorder's stitch path must not gate these sessions."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_mime")
        client = app.test_client()
        _login(client, user)

        rejected = client.post("/upload/session", json={"mime_type": "video/x-matroska"})
        assert rejected.status_code == 400

        accepted = _open_session(client, filename="lecture.mkv", mime_type="video/x-matroska")
        assert accepted["mime_type"] == "video/x-matroska"

        no_size = client.post("/upload/session", json={"filename": "lecture.mkv"})
        assert no_size.status_code == 400

        client.delete(f"/upload/session/{accepted['session_id']}")
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_finalize_upload_ingests_the_reassembled_original_bytes():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_ingest")
        client = app.test_client()
        _login(client, user)

        payload = _payload(SLICE_BYTES * 3 + 17)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"title": "Sliced", "notes": "n"},
                content_type="multipart/form-data",
            )
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            # The request answered with a placeholder the job fills in.
            assert db.session.get(Recording, recording_id).status == "STITCHING"

            _run_ingest_upload(recording_id, user.id)

        recording = db.session.get(Recording, recording_id)
        assert recording.title == "Sliced"
        assert recording.original_filename == "sample.mp3"
        assert recording.file_hash == hashlib.sha256(payload).hexdigest()

        session = db.session.get(RecordingSession, session_id)
        assert session.status == "finalized"
        assert session.finalized_recording_id == recording.id
        # The file name is on the recording; the ended session no longer holds it.
        assert session.upload_filename is None
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))

        _cleanup_jobs(user)
        _cleanup(recording, session, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_finalize_upload_answers_before_hashing_or_probing():
    """The expensive steps run in the queued job, not while the request waits.

    Hashing, probing and conversion are what took the finalize request long
    for a large file. The placeholder answer only needs the session's size
    check and the recording id the client contract expects.
    """
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_deferred")
        client = app.test_client()
        _login(client, user)

        payload = _payload(SLICE_BYTES * 2)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False), \
             patch("src.utils.file_hash.compute_file_sha256") as compute_hash, \
             patch("src.services.recording_ingestion.probe_upload") as probe:
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={}, content_type="multipart/form-data",
            )

        assert response.status_code == 202, response.data
        body = response.get_json()
        assert body["id"]
        assert body["status"] == "STITCHING"
        assert not compute_hash.called
        assert not probe.called
        assert _params_of(body["id"], "ingest_upload", user.id)["session_id"] == session_id

        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, body["id"]),
                 db.session.get(RecordingSession, session_id), user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_finalize_upload_of_duplicate_bytes_replays_the_existing_recording():
    """With replay_duplicate_uploads on, the reassembled bytes match an
    earlier recording, so the queued ingest replays it, removes the
    placeholder and settles the session on the recording that already
    exists."""
    from tests.duplicate_replay_support import replay_setting
    upload_folder = _tmp_upload_folder()
    with app.app_context(), replay_setting(True):
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_duplicate")
        client = app.test_client()
        _login(client, user)

        payload = _payload(SLICE_BYTES * 2)
        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            existing_response = client.post(
                "/upload",
                data={"file": (io.BytesIO(payload), "sample.mp3")},
                content_type="multipart/form-data",
            )
            assert existing_response.status_code == 202, existing_response.data
            existing_id = existing_response.get_json()["id"]

            session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                       total_bytes=len(payload))["session_id"]
            _send_slices(client, session_id, payload)
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={}, content_type="multipart/form-data",
            )
            assert response.status_code == 202, response.data
            placeholder_id = response.get_json()["id"]
            assert placeholder_id != existing_id
            assert db.session.get(Recording, placeholder_id).status == "STITCHING"

            _run_ingest_upload(placeholder_id, user.id)

        assert db.session.get(Recording, placeholder_id) is None
        assert db.session.get(Recording, existing_id) is not None
        assert Recording.query.filter_by(user_id=user.id).count() == 1
        jobs = ProcessingJob.query.filter_by(user_id=user.id).all()
        assert [(j.job_type, j.recording_id) for j in jobs] == [("transcribe", existing_id)]
        session = db.session.get(RecordingSession, session_id)
        assert session.status == "finalized"
        assert session.finalized_recording_id == existing_id
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))

        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, existing_id), session, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_finalize_upload_carries_the_upload_form_through_ingestion():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_form")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=SLICE_BYTES * 2)["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES * 2))

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"language": "fr", "min_speakers": "2", "max_speakers": "4"},
                content_type="multipart/form-data",
            )
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            _run_ingest_upload(recording_id, user.id)

        params = _params_of(recording_id, "transcribe", user.id)
        assert params["language"] == "fr"
        assert params["min_speakers"] == 2
        assert params["max_speakers"] == 4

        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, recording_id), user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_finalize_upload_rejects_slices_that_do_not_weigh_the_declared_size():
    """A missing or short slice would otherwise be ingested as a truncated
    file, which ffprobe accepts for most containers, so the user would get
    a silently broken recording instead of an error."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        client = app.test_client()

        for label, damage in (
            ("missing", lambda path: os.remove(path)),
            ("truncated", lambda path: open(path, "wb").write(b"short")),
        ):
            user = _mk_user(f"slice_{label}")
            _login(client, user)
            session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                       total_bytes=SLICE_BYTES * 2)["session_id"]
            _send_slices(client, session_id, _payload(SLICE_BYTES * 2))
            damage(os.path.join(upload_folder, "_sessions", session_id, "chunk-000002.bin"))

            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={},
                content_type="multipart/form-data",
            )
            assert response.status_code == 409, (label, response.data)
            assert response.get_json()["expected_bytes"] == SLICE_BYTES * 2
            assert Recording.query.filter_by(user_id=user.id).count() == 0
            _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_failed_ingest_fails_the_placeholder_and_reclaims_the_slices():
    """Finalize only accepts a session in 'recording' and no sweep collects
    a terminal one, so slices left behind here leak the whole file until an
    operator notices, the common cause being the disk that just filled. The
    placeholder already answered with its id, so it is marked failed too."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_reclaim")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={}, content_type="multipart/form-data")
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            with patch("src.api.recording_sessions.byte_join",
                       side_effect=OSError("No space left on device")):
                job = _run_ingest_upload(recording_id, user.id)

        assert job.status == "failed"
        session = db.session.get(RecordingSession, session_id)
        assert session.status == "failed"
        assert session.upload_filename is None
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))
        recording = db.session.get(Recording, recording_id)
        assert recording.status == "FAILED"
        assert "reassemble" in (recording.error_message or "")

        _cleanup_jobs(user)
        _cleanup(recording, session, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_cancel_before_the_ingest_stores_the_file_leaves_no_placeholder():
    """The browser aborted while the upload was queued. The placeholder was
    never announced, so it is discarded instead of shown FAILED, and the
    slices are reclaimed."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_canceled")
        client = app.test_client()
        _login(client, user)

        client_upload_id = uuid.uuid4().hex
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"client_upload_id": client_upload_id},
                content_type="multipart/form-data")
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            assert db.session.get(Recording, recording_id) is not None

            canceled = client.post("/upload/cancel",
                                   json={"client_upload_id": client_upload_id})
            assert canceled.status_code == 200

            job = _run_ingest_upload(recording_id, user.id)

        # The cancel is not a job failure: the placeholder and its jobs are
        # gone, so nothing is left to retry and no failed outcome is reported.
        assert job is None
        assert db.session.get(Recording, recording_id) is None
        assert ProcessingJob.query.filter_by(
            recording_id=recording_id, job_type="ingest_upload").first() is None
        session = db.session.get(RecordingSession, session_id)
        assert session.status == "failed"
        assert session.finalized_recording_id is None
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))

        _cleanup_jobs(user)
        _cleanup(session, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_an_upload_claimed_by_a_dead_copy_waits_for_a_later_attempt():
    """A worker can die between claiming the upload and storing it. The
    claim outlives it for a while, so a job that meets it must not fail the
    placeholder: the file is fine, and a later replay or cleanup ingests it
    once the claim has gone stale."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_claimed")
        client = app.test_client()
        _login(client, user)

        from src.services.upload_cancel import claim_upload
        client_upload_id = uuid.uuid4().hex
        claim_upload(user.id, client_upload_id)

        payload = _payload(SLICE_BYTES)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False), \
             patch("src.services.upload_cancel.CLAIM_WAIT_SECONDS", 0):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"client_upload_id": client_upload_id},
                content_type="multipart/form-data")
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            first = _run_ingest_upload(recording_id, user.id)

            assert first.status == "failed"
            assert db.session.get(Recording, recording_id).status == "STITCHING"
            assert db.session.get(RecordingSession, session_id).status == "finalizing"

            # The claim goes stale: the retry's replay enqueues a fresh job.
            row = ClientUpload.query.filter_by(
                user_id=user.id, client_upload_id=client_upload_id).one()
            row.claimed_at = datetime.utcnow() - timedelta(minutes=30)
            db.session.commit()

            replay = client.post(f"/upload/session/{session_id}/finalize-upload",
                                 data={}, content_type="multipart/form-data")
            assert replay.status_code == 202, replay.data
            second = _run_ingest_upload(recording_id, user.id)

        assert second.status == "completed"
        recording = db.session.get(Recording, recording_id)
        assert recording.file_hash == hashlib.sha256(payload).hexdigest()
        assert db.session.get(RecordingSession, session_id).status == "finalized"

        _cleanup_jobs(user)
        _cleanup(recording, db.session.get(RecordingSession, session_id), user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_finalize_upload_cannot_be_aborted_while_it_is_ingesting():
    """The deferred ingest reads the slices, so honouring the abort would
    delete the file out from under the job."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_abort")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))
        session = db.session.get(RecordingSession, session_id)
        session.status = "finalizing"
        db.session.commit()

        response = client.delete(f"/upload/session/{session_id}")
        assert response.status_code == 409
        assert os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))

        session.status = "aborted"
        db.session.commit()
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_the_two_finalize_routes_reject_each_others_sessions():
    """The recorder's finalize remuxes and sniffs container headers per
    chunk, which would rewrite or mis-split a byte-sliced file; the sliced
    finalize skips the stitch a paused recording needs."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_routes")
        client = app.test_client()
        _login(client, user)

        file_session = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, file_session, _payload(SLICE_BYTES))
        stitch_refusal = client.post(f"/upload/session/{file_session}/finalize", json={})
        assert stitch_refusal.status_code == 409
        assert "finalize-upload" in stitch_refusal.get_json()["error"]

        recorder_session = client.post(
            "/upload/session", json={"mime_type": "audio/webm"}).get_json()["session_id"]
        client.post(f"/upload/session/{recorder_session}/chunks/1",
                    data=b"\x00" * 64, content_type="application/octet-stream")
        upload_refusal = client.post(
            f"/upload/session/{recorder_session}/finalize-upload",
            data={}, content_type="multipart/form-data")
        assert upload_refusal.status_code == 409
        assert "/finalize" in upload_refusal.get_json()["error"]

        client.delete(f"/upload/session/{file_session}")
        client.delete(f"/upload/session/{recorder_session}")
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_join_part_keeps_the_synchronous_path():
    """The completing part must return the joined recording in its own
    response, so join parts still ingest in-request and queue no deferred
    ingest job."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_join")
        client = app.test_client()
        _login(client, user)

        group = uuid.uuid4().hex
        payload = _payload(SLICE_BYTES)
        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")

        with _upload_mocks(staging) as (storage, enqueue):
            first_session = _open_session(client, filename="part1.mp3", mime_type="audio/mpeg",
                                          total_bytes=len(payload))["session_id"]
            _send_slices(client, first_session, payload)
            first = client.post(
                f"/upload/session/{first_session}/finalize-upload",
                data={"join_group": group, "join_index": "0", "join_count": "2"},
                content_type="multipart/form-data",
            )
            assert first.status_code == 202, first.data
            assert first.get_json()["join_pending"] is True

            second_session = _open_session(client, filename="part2.mp3", mime_type="audio/mpeg",
                                           total_bytes=len(payload))["session_id"]
            _send_slices(client, second_session, payload)
            second = client.post(
                f"/upload/session/{second_session}/finalize-upload",
                data={"join_group": group, "join_index": "1", "join_count": "2"},
                content_type="multipart/form-data",
            )

        assert second.status_code == 202, second.data
        body = second.get_json()
        assert body["id"]
        assert body["joined_parts"] == 2
        assert [call.kwargs["job_type"] for call in enqueue.call_args_list] == ["merge"]
        assert ProcessingJob.query.filter_by(
            user_id=user.id, job_type="ingest_upload").count() == 0
        assert db.session.get(RecordingSession, first_session).status == "finalized"
        assert db.session.get(RecordingSession, second_session).status == "finalized"
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", first_session))
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", second_session))

        UploadJoinPart.query.filter_by(user_id=user.id).delete(synchronize_session=False)
        db.session.commit()
        _cleanup(db.session.get(Recording, body["id"]), user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_cleanup_expires_an_abandoned_sliced_upload_instead_of_assembling_it():
    """Abandoned recorder sessions are auto-finalized because the browser
    holds the only copy of that audio. A sliced upload's original is still
    on the user's disk, and its slices are a truncated container, so
    assembling one would land a broken recording in the library."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_expire")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        session = db.session.get(RecordingSession, session_id)
        session.last_seen_at = datetime.utcnow() - timedelta(hours=48)
        db.session.commit()

        cleanup_expired_sessions(app)

        db.session.expire_all()
        assert db.session.get(RecordingSession, session_id).status == "expired"
        assert db.session.get(RecordingSession, session_id).upload_filename is None
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))
        assert Recording.query.filter_by(user_id=user.id).count() == 0

        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_quota_refusal_in_the_job_fails_the_placeholder():
    """The request could not know the quota answer without the size probe, so
    a refusal arrives after the id has been handed out; the recording says
    failed instead of staying in STITCHING forever."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_quota")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={}, content_type="multipart/form-data")
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            with patch("src.services.storage_quota.check_room",
                       side_effect=StorageQuotaExceeded(90, 100, 20)):
                job = _run_ingest_upload(recording_id, user.id)

        assert job.status == "failed"
        recording = db.session.get(Recording, recording_id)
        assert recording.status == "FAILED"
        assert "quota" in (recording.error_message or "").lower()
        session = db.session.get(RecordingSession, session_id)
        assert session.status == "failed"
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))

        _cleanup_jobs(user)
        _cleanup(recording, session, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_replayed_finalize_upload_returns_the_first_call_s_recording():
    """A client that retries after a lost response gets the placeholder the
    first call created, and the retry does not queue a second ingest."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_replay")
        client = app.test_client()
        _login(client, user)

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            first = client.post(f"/upload/session/{session_id}/finalize-upload",
                                data={}, content_type="multipart/form-data")
            second = client.post(f"/upload/session/{session_id}/finalize-upload",
                                 data={}, content_type="multipart/form-data")

        assert first.status_code == 202, first.data
        assert second.status_code == 202, second.data
        recording_id = first.get_json()["id"]
        assert second.get_json()["id"] == recording_id
        assert second.get_json()["idempotent_replay"] is True
        assert Recording.query.filter_by(user_id=user.id).count() == 1
        assert ProcessingJob.query.filter_by(
            recording_id=recording_id, job_type="ingest_upload").count() == 1

        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, recording_id), user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_an_interrupted_sliced_upload_resumes_from_the_slices_already_sent():
    """What the client needs to resume: the status endpoint has to say the
    session is a sliced upload of this exact file and how many slices it
    already holds, and the next slice has to pick up from there."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_resume")
        client = app.test_client()
        _login(client, user)

        payload = _payload(SLICE_BYTES * 3)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload[:SLICE_BYTES])

        status = client.get(f"/upload/session/{session_id}").get_json()
        assert status["kind"] == "sliced_upload"
        assert status["upload_total_bytes"] == len(payload)
        assert status["status"] == "recording"
        assert status["chunk_count"] == 1

        for index in (2, 3):
            start = (index - 1) * SLICE_BYTES
            resumed = client.post(
                f"/upload/session/{session_id}/chunks/{index}",
                data=payload[start:start + SLICE_BYTES],
                content_type="application/octet-stream",
            )
            assert resumed.status_code == 204, (index, resumed.data)

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            response = client.post(f"/upload/session/{session_id}/finalize-upload",
                                   data={}, content_type="multipart/form-data")
            assert response.status_code == 202, response.data
            recording_id = response.get_json()["id"]
            _run_ingest_upload(recording_id, user.id)

        recording = db.session.get(Recording, recording_id)
        assert recording.file_hash == hashlib.sha256(payload).hexdigest()

        _cleanup_jobs(user)
        _cleanup(recording, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_an_ingest_stamps_the_session_it_is_working_on():
    """The stamp is the only liveness signal there is: under gunicorn's
    gthread worker no timeout aborts a request, so a session in
    'finalizing' says nothing about whether anyone is still ingesting
    it."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_beat")
        client = app.test_client()
        _login(client, user)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]

        session = db.session.get(RecordingSession, session_id)
        session.status = "finalizing"
        went_quiet_at = datetime.utcnow() - timedelta(minutes=5)
        session.last_seen_at = went_quiet_at
        db.session.commit()

        stop = threading.Event()
        stop.set()
        _beat_until_stopped(app, session_id, stop, interval=999)

        db.session.expire_all()
        assert db.session.get(RecordingSession, session_id).last_seen_at > went_quiet_at

        client.delete(f"/upload/session/{session_id}")
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_stamp_that_arrives_late_cannot_revive_a_finished_session():
    """The heartbeat is stopped and joined with a timeout, so a beat can
    still be in flight when the ingest publishes. Stamping only a
    'finalizing' row is what keeps that beat from resurrecting a session
    the sweep and the status endpoint have both moved on from."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_latebeat")
        client = app.test_client()
        _login(client, user)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]

        session = db.session.get(RecordingSession, session_id)
        session.status = "finalized"
        published_at = datetime.utcnow() - timedelta(minutes=5)
        session.last_seen_at = published_at
        db.session.commit()

        _touch_session(app, session_id)

        db.session.expire_all()
        assert db.session.get(RecordingSession, session_id).last_seen_at == published_at

        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_finalize_abandoned_by_a_dead_worker_can_be_taken_over():
    """Recreating the container mid-ingest leaves the session finalizing
    with nobody ingesting. Without a takeover the user's retry waits for
    a worker that no longer exists until the TTL sweep, a day later."""
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_takeover")
        client = app.test_client()
        _login(client, user)

        payload = _payload(SLICE_BYTES)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)

        heartbeat = _ingest_heartbeat_seconds()
        session = db.session.get(RecordingSession, session_id)
        session.status = "finalizing"
        session.last_seen_at = datetime.utcnow() - timedelta(seconds=heartbeat * 2)
        db.session.commit()

        fresh_claim = client.post(f"/upload/session/{session_id}/finalize-upload",
                                  data={}, content_type="multipart/form-data")
        assert fresh_claim.status_code == 409
        assert "already being finalized" in fresh_claim.get_json()["error"]

        session.last_seen_at = datetime.utcnow() - timedelta(seconds=heartbeat * 4)
        db.session.commit()

        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")
        with _upload_mocks(staging, patch_enqueue=False):
            taken_over = client.post(f"/upload/session/{session_id}/finalize-upload",
                                     data={}, content_type="multipart/form-data")
            assert taken_over.status_code == 202, taken_over.data
            recording_id = taken_over.get_json()["id"]
            _run_ingest_upload(recording_id, user.id)

        recording = db.session.get(Recording, recording_id)
        assert recording.file_hash == hashlib.sha256(payload).hexdigest()

        _cleanup_jobs(user)
        _cleanup(recording, user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_another_user_cannot_finalize_someone_elses_sliced_upload():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        owner = _mk_user("slice_owner")
        intruder = _mk_user("slice_intruder")
        client = app.test_client()
        _login(client, owner)
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg")["session_id"]
        _send_slices(client, session_id, _payload(SLICE_BYTES))

        other = app.test_client()
        _login(other, intruder)
        response = other.post(
            f"/upload/session/{session_id}/finalize-upload",
            data={}, content_type="multipart/form-data")
        assert response.status_code == 404

        client.delete(f"/upload/session/{session_id}")
        _cleanup(owner, intruder)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_an_existing_recorder_session_survives_the_migration_as_a_recorder_session():
    """The migration adds the discriminator to a table that already holds
    live recorder sessions. If they came out the other side looking like
    sliced uploads, /finalize would refuse them and the cleanup sweep would
    stop rescuing abandoned recordings, which is the one thing that policy
    exists to prevent."""
    import sqlite3
    from flask import Flask
    from sqlalchemy import inspect
    from src.init_db import initialize_database

    fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "fixtures", "schemas", "v0.10.3-alpha.sql")
    db_dir = tempfile.mkdtemp(prefix="speakr-test-upgrade-")
    db_path = os.path.join(db_dir, "old.db")

    con = sqlite3.connect(db_path)
    with open(fixture) as f:
        con.executescript(f.read())
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, "u", "u@local.test", "h")')
    con.execute(
        "INSERT INTO recording_session"
        " (id, user_id, mime_type, status, chunk_count, bytes_received, created_at, last_seen_at)"
        " VALUES ('sess-old', 1, 'audio/webm', 'recording', 7, 4096, '2026-01-01', '2026-01-01')"
    )
    con.commit()
    con.close()

    upgrading = Flask("upgrade_sliced_upload")
    upgrading.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
    upgrading.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    upgrading.config["UPLOAD_FOLDER"] = db_dir
    db.init_app(upgrading)
    with upgrading.app_context():
        initialize_database(upgrading)
        columns = {c["name"] for c in inspect(db.engine).get_columns("recording_session")}
        survivor = db.session.get(RecordingSession, "sess-old")

        assert {"kind", "upload_filename", "upload_total_bytes"} <= columns
        assert survivor.chunk_count == 7
        assert survivor.bytes_received == 4096
        assert survivor.kind == "recorder"
        assert survivor.is_sliced_upload is False

    shutil.rmtree(db_dir, ignore_errors=True)


@pytest.mark.parametrize("fields, code", [
    ({"trim_start": "1.5"}, "invalid_trim_range"),
    ({"trim_start": -1}, "invalid_trim_range"),
    ({"trim_start": "5", "trim_end": "5"}, "invalid_trim_range"),
    ({"trim_start": 8, "trim_end": 3}, "invalid_trim_range"),
    ({"trim_end": "0"}, "invalid_trim_range"),
    ({"trim_start": True}, "invalid_trim_range"),
])
def test_a_range_no_file_accepts_is_refused_before_any_slice(fields, code):
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_trim_early")
        client = app.test_client()
        _login(client, user)
        response = client.post("/upload/session", json={
            "filename": "talk.mp3", "mime_type": "audio/mpeg", "total_bytes": 4096, **fields,
        })
        assert response.status_code == 400, response.data
        assert response.get_json()["code"] == code
        assert RecordingSession.query.filter_by(user_id=user.id).count() == 0
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_a_range_that_may_fit_the_file_opens_the_session():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_trim_open")
        client = app.test_client()
        _login(client, user)
        for fields in ({"trim_start": "2", "trim_end": "3"}, {"trim_start": 30}, {"trim_end": ""}):
            response = client.post("/upload/session", json={
                "filename": "talk.mp3", "mime_type": "audio/mpeg", "total_bytes": 4096, **fields,
            })
            assert response.status_code == 201, (fields, response.data)
            client.delete(f"/upload/session/{response.get_json()['session_id']}")
        _cleanup(user)
    shutil.rmtree(upload_folder, ignore_errors=True)


def test_chunk_posts_do_not_carry_the_range_and_finalize_applies_it():
    upload_folder = _tmp_upload_folder()
    with app.app_context():
        app.config["UPLOAD_FOLDER"] = upload_folder
        user = _mk_user("slice_trim")
        client = app.test_client()
        _login(client, user)
        payload = _payload(SLICE_BYTES * 2)
        staging = os.path.join(upload_folder, f"stg_{uuid.uuid4().hex[:6]}")

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        # A trim field on a chunk post is not part of that request.
        response = client.post(
            f"/upload/session/{session_id}/chunks/1?trim_start=1",
            data=payload[:SLICE_BYTES],
            content_type="application/octet-stream",
        )
        assert response.status_code == 204, response.data
        response = client.post(
            f"/upload/session/{session_id}/chunks/2",
            data=payload[SLICE_BYTES:],
            content_type="application/octet-stream",
        )
        assert response.status_code == 204, response.data

        # The range needs the probed duration, so an impossible one is only
        # caught by the deferred ingest; the answer already carried the id, so
        # the recording and session say failed rather than staying pending.
        with _upload_mocks(staging, patch_enqueue=False):
            refused = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"trim_start": "30"},
                content_type="multipart/form-data",
            )
            assert refused.status_code == 202, refused.data
            refused_id = refused.get_json()["id"]
            job = _run_ingest_upload(refused_id, user.id)
        assert job.status == "failed"
        refused_recording = db.session.get(Recording, refused_id)
        refused_session = db.session.get(RecordingSession, session_id)
        assert refused_recording.status == "FAILED"
        assert refused_session.status == "failed"
        assert not os.path.isdir(os.path.join(upload_folder, "_sessions", session_id))
        _cleanup_jobs(user)
        _cleanup(refused_recording, refused_session)

        # A range that fits is applied by the job, not by this request.
        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)
        with _upload_mocks(staging, patch_enqueue=False), \
             patch("src.services.recording_ingestion.CONVERT_WORKERS", 1):
            accepted = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"trim_start": "3"},
                content_type="multipart/form-data",
            )
            assert accepted.status_code == 202, accepted.data
            accepted_id = accepted.get_json()["id"]
            _run_ingest_upload(accepted_id, user.id)
        params = _params_of(accepted_id, "convert", user.id)
        assert params["trim_start"] == 3
        assert "trim_end" not in params
        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, accepted_id),
                 db.session.get(RecordingSession, session_id))

        session_id = _open_session(client, filename="sample.mp3", mime_type="audio/mpeg",
                                   total_bytes=len(payload))["session_id"]
        _send_slices(client, session_id, payload)
        with _upload_mocks(staging, patch_enqueue=False), \
             patch("src.services.recording_ingestion.CONVERT_WORKERS", 1):
            whole = client.post(
                f"/upload/session/{session_id}/finalize-upload",
                data={"trim_start": "0", "trim_end": "12"},
                content_type="multipart/form-data",
            )
            assert whole.status_code == 202, whole.data
            whole_id = whole.get_json()["id"]
            _run_ingest_upload(whole_id, user.id)
        params = _params_of(whole_id, "transcribe", user.id)
        assert "trim_start" not in params and "trim_end" not in params
        assert ProcessingJob.query.filter_by(recording_id=whole_id, job_type="convert").count() == 0
        _cleanup_jobs(user)
        _cleanup(db.session.get(Recording, whole_id),
                 db.session.get(RecordingSession, session_id), user)
    shutil.rmtree(upload_folder, ignore_errors=True)
