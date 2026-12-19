"""Recording-session endpoints for server-side chunk streaming.

Backend half of issue #287 (c)(d): instead of accumulating the entire
audio blob in the browser until the user clicks Upload, the in-app
recorder POSTs MediaRecorder chunks to the server as they are produced.

Endpoints
---------

::

    POST   /upload/session                       create
    POST   /upload/session/<sid>/chunks/<n>      append chunk (n=1..)
    GET    /upload/session/<sid>                 status
    POST   /upload/session/<sid>/finalize        request stitch
    POST   /upload/session/<sid>/finalize-upload reassemble a sliced file
    DELETE /upload/session/<sid>                 abort + cleanup

All endpoints require login. They write the on-disk layout described in
``src/models/recording_session.py``.

Creating a session with a ``filename`` makes it a sliced upload of a file
the user already has on disk (used to cross a reverse proxy whose body
limit is below the file size) rather than a recorder session; the row's
``kind`` records which it is. Those sessions share create / chunk / abort
with the recorder but finalize through ``/finalize-upload``, which
byte-joins the slices and hands the result to the same ingestion pipeline
``POST /upload`` uses. The declared mime type is not checked against
``RECORDING_SESSION_ALLOWED_MIME_TYPES`` for them: the user picks the
container, and ffprobe gates it at ingest. The two finalize routes reject
each other's sessions.

Finalize is async. A sliced upload that is not part of a multi-file join
answers with a placeholder Recording row in ``STITCHING`` status and
enqueues an ``ingest_upload`` job; the worker (see
:func:`run_sliced_upload_ingest`) byte-joins the slices and runs the same
``ingest_uploaded_recording`` pipeline ``POST /upload`` uses, filling that
placeholder. A join part has no placeholder recording: its request answers
``join_pending`` and enqueues a recording-less ``ingest_upload`` job tied to
its session; the worker (see :func:`run_sliced_join_ingest`) joins its
slices and stores the part, and the part that completes the group creates
the joined recording off the request thread. The request therefore never
hashes, probes or converts the file in either path.

The recorder path is async too: its endpoint creates a placeholder
Recording row in ``STITCHING`` status, enqueues a ``stitch`` job via the
existing ``job_queue``, and returns the recording id immediately. The
worker (see :mod:`src.services.recording_stitch`) runs ``ffmpeg`` concat
demux, moves the resulting file into ``UPLOAD_FOLDER``, and either enqueues
a follow-up ``transcribe`` job on success or marks the recording ``FAILED``.

Limits
------

Per-user storage of in-progress sessions is bounded by
``RECORDING_SESSION_MAX_BYTES_PER_USER`` (default 5 GB). Sessions whose
``last_seen_at`` is older than ``RECORDING_SESSION_TTL_HOURS`` (default
24) are reaped by :func:`cleanup_expired_sessions` from an APScheduler
job. To avoid losing audio from users who disappear mid-recording,
cleanup AUTO-FINALIZES abandoned sessions that have chunks (assembling
what was uploaded into the user's library) and only deletes sessions that
have nothing to recover. See that function for the full policy.
"""

import contextlib
import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify, current_app
from flask_login import login_required, current_user
from werkzeug.datastructures import FileStorage

from src.database import db
from src.models import RecordingSession, Recording, User
from src.services.job_queue import job_queue, SlicedUploadIngestDeferred
from src.services.recording_stitch import byte_join, session_chunk_paths
from src.utils.localization import api_error
from src.utils.request_body import is_db_id, is_int, json_object_body
from src.utils.route_errors import unexpected_error_body

# RecordingSession.mime_type is String(100) and upload_total_bytes a
# BigInteger; a longer or larger value would fail at commit (#687).
_MIME_TYPE_MAX_LENGTH = 100
_BIGINT_MAX = 2 ** 63 - 1


recording_sessions_bp = Blueprint('recording_sessions', __name__)


# --- Config knobs (env-overridable, read fresh each call so tests can patch) ---

def _session_root():
    upload_folder = current_app.config.get('UPLOAD_FOLDER') or '/data/uploads'
    return os.path.join(upload_folder, '_sessions')


def _session_dir(session_id):
    return os.path.join(_session_root(), session_id)


def _max_bytes_per_user():
    return int(os.environ.get('RECORDING_SESSION_MAX_BYTES_PER_USER', str(5 * 1024 * 1024 * 1024)))


def _ttl_hours():
    return int(os.environ.get('RECORDING_SESSION_TTL_HOURS', '24'))


def _allowed_mime_types():
    # video/webm and video/mp4 support the opt-in tab/window/screen video
    # capture (#303): the recorder streams a video container through the
    # same chunk pipeline, and the stitch worker's segment detection is
    # container-based (EBML / ftyp magic), so it needs no video-specific
    # handling.
    raw = os.environ.get(
        'RECORDING_SESSION_ALLOWED_MIME_TYPES',
        'audio/webm,audio/ogg,audio/mp4,audio/mpeg,audio/wav,audio/x-m4a,video/webm,video/mp4',
    )
    return {m.strip().lower() for m in raw.split(',') if m.strip()}


def _max_chunk_bytes():
    """Per-chunk upload size cap. A MediaRecorder timeslice of a few seconds
    yields chunks well under 1 MB even at high bitrates, so 16 MB is a wide
    safety margin that still rejects accidental whole-file uploads."""
    return int(os.environ.get('RECORDING_SESSION_MAX_CHUNK_BYTES', str(16 * 1024 * 1024)))


def _ingest_heartbeat_seconds():
    """How often an in-progress ingest stamps the session it is working on.

    A sliced upload's ingest runs in a job, both for the placeholder path and
    for a join part. Its liveness cannot be inferred from any timeout: under
    gunicorn's ``gthread`` worker, which is what Speakr ships, ``--timeout``
    bounds the accept loop's silence, not a job's duration (``notify()`` fires
    every iteration regardless of what the thread pool is doing). An ingest
    therefore says so itself, every interval, and a session whose stamp has
    gone quiet for three intervals is one whose worker is gone.
    """
    try:
        return max(5, int(os.environ.get('RECORDING_SESSION_INGEST_HEARTBEAT_SECONDS', '30')))
    except (TypeError, ValueError):
        return 30


def _ingest_abandoned_after_seconds():
    return _ingest_heartbeat_seconds() * 3


def _commit_batch_size():
    """How many chunks to accumulate before committing session bookkeeping.

    Default 1 = commit every chunk (the previous behaviour). Higher
    values reduce fsync overhead on slow or network-backed storage at
    the cost of stale chunk_count/bytes_received between commits if
    the process is killed. Finalize and abort always force a commit.
    """
    try:
        return max(1, int(os.environ.get('RECORDING_SESSION_COMMIT_BATCH_SIZE', '1')))
    except (TypeError, ValueError):
        return 1


# --- Helpers ----------------------------------------------------------------

def _ensure_owned(session):
    """Return None if ok, otherwise a Flask response tuple."""
    if not session:
        return jsonify(api_error('session_not_found')), 404
    if session.user_id != current_user.id:
        # 404 instead of 403 so the existence of other users' sessions is
        # not leaked to the caller.
        return jsonify(api_error('session_not_found')), 404
    return None


def _user_bytes_in_progress(user_id):
    """Sum of bytes_received across this user's non-terminal sessions."""
    total = db.session.query(db.func.coalesce(db.func.sum(RecordingSession.bytes_received), 0)).filter(
        RecordingSession.user_id == user_id,
        RecordingSession.status.in_(('recording', 'finalizing')),
    ).scalar() or 0
    return int(total)


def _write_session_manifest(session):
    """Write a JSON copy of the session row next to the chunks. This is a
    belt-and-braces recovery aid: if the DB is wiped but the disk survives,
    the manifest tells an operator what was being uploaded."""
    dir_path = _session_dir(session.id)
    os.makedirs(dir_path, exist_ok=True)
    manifest_path = os.path.join(dir_path, 'session.json')
    try:
        with open(manifest_path, 'w') as f:
            json.dump(session.to_dict(), f, indent=2)
    except Exception as e:
        current_app.logger.warning(f"Could not write session manifest for {session.id}: {e}")


def _touch_session(app, session_id):
    """Stamp a session as still being worked on.

    Best-effort by design: a raised exception here would cost the ingest
    it reports on. Three stamps missed in a row hand a live ingest's
    session to a takeover, and since the completion path publishes
    unconditionally, the two ingests then produce two recordings for the
    one upload, only the later of which the session points at. It takes a
    database unreachable for the whole of three intervals to get there.

    Only a ``finalizing`` row is stamped, so a beat that arrives after
    the ingest published cannot revive a finished session.
    """
    try:
        with app.app_context():
            db.session.query(RecordingSession).filter(
                RecordingSession.id == session_id,
                RecordingSession.status == 'finalizing',
            ).update({'last_seen_at': datetime.utcnow()}, synchronize_session=False)
            db.session.commit()
    except Exception as e:
        app.logger.warning(f"Could not stamp session {session_id} during ingest: {e}")


def _beat_until_stopped(app, session_id, stop, interval):
    while True:
        _touch_session(app, session_id)
        if stop.wait(interval):
            return


@contextlib.contextmanager
def _ingest_heartbeat(session_id):
    """Report an ingest alive for as long as the block runs, however it ends."""
    app = current_app._get_current_object()
    stop = threading.Event()
    beater = threading.Thread(
        target=_beat_until_stopped,
        args=(app, session_id, stop, _ingest_heartbeat_seconds()),
        name=f'ingest-heartbeat-{session_id[:8]}',
        daemon=True,
    )
    beater.start()
    try:
        yield
    finally:
        stop.set()
        beater.join(timeout=5)


def _remove_session_dir(session_id, app=None):
    """Best-effort removal of a session's on-disk chunk directory."""
    logger = (app.logger if app is not None else current_app.logger)
    try:
        dir_path = _session_dir(session_id)
        if os.path.isdir(dir_path):
            shutil.rmtree(dir_path, ignore_errors=True)
    except Exception as e:
        logger.warning(f"Could not remove session dir {session_id}: {e}")


def _finalize_session_into_stitch(session, *, user_id, title, notes=None,
                                  resolved_folder_id=None, metadata=None):
    """Create the placeholder Recording, flip the session to ``finalizing``,
    and enqueue the stitch job.

    This is the single code path used by BOTH the user-initiated finalize
    endpoint and the abandoned-session auto-finalize in cleanup, so the two
    behave identically (same Recording shape, same job, same downstream
    transcription kickoff). Returns ``(recording, enqueue_error)`` where
    ``enqueue_error`` is ``None`` on success, or ``(None, None)`` when the
    session was not in ``recording`` status at claim time — i.e. a concurrent
    finalize won the race and the caller should replay its result instead.
    """
    # Atomically claim the session (recording -> finalizing). Concurrent
    # finalize calls — a double-clicked Upload button whose requests all
    # fire the moment the chunk drain completes — must not each mint a
    # Recording: before this claim, three clicks created three rows racing
    # to stitch the same session, and every row except the one the session
    # ended up pointing at was orphaned in PROCESSING forever (no audio, no
    # transcribe job, since both key off session.finalized_recording_id).
    claimed = db.session.query(RecordingSession).filter(
        RecordingSession.id == session.id,
        RecordingSession.status == 'recording',
    ).update({'status': 'finalizing'}, synchronize_session=False)
    if not claimed:
        db.session.rollback()
        return None, None

    folder = None
    if resolved_folder_id is not None:
        from src.models.organization import Folder
        folder = db.session.get(Folder, resolved_folder_id)
    # The file name of the stitched media is chosen now, so the recording
    # gets the title of an upload of that file: the typed title, or the
    # placeholder the title step replaces (src/utils/titles.py), which for
    # this name is "Recording <start time>" or "Recovered recording <start
    # time>".
    from src.services.recording_create import announce_created, new_recording
    from src.services.recording_stitch import session_media_name
    recording = new_recording(
        user_id,
        source='recording_session',
        status='STITCHING',
        original_filename=session_media_name(session, recovered=bool((metadata or {}).get('recovered'))),
        title=title,
        notes=notes,
        mime_type=session.mime_type,
        # Set meeting_date up front (= when recording started) so the
        # sidebar sorts it into the right position the instant it appears,
        # instead of sorting as null until the stitch worker fills it in
        # (which left newly-finalized recordings at the bottom of "Today").
        meeting_date=session.created_at,
    )
    if folder is not None:
        # The folder and its shares, as an upload into it (#515)
        from src.services.folder_assign import assign_folder
        assign_folder(recording, folder)
    db.session.flush()

    session.status = 'finalizing'
    session.finalize_metadata = json.dumps(metadata or {})
    session.finalized_recording_id = recording.id
    session.last_seen_at = datetime.utcnow()
    db.session.commit()
    announce_created(recording)

    try:
        job_queue.enqueue(
            user_id=user_id,
            recording_id=recording.id,
            job_type='stitch',
            params={'session_id': session.id},
            is_new_upload=True,
        )
        return recording, None
    except Exception as e:
        current_app.logger.error(f"Could not enqueue stitch job for session {session.id}: {e}")
        return recording, e


def _replay_finalize_response(session):
    """Idempotent response for finalize on an already-finalizing session.

    Duplicate finalize calls (a double-clicked Upload button, a network
    retry) return the recording created by the first call instead of
    minting another one. If the first call's stitch enqueue failed, this is
    also the retry path: re-enqueue for the SAME recording — enqueue dedupes
    an already-active (recording, job_type) pair, so replays are safe.
    """
    existing = (db.session.get(Recording, session.finalized_recording_id)
                if session.finalized_recording_id else None)
    if existing is None or existing.user_id != current_user.id:
        return jsonify(api_error('session_recording_gone')), 409

    if existing.status == 'STITCHING':
        try:
            job_queue.enqueue(
                user_id=current_user.id,
                recording_id=existing.id,
                job_type='stitch',
                params={'session_id': session.id},
                is_new_upload=True,
            )
        except Exception as e:
            current_app.logger.error(f"Could not re-enqueue stitch job for session {session.id}: {e}")
            return jsonify({
                'recording_id': existing.id,
                'status': session.status,
                'queue_error': unexpected_error_body(e)['error'],
            }), 500

    return jsonify({
        'recording_id': existing.id,
        'status': session.status,
    }), 202


# --- Endpoints --------------------------------------------------------------

@recording_sessions_bp.route('/upload/session', methods=['POST'])
@login_required
def create_session():
    """Create a new in-progress recording session.

    Body (JSON, all optional): ``{"mime_type": "audio/webm"}`` for a
    recorder session. ``{"filename": "talk.mp4", "total_bytes": 1234}``
    makes it a sliced upload of a file the user already has on disk;
    ``total_bytes`` is what the reassembled file must weigh at finalize.
    A sliced upload may also name the ``trim_start`` and ``trim_end`` it
    will send at finalize: a range no file could accept is refused here
    with 400 invalid_trim_range or trim_too_short.

    Returns ``{session_id, expires_at, max_chunk_bytes}`` on success.
    """
    # No body opens a recorder session; a body that is present must be an
    # object, and its fields strings or null (#687)
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    for field in ('mime_type', 'filename'):
        if data.get(field) is not None and not isinstance(data[field], str):
            return jsonify(api_error('field_must_be_string', field=field)), 400
    declared_mime = (data.get('mime_type') or '').strip().lower()
    upload_filename = (data.get('filename') or '').strip()
    total_bytes = None
    # No new recording starts while browser recording is disabled
    # (disable_browser_recording, a hot setting). A sliced upload stays
    # allowed, and a recorder session opened before the setting was turned
    # on can still take chunks, be finalized or be deleted.
    if not upload_filename and _self.DISABLE_BROWSER_RECORDING:
        return jsonify(api_error('browser_recording_disabled')), 403
    if len(declared_mime) > _MIME_TYPE_MAX_LENGTH:
        return jsonify(api_error('field_too_long', field='mime_type', max=_MIME_TYPE_MAX_LENGTH)), 400

    if upload_filename:
        if len(upload_filename) > 255:
            return jsonify(api_error('filename_too_long')), 400
        raw_total = data.get('total_bytes')
        if raw_total is None:
            return jsonify(api_error('total_bytes_required')), 400
        # A whole number, or its digits as a string; not true, 2.5 or 1e400
        if isinstance(raw_total, str) and raw_total.strip().isdecimal():
            raw_total = int(raw_total.strip())
        if not is_int(raw_total) or not 0 < raw_total <= _BIGINT_MAX:
            return jsonify(api_error('invalid_total_bytes')), 400
        total_bytes = raw_total
        mime_type = declared_mime or 'application/octet-stream'
        # The range sent again at finalize can be refused here already when
        # no file could accept it, before any slice is uploaded (#699).
        from src.services.recording_ingestion import UploadTrimError, check_upload_trim_fields
        try:
            check_upload_trim_fields(data)
        except UploadTrimError as trim_error:
            return jsonify(api_error(trim_error.code)), 400
    else:
        mime_type = declared_mime or 'audio/webm'
        if mime_type not in _allowed_mime_types():
            return jsonify({
                **api_error('unsupported_mime_type', mimeType=mime_type),
                'allowed': sorted(_allowed_mime_types()),
            }), 400

    # Per-user quota check before we let them open another session.
    if _user_bytes_in_progress(current_user.id) >= _max_bytes_per_user():
        return jsonify({
            **api_error('session_quota_exhausted'),
            'quota_bytes': _max_bytes_per_user(),
        }), 507  # Insufficient Storage

    # Storage quota (#413). A sliced upload must fit. A recording can start
    # only below the quota, and is then accepted whatever its length; a
    # recording made in this browser and sent as a file (an upload retried
    # after a failure) says so with from_recorder and the recorder session
    # opened when it started (#744), as on POST /upload. Only a signed-in
    # browser can say so, never an API token. The session is used up by the
    # ingestion at finalize-upload, which checks it again. While browser
    # recording is disabled, no file is exempt from the quota.
    from src.services.storage_quota import check_room, recorder_session_reserves, StorageQuotaExceeded
    from src.utils.token_auth import current_api_token
    recorded_in_app = (upload_filename and data.get('from_recorder') is True
                       and not _self.DISABLE_BROWSER_RECORDING
                       and current_api_token() is None
                       and recorder_session_reserves(current_user, data.get('recording_session_id')))
    if not recorded_in_app:
        try:
            check_room(current_user, total_bytes or 0)
        except StorageQuotaExceeded as quota_error:
            return quota_error.response()

    session = RecordingSession(
        user_id=current_user.id,
        mime_type=mime_type,
        kind='sliced_upload' if upload_filename else 'recorder',
        upload_filename=upload_filename or None,
        upload_total_bytes=total_bytes,
        status='recording',
    )
    db.session.add(session)
    db.session.commit()

    try:
        os.makedirs(_session_dir(session.id), exist_ok=True)
        _write_session_manifest(session)
    except OSError as e:
        # Roll back so we don't leak a half-created session row.
        db.session.delete(session)
        db.session.commit()
        current_app.logger.error(f"Could not create session dir: {e}")
        return jsonify(api_error('session_storage_allocation_failed')), 500

    expires_at = session.created_at + timedelta(hours=_ttl_hours())
    return jsonify({
        'session_id': session.id,
        'mime_type': session.mime_type,
        'kind': session.kind,
        'upload_filename': session.upload_filename,
        'status': session.status,
        'expires_at': expires_at.isoformat(),
        'max_chunk_bytes': _max_chunk_bytes(),
    }), 201


@recording_sessions_bp.route('/upload/session/<string:session_id>', methods=['GET'])
@login_required
def get_session(session_id):
    """Return the current status of an in-progress session."""
    session = db.session.get(RecordingSession, session_id)
    err = _ensure_owned(session)
    if err is not None:
        return err
    return jsonify(session.to_dict())


@recording_sessions_bp.route('/upload/session/<string:session_id>/chunks/<int:chunk_index>', methods=['POST'])
@login_required
def upload_chunk(session_id, chunk_index):
    """Append one chunk to a session.

    The chunk index must equal ``session.chunk_count + 1`` (strict in-order
    uploads). If it does not, the response is 409 with the expected next
    index, so the client can resync without losing the recording.

    The chunk body is read from ``request.data`` (raw bytes) or from a file
    field named ``chunk`` (multipart). The raw-bytes path is preferred by
    the streaming client because it avoids the multipart framing overhead
    on every short request.
    """
    session = db.session.get(RecordingSession, session_id)
    err = _ensure_owned(session)
    if err is not None:
        return err

    if session.status != 'recording':
        return jsonify({
            **api_error('session_not_accepting_chunks', status=session.status),
        }), 409

    expected_index = session.chunk_count + 1
    if chunk_index != expected_index:
        # Read the body before answering. This 409 carries the index the
        # client should continue from, and the usual reason a client sends
        # the wrong index is that it never saw our previous answer. Replying
        # while megabytes of its body are still in flight makes an HTTP/2
        # front end reset the stream, and the browser then reports a
        # protocol error instead of this response, so the hint is lost and
        # the client keeps re-sending the same slice. Draining costs one
        # slice of bandwidth on a rare path; losing the hint costs the upload.
        try:
            request.get_data(cache=False)
        except Exception:
            pass
        return jsonify({
            **api_error('chunk_out_of_order'),
            'expected_chunk_index': expected_index,
            'got': chunk_index,
        }), 409

    # Accept either raw body or multipart upload.
    chunk_bytes = None
    if 'chunk' in request.files:
        f = request.files['chunk']
        chunk_bytes = f.read()
    else:
        chunk_bytes = request.get_data(cache=False)

    if not chunk_bytes:
        return jsonify(api_error('chunk_empty')), 400

    if len(chunk_bytes) > _max_chunk_bytes():
        return jsonify({
            **api_error('chunk_too_large'),
            'max_chunk_bytes': _max_chunk_bytes(),
            'got': len(chunk_bytes),
        }), 413

    # Per-user quota check: the new chunk must not push the user over.
    # NOTE: this is a best-effort (soft) check. Concurrent chunks
    # arriving on different sessions can both pass the projection and
    # together exceed the cap by up to N * max_chunk_bytes where N is
    # the worker count. SQLite doesn't support row-level locking, and
    # cross-process locking would need Redis/Postgres advisory locks.
    # The overrun is small (16 MB per concurrent chunk by default) and
    # bounded by the session count, so we treat the quota as a
    # soft limit and accept the race.
    projected = _user_bytes_in_progress(current_user.id) - session.bytes_received + session.bytes_received + len(chunk_bytes)
    if projected > _max_bytes_per_user():
        return jsonify({
            **api_error('session_quota_would_exceed'),
            'quota_bytes': _max_bytes_per_user(),
        }), 507

    dir_path = _session_dir(session.id)
    os.makedirs(dir_path, exist_ok=True)
    chunk_path = os.path.join(dir_path, f'chunk-{chunk_index:06d}.bin')
    try:
        with open(chunk_path, 'wb') as f:
            f.write(chunk_bytes)
    except OSError as e:
        current_app.logger.error(f"Could not write chunk {chunk_index} for session {session_id}: {e}")
        return jsonify(api_error('chunk_write_failed')), 500

    session.chunk_count = chunk_index
    session.bytes_received = (session.bytes_received or 0) + len(chunk_bytes)
    session.last_seen_at = datetime.utcnow()
    # Commit every chunk by default. Opt-in batching is available via
    # RECORDING_SESSION_COMMIT_BATCH_SIZE for deployments on slow or
    # network-backed storage where per-chunk fsync is the bottleneck.
    # The chunk file itself is already written to disk above; what
    # batching skips is the in-row bookkeeping commit. If the process
    # restarts between commits, chunk_count and bytes_received fall
    # back to the last committed value, but the chunk files survive
    # and finalize re-derives the count from disk (see _stitch path).
    batch_size = _commit_batch_size()
    if batch_size <= 1 or (chunk_index % batch_size) == 0:
        db.session.commit()
    else:
        db.session.flush()

    # Manifest is best-effort; missing it doesn't break the flow.
    _write_session_manifest(session)

    return ('', 204)


@recording_sessions_bp.route('/upload/session/<string:session_id>/finalize', methods=['POST'])
@login_required
def finalize_session(session_id):
    """Request asynchronous stitch and transcription kickoff.

    Body (JSON, all optional): metadata to attach to the resulting
    Recording row: ``{title, notes, tags, folder_id, asr_options,
    transcription_model, hotwords, initial_prompt, prompt_variables}``.

    Returns ``{recording_id, status}`` immediately. The actual stitch
    happens off-request via the job queue; clients can poll
    ``GET /api/v1/recordings/{id}/status`` to follow progress.
    """
    session = db.session.get(RecordingSession, session_id)
    err = _ensure_owned(session)
    if err is not None:
        return err

    if session.is_sliced_upload:
        return jsonify({
            **api_error('session_is_sliced_upload'),
        }), 409

    if session.status not in ('recording', 'finalizing'):
        return jsonify({
            **api_error('session_cannot_finalize', status=session.status),
        }), 409

    # Idempotent replay: the session is already finalizing, so a recording
    # exists (or its enqueue needs retrying). Return that same recording
    # instead of creating another — see _replay_finalize_response.
    if session.status == 'finalizing':
        return _replay_finalize_response(session)

    if session.chunk_count <= 0:
        return jsonify(api_error('no_chunks_uploaded')), 409

    metadata, body_error = json_object_body(optional=True)
    if body_error:
        if body_error[0].get_json().get('code') == 'body_must_be_object':
            return jsonify(api_error('invalid_finalize_body')), 400
        return body_error
    # title and notes are strings or null; a folder id is in the column
    # range; tags is a list (#687)
    from src.utils.metadata_limits import metadata_error
    field_error = metadata_error({k: metadata[k] for k in ('title', 'notes') if k in metadata})
    if field_error:
        return jsonify(field_error), 400
    if is_int(metadata.get('folder_id')) and not is_db_id(metadata['folder_id']):
        return jsonify(api_error('invalid_folder_id')), 400
    if metadata.get('tags') is not None and not isinstance(metadata['tags'], list):
        return jsonify(api_error('invalid_tag_ids')), 400

    # Create a placeholder Recording row. The stitch worker will fill in
    # audio_path and file_size after concat completes.
    # A typed title, or None for the placeholder of an upload.
    title = (metadata.get('title') or '').strip() or None
    notes = metadata.get('notes') or None
    folder_id = metadata.get('folder_id')
    if folder_id in ('', 'none', 'null'):
        folder_id = None

    # Authorize folder access (#287 c/d), by the rule of every move into a
    # folder (src/services/folder_assign.py). Without this check, an
    # attacker could finalize a session targeting another user's folder,
    # and the resulting recording would be linked to it.
    # While folders are off, the recording is kept and put in no folder, as
    # an upload's is.
    from src.services.folder_assign import folders_enabled
    resolved_folder_id = None
    if is_int(folder_id) and folders_enabled():  # true is not folder 1
        from src.models.organization import Folder
        from src.services.folder_assign import placement_error
        target = db.session.get(Folder, folder_id)
        if not target:
            return jsonify(api_error('folder_id_not_found', folderId=folder_id)), 404
        error_key = placement_error(current_user.id, target, current_user, 'target_folder_access_denied')
        if error_key:
            return jsonify(api_error(error_key)), 403
        resolved_folder_id = target.id

    # Create the placeholder Recording, flip the session to finalizing, and
    # enqueue the async stitch job — shared with the cleanup auto-finalize
    # path so both behave identically. The worker dispatches to _run_stitch
    # which assembles the audio, writes it into UPLOAD_FOLDER, and enqueues a
    # downstream 'transcribe' job.
    recording, enqueue_error = _finalize_session_into_stitch(
        session,
        user_id=current_user.id,
        title=title,
        notes=notes,
        resolved_folder_id=resolved_folder_id,
        metadata=metadata,
    )
    if recording is None:
        # Lost the atomic claim: a concurrent finalize committed first.
        # Re-read the session and replay that call's recording.
        db.session.expire_all()
        session = db.session.get(RecordingSession, session_id)
        err = _ensure_owned(session)
        if err is not None:
            return err
        return _replay_finalize_response(session)
    if enqueue_error is not None:
        # Leave the session in `finalizing` so the client can retry; the
        # placeholder recording stays in STITCHING so the user can see it.
        return jsonify({
            'recording_id': recording.id,
            'status': session.status,
            'queue_error': str(enqueue_error),
        }), 500

    return jsonify({
        'recording_id': recording.id,
        'status': session.status,
    }), 202


class ReassembledUpload(FileStorage):
    """The reassembled slices, presented as the upload they stand for.

    A real ``FileStorage`` over the joined file, so a sliced upload runs
    through :func:`ingest_uploaded_recording` exactly as a single-shot one
    does and gains no dependency on which of the class's members that
    function happens to touch. ``save`` moves the joined file instead of
    copying it, so a large upload is written once.
    """

    def __init__(self, path, filename):
        super().__init__(
            stream=open(path, 'rb'),
            filename=filename,
            content_type='application/octet-stream',
            content_length=os.path.getsize(path),
        )
        self._path = path

    def save(self, dst, buffer_size=None):
        self.close()
        shutil.move(self._path, dst)


def _load_finalize_metadata(session):
    """Decode the session's stored finalize metadata, {} when unusable."""
    try:
        metadata = json.loads(session.finalize_metadata or '{}') or {}
    except (TypeError, ValueError):
        metadata = {}
    return metadata if isinstance(metadata, dict) else {}


def _upload_metadata_from_request():
    """The upload form fields and quota decision to remember for the job.

    Runs in the request because the job later has neither the multipart form
    nor the request's authentication/token context. The browser's IANA zone is
    recorded here too, while the request still knows it.
    """
    from src.services.recording_ingestion import upload_recorded_in_app
    form = request.form.to_dict()
    recorded_in_app = upload_recorded_in_app(current_user, request.form)
    client_timezone = form.get('client_timezone')
    if client_timezone:
        from src.utils.timezones import record_browser_timezone
        record_browser_timezone(current_user, client_timezone)
    return form, recorded_in_app


def _session_join_fields(session):
    """(group, index, count) for a join session, else None.

    A new session stored its full form in finalize_metadata; once it ends
    that metadata is cleared, so the retry's request form is the fallback
    (which also covers sessions from before ``join_group`` was saved).
    """
    from src.services.upload_join import parse_join_fields, JoinError

    sources = []
    metadata = _load_finalize_metadata(session)
    stored_form = metadata.get('form')
    if isinstance(stored_form, dict):
        sources.append(stored_form)
    try:
        sources.append(request.form.to_dict())
    except RuntimeError:
        pass
    for source in sources:
        try:
            parsed = parse_join_fields(source)
        except JoinError:
            continue
        if parsed and (not session.join_group or parsed[0] == session.join_group):
            return parsed
    if not session.join_group:
        return None
    # The group is known but its form is gone (or incomplete): recover the
    # count from the parts, the saved column or the request when possible.
    from src.models.upload_join import UploadJoinPart
    parts = UploadJoinPart.query.filter_by(user_id=session.user_id, group_id=session.join_group).all()
    total = parts[0].part_count if parts else (session.join_count or 0)
    index = 0
    try:
        raw_index = request.form.get('join_index')
        if raw_index is not None and str(raw_index).strip().lstrip('-').isdigit():
            index = int(str(raw_index).strip())
    except RuntimeError:
        pass
    return session.join_group, index, total


def _is_join_session(session):
    if session.join_group:
        return True
    if session.finalized_recording_id:
        return False
    return _session_join_fields(session) is not None


def _join_pending_body(user_id, join, *, replayed=False):
    from src.services.upload_join import received_count
    group, index, count = join
    body = {
        'join_pending': True,
        'join_group': group,
        'join_index': index,
        'received': received_count(user_id, group),
        'total': count,
    }
    if replayed:
        body['idempotent_replay'] = True
    return body


@recording_sessions_bp.route('/upload/session/<string:session_id>/finalize-upload', methods=['POST'])
@login_required
def finalize_sliced_upload(session_id):
    """Reassemble a sliced file upload and ingest it.

    The body is the same multipart form ``POST /upload`` takes, minus the
    file part: the bytes come from the session's slices instead. A non-join
    upload's response exposes the placeholder recording id as ``id``, exactly
    as that endpoint's response does; its job fills that row. A join part
    answers with ``join_pending`` and a recording-less job stores the part,
    creating the joined recording when its part completes the group.

    Ingestion is deferred: the request claims the session, stores the form
    (and for a join part its group) on the session and enqueues an
    ``ingest_upload`` job, then answers immediately. The job byte-joins the
    slices and runs the ordinary upload pipeline (hash, duplicate detection,
    probe, conversion, storage, tags/folder and the transcription kickoff),
    so no request thread is held for the hashing, probing or conversion.
    Concurrent calls are claimed atomically so only one of them creates a
    recording (or join job). A retry replays the placeholder, or for a join
    part re-enqueues the recording-less job while it is finalizing and
    reports the group's joined recording once it exists.

    The session is claimed BEFORE its directory is read, because a slice
    POST still in flight would otherwise be able to land between the
    listing and the join, and the ingested file would be a prefix of the
    user's. What the slices weigh together is checked against the size
    declared at create, so a short or missing slice fails loudly instead
    of ingesting as a truncated recording.

    A session already ``finalizing`` is claimable again only when its
    placeholder is missing and its heartbeat is stale (see
    :func:`_ingest_abandoned_after_seconds`): with a recording id there is
    nothing to recover, and the retry replays that recording instead.
    """
    session = db.session.get(RecordingSession, session_id)
    err = _ensure_owned(session)
    if err is not None:
        return err

    if not session.is_sliced_upload:
        return jsonify({
            **api_error('session_is_recorder'),
        }), 409

    if session.status == 'finalized':
        return _replay_sliced_upload_response(session)

    # A deferred finalize already answered with a placeholder: a retry
    # replays it, whether the job is still running or has finished. Before
    # the placeholder exists there is nothing to replay.
    if session.status == 'finalizing' and session.finalized_recording_id:
        return _replay_sliced_upload_response(session)

    # A join part has no placeholder recording. While finalizing, its retry
    # discovers a joined recording or re-enqueues the recording-less job.
    if session.status == 'finalizing' and _is_join_session(session):
        return _replay_sliced_upload_response(session)

    if session.status not in ('recording', 'finalizing'):
        return jsonify({
            **api_error('session_cannot_finalize', status=session.status),
        }), 409

    # An invalid join form is refused here with the same answer ingest would
    # give, before the session is claimed.
    from src.services.upload_join import parse_join_fields, lock_group, JoinError
    try:
        join = parse_join_fields(request.form)
    except JoinError as e:
        return jsonify({'error': str(e)}), 400

    join_payload = None
    if join:
        form, recorded_in_app = _upload_metadata_from_request()
        join_payload = json.dumps({'form': form, 'recorded_in_app': recorded_in_app})

    now = datetime.utcnow()
    abandoned_before = now - timedelta(seconds=_ingest_abandoned_after_seconds())
    claim_values = {'status': 'finalizing', 'last_seen_at': now}
    if join:
        group_row = lock_group(current_user.id, join[0], join[2])
        if group_row.discarded_at is not None:
            db.session.rollback()
            _abort_join_session(session.id)
            return jsonify(api_error('join_group_discarded')), 409
        claim_values['join_group'] = join[0]
        claim_values['join_count'] = join[2]
        claim_values['finalize_metadata'] = join_payload
    claimed = db.session.query(RecordingSession).filter(
        RecordingSession.id == session.id,
        db.or_(
            RecordingSession.status == 'recording',
            db.and_(
                RecordingSession.status == 'finalizing',
                RecordingSession.last_seen_at < abandoned_before,
            ),
        ),
    ).update(claim_values, synchronize_session=False)
    if not claimed:
        db.session.rollback()
        return jsonify(api_error('session_already_finalizing')), 409
    db.session.commit()
    db.session.expire(session)

    dir_path = _session_dir(session.id)
    slice_paths = session_chunk_paths(dir_path)
    try:
        slice_bytes = sum(os.path.getsize(p) for p in slice_paths)
    except OSError:
        slice_bytes = 0
    if not slice_paths or slice_bytes != session.upload_total_bytes:
        message = (
            f'Reassembled {slice_bytes} bytes from {len(slice_paths)} slices, '
            f'expected {session.upload_total_bytes}'
        )
        if join:
            _fail_sliced_join_upload(session, message, join[0])
        else:
            _fail_sliced_upload(session, message)
        return jsonify({
            **api_error('slice_size_mismatch'),
            'received_bytes': slice_bytes,
            'expected_bytes': session.upload_total_bytes,
        }), 409

    if join:
        return _finalize_sliced_join_into_job(session, join)
    return _finalize_sliced_into_ingest_job(session)


def _finalize_sliced_join_into_job(session, join, replayed=False):
    """Enqueue the recording-less ingest job for one join part.

    The request has no recording to hand back: the joined recording is
    created by whichever part completes the group, and the client discovers
    it through GET /upload/join/<group> or its own history. The job carries
    only the session id; the form and group are on the session row.
    """
    group, index, count = join
    from src.services.upload_join import lock_group
    session_id = session.id
    user_id = session.user_id
    group_row = lock_group(user_id, group, count)
    if group_row.discarded_at is not None:
        db.session.rollback()
        _abort_join_session(session_id)
        return jsonify(api_error('join_group_discarded')), 409
    live = (RecordingSession.query
            .filter_by(id=session_id, user_id=user_id)
            .populate_existing()
            .first())
    if (live is None or live.status != 'finalizing'
            or (live.join_group is not None and live.join_group != group)):
        status = live.status if live is not None else 'aborted'
        db.session.rollback()
        return jsonify({
            **api_error('session_cannot_finalize', status=status),
        }), 409
    if live.join_group is None:
        live.join_group = group
    if live.join_count is None:
        live.join_count = count
    if group_row.part_count is None:
        group_row.part_count = count
    body = _join_pending_body(user_id, join, replayed=replayed)
    try:
        # Enqueue in this transaction so the group lock still held here
        # serialises the job insert with a discard: the job row and the
        # session updates commit atomically before a discard can win.
        job_queue.enqueue(
            user_id=session.user_id,
            recording_id=None,
            job_type='ingest_upload',
            params={'session_id': session.id},
            is_new_upload=True,
            _in_transaction=True,
        )
        # A patched/replayed enqueue may not have committed the caller's
        # transaction; committing here also releases the group lock.
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Could not enqueue ingest job for join part session {session.id}: {e}")
        return jsonify({
            **body,
            'queue_error': unexpected_error_body(e)['error'],
        }), 500
    return jsonify(body), 202


def _finalize_sliced_into_ingest_job(session):
    """Create the placeholder Recording and enqueue the deferred ingest.

    The body of the response is the placeholder's dict, which carries the
    ``id`` the client contract requires; the job fills in the same row, so
    that id never changes. The form travels on the session because the job
    runs after the request is gone. Duplicate detection, the storage quota
    reservation, title/date resolution, tags, folder shares, conversion,
    storage and the transcription kickoff all still run in the ordinary
    pipeline, just off the request thread.
    """
    form, recorded_in_app = _upload_metadata_from_request()
    from src.services.recording_create import new_recording
    recording = new_recording(
        current_user.id,
        source='upload',
        status='STITCHING',
        original_filename=session.upload_filename,
        title=(form.get('title') or '').strip() or None,
        mime_type=session.mime_type,
        # Set up front so the sidebar sorts the placeholder into place
        # instead of leaving it at the bottom until ingestion runs.
        meeting_date=session.created_at,
        file_size=0,
    )
    db.session.flush()

    session.finalized_recording_id = recording.id
    session.finalize_metadata = json.dumps({
        'form': form,
        'recorded_in_app': recorded_in_app,
    })
    session.last_seen_at = datetime.utcnow()
    db.session.commit()

    try:
        job_queue.enqueue(
            user_id=current_user.id,
            recording_id=recording.id,
            job_type='ingest_upload',
            params={'session_id': session.id},
            is_new_upload=True,
        )
    except Exception as e:
        # Leave the placeholder and the finalizing session in place: the
        # client's retry replays and re-enqueues for the same recording.
        current_app.logger.error(
            f"Could not enqueue ingest job for sliced upload session {session.id}: {e}")
        return jsonify({
            **recording.to_dict(viewer_user=current_user),
            'queue_error': unexpected_error_body(e)['error'],
        }), 500

    return jsonify(recording.to_dict(viewer_user=current_user)), 202


class SlicedUploadIngestError(Exception):
    """A deferred sliced upload's ingestion failed; the job must not retry.

    The slices are removed, and the session and its placeholder recording
    are marked failed, before this is raised on the failure branches that
    own those rows, so retrying the job could only repeat the same failure
    without the source bytes. A job whose rows changed underneath raises it
    without touching them, for the same no-retry reason.
    """

    permanent = True


def _conditional_session_update(session_id, criteria, values):
    """Conditional update of one session, retrying a SQLite busy snapshot."""
    from sqlalchemy.exc import OperationalError
    attempts = 0
    while True:
        try:
            updated = db.session.query(RecordingSession).filter(
                RecordingSession.id == session_id, *criteria,
            ).update(values, synchronize_session=False)
            db.session.commit()
            return updated
        except OperationalError as e:
            db.session.rollback()
            if 'locked' in str(e).lower() and attempts < 100:
                attempts += 1
                time.sleep(min(0.01 * attempts, 0.05))
                continue
            raise


def _complete_sliced_upload_session(session, finalized_recording_id=None):
    """Mark a session finalized and reclaim its directory.

    The update is conditional on the session still finalizing: a group
    discard that aborted the session while its job was running must not be
    overwritten by the job's late completion.
    """
    session_id = session.id
    now = datetime.utcnow()
    values = {
        'status': 'finalized',
        'finalized_at': now,
        'last_seen_at': now,
        'upload_filename': None,
        'finalize_metadata': None,
    }
    if finalized_recording_id is not None:
        values['finalized_recording_id'] = finalized_recording_id
    completed = _conditional_session_update(
        session_id, (RecordingSession.status == 'finalizing',), values)
    db.session.expire(session)
    if completed:
        _remove_session_dir(session_id)
    return bool(completed)


def run_sliced_upload_ingest(session_id, recording_id):
    """Deferred half of a non-join sliced upload finalize.

    Called by the ``ingest_upload`` job. Reassembles the slices, runs the
    ordinary upload pipeline into the placeholder created by the request,
    and on success marks the session finalized and removes its directory.
    On failure it marks the session and the placeholder failed and removes
    the slices, then raises :class:`SlicedUploadIngestError`, which the job
    queue reports once without retrying.
    """
    from src.models import User

    session = db.session.get(RecordingSession, session_id)
    if session is None:
        raise SlicedUploadIngestError(f'recording session {session_id} not found')
    recording = db.session.get(Recording, recording_id)
    if recording is None:
        # A canceled upload deleted the placeholder. Settle the session here
        # so its slices are removed now instead of waiting for the TTL sweep.
        _fail_sliced_upload(session, f'recording {recording_id} not found')
        raise SlicedUploadIngestError(f'recording {recording_id} not found')
    if (session.finalized_recording_id != recording.id
            or session.user_id != recording.user_id):
        # The job queue refuses this before calling, so reaching it means the
        # rows changed underneath: touch neither of them.
        raise SlicedUploadIngestError(
            f'recording session {session_id} does not belong to recording {recording.id}')

    if session.status in ('finalized', 'aborted', 'expired', 'failed'):
        # A duplicate job, or one delivered after a retry already failed.
        return
    if session.status != 'finalizing':
        raise SlicedUploadIngestError(
            f'recording session {session_id} is {session.status}, not finalizing')

    if recording.status != 'STITCHING':
        # Ingestion committed but the session update did not (a crash
        # between them): the recording is already filled, so only the
        # session state and the slices are left to settle.
        _complete_sliced_upload_session(session, recording.id)
        return

    metadata = {}
    try:
        metadata = json.loads(session.finalize_metadata or '{}') or {}
    except (TypeError, ValueError):
        metadata = {}
    form = metadata.get('form') if isinstance(metadata.get('form'), dict) else {}
    recorded_in_app = bool(metadata.get('recorded_in_app'))

    dir_path = _session_dir(session.id)
    slice_paths = session_chunk_paths(dir_path)
    slice_bytes = sum(os.path.getsize(p) for p in slice_paths)
    if not slice_paths or slice_bytes != session.upload_total_bytes:
        message = (f'Reassembled {slice_bytes} bytes from {len(slice_paths)} slices, '
                   f'expected {session.upload_total_bytes}')
        _fail_sliced_upload(session, message, recording)
        raise SlicedUploadIngestError(message)

    owner = db.session.get(User, session.user_id)
    if owner is None:
        message = f'owner {session.user_id} of recording session {session.id} no longer exists'
        _fail_sliced_upload(session, message, recording)
        raise SlicedUploadIngestError(message)

    joined_path = os.path.join(dir_path, 'joined.bin')
    with _ingest_heartbeat(session.id):
        try:
            byte_join(slice_paths, joined_path)
        except OSError as e:
            current_app.logger.error(f"Could not join slices for session {session.id}: {e}")
            message = f'Could not reassemble slices: {e}'
            _fail_sliced_upload(session, message, recording)
            raise SlicedUploadIngestError(message)

        from src.api.recordings import ingest_uploaded_recording
        result = ingest_uploaded_recording(
            owner=owner,
            uploaded_file=ReassembledUpload(joined_path, session.upload_filename),
            form=form,
            original_filename=session.upload_filename,
            existing_recording=recording,
            recorded_in_app=recorded_in_app,
        )

    response, status = result if isinstance(result, tuple) else (result, 200)
    if 200 <= status < 300:
        body = response.get_json(silent=True) or {}
        filled_id = body.get('id') or recording.id
        if filled_id != recording.id:
            # The pipeline answered with another recording (a duplicate
            # replay or a retry's claim). The placeholder was never filled,
            # so it is removed rather than left in STITCHING forever.
            current_app.logger.warning(
                f"Sliced upload session {session.id} ingested into recording {filled_id}, "
                f"not its placeholder {recording.id}")
            from src.services.recording_deletion import delete_attachment_files
            delete_attachment_files(recording)
            db.session.delete(recording)
            db.session.commit()
        _complete_sliced_upload_session(session, filled_id)
        return

    body = response.get_json(silent=True) or {}
    if status == 409 and body.get('code') == 'upload_in_progress':
        # A claim left by a worker that died inside its window. The file is
        # fine, so the pending rows stay and a later job can ingest it.
        raise SlicedUploadIngestDeferred(
            body.get('error') or 'Upload is still being stored')
    if status == 409 and body.get('code') == 'upload_canceled':
        # The browser canceled before the store. The placeholder was never
        # announced, so it goes rather than staying in the library FAILED;
        # the session still fails so its slices are reclaimed.
        from src.api.recordings import get_storage_service
        from src.services.upload_cancel import discard_unannounced_recording
        discard_unannounced_recording(recording, get_storage_service())
        _fail_sliced_upload(session, body.get('error') or 'Upload canceled')
        return
    message = body.get('error') or f'Ingestion rejected the upload (HTTP {status})'
    _fail_sliced_upload(session, message, recording)
    raise SlicedUploadIngestError(message)


def _discard_join_parts(user_id, group):
    """Remove a failed group's unclaimed parts and their media, best effort."""
    if not group:
        return 0
    from src.services.upload_join import discard_group
    try:
        return discard_group(user_id, group)
    except Exception as e:
        db.session.rollback()
        current_app.logger.warning(f"Could not discard join group {group}: {e}")
        return 0


def _fail_sliced_join_upload(session, message, group=None, count=None):
    """Mark a join part failed, reclaim its slices and drop the group parts.

    Like :func:`_fail_sliced_upload` but for a recording-less join part:
    the session is the only row this request owns, and its update is
    conditional so a group discard that already aborted it stands. Returns
    whether the session row was updated.
    """
    from src.services.upload_join import parse_join_fields, remember_group_count, JoinError
    session_id = session.id
    user_id = session.user_id
    group = group or session.join_group
    declared = count if count is not None else session.join_count
    if not declared and group:
        try:
            metadata = json.loads(session.finalize_metadata or '{}') or {}
            form = metadata.get('form') if isinstance(metadata, dict) else None
            parsed = parse_join_fields(form) if isinstance(form, dict) else None
            if parsed and parsed[0] == group:
                declared = parsed[2]
        except (TypeError, ValueError, JoinError):
            pass
    now = datetime.utcnow()
    updated = _conditional_session_update(
        session_id,
        (RecordingSession.status.in_(('recording', 'finalizing')),),
        {
            'status': 'failed',
            'error_message': message,
            'last_seen_at': now,
            'upload_filename': None,
            'finalize_metadata': None,
        },
    )
    db.session.expire(session)
    if updated:
        _remove_session_dir(session_id)
    if group:
        try:
            remember_group_count(user_id, group, declared)
        except Exception as e:
            db.session.rollback()
            current_app.logger.warning(
                f"Could not remember join group {group} count: {e}")
        _discard_join_parts(user_id, group)
    return bool(updated)


def run_sliced_join_ingest(session_id, user_id=None):
    """Deferred half of a join part's sliced upload finalize.

    Called by a recording-less ``ingest_upload`` job. Byte-joins the
    session's slices and runs the ordinary upload pipeline for one join
    part: the ordinary join path stores the part and, when it completes
    the group, creates the joined recording. On success the session is
    finalized (with the joined recording id only for the part that created
    it, whose job owns no other record of it). On failure the session and
    the group are cleaned up and :class:`SlicedUploadIngestError` raised so
    the job fails without retrying. A duplicate job delivered after the
    session ended does nothing.
    """
    from src.models import User
    from src.services.upload_join import (
        parse_join_fields, joined_recording, group_is_discarded, active_join_session,
        JoinError,
    )

    session = db.session.get(RecordingSession, session_id)
    if session is None:
        raise SlicedUploadIngestError(f'recording session {session_id} not found')
    if user_id is not None and session.user_id != user_id:
        raise SlicedUploadIngestError(
            f'recording session {session_id} does not belong to user {user_id}')
    if not session.is_sliced_upload:
        raise SlicedUploadIngestError(
            f'recording session {session_id} is not a sliced upload')
    if session.status in ('finalized', 'aborted', 'expired', 'failed'):
        return
    if session.status != 'finalizing':
        raise SlicedUploadIngestError(
            f'recording session {session_id} is {session.status}, not finalizing')

    metadata = _load_finalize_metadata(session)
    form = metadata.get('form') if isinstance(metadata.get('form'), dict) else {}
    recorded_in_app = bool(metadata.get('recorded_in_app'))
    try:
        parsed_join = parse_join_fields(form)
    except JoinError:
        parsed_join = None
    group = session.join_group or (parsed_join[0] if parsed_join else None)
    declared_count = parsed_join[2] if parsed_join else session.join_count

    def fail(message):
        updated = _fail_sliced_join_upload(session, message, group, declared_count)
        if updated:
            raise SlicedUploadIngestError(message)

    if not group or parsed_join is None or parsed_join[0] != group:
        fail(f'recording session {session_id} has no valid join fields')
        return

    existing = joined_recording(session.user_id, group)
    if existing is not None:
        # A retried job whose group was completed meanwhile: no byte-join
        # or part store is needed, only the session state and directory.
        if not _complete_sliced_upload_session(session, existing.id):
            _remove_session_dir(session.id)
        return

    if group_is_discarded(session.user_id, group):
        # The dialog discarded the group before this job stored its part.
        _abort_join_session(session.id)
        return

    dir_path = _session_dir(session.id)
    slice_paths = session_chunk_paths(dir_path)
    try:
        slice_bytes = sum(os.path.getsize(p) for p in slice_paths)
    except OSError as e:
        current_app.logger.error(f"Could not inspect slices for session {session.id}: {e}")
        fail(f'Could not reassemble slices: {e}')
        return
    if not slice_paths or slice_bytes != session.upload_total_bytes:
        message = (f'Reassembled {slice_bytes} bytes from {len(slice_paths)} slices, '
                   f'expected {session.upload_total_bytes}')
        fail(message)
        return

    owner = db.session.get(User, session.user_id)
    if owner is None:
        fail(f'owner {session.user_id} of recording session {session.id} no longer exists')
        return

    joined_path = os.path.join(dir_path, 'joined.bin')
    with active_join_session(session.id, session.user_id, group), \
            _ingest_heartbeat(session.id):
        try:
            byte_join(slice_paths, joined_path)
        except OSError as e:
            current_app.logger.error(f"Could not join slices for session {session.id}: {e}")
            fail(f'Could not reassemble slices: {e}')
            return

        from src.api.recordings import ingest_uploaded_recording
        result = ingest_uploaded_recording(
            owner=owner,
            uploaded_file=ReassembledUpload(joined_path, session.upload_filename),
            form=form,
            original_filename=session.upload_filename,
            recorded_in_app=recorded_in_app,
        )

    response, status = result if isinstance(result, tuple) else (result, 200)
    if 200 <= status < 300:
        body = response.get_json(silent=True) or {}
        if not _complete_sliced_upload_session(session, body.get('id')):
            _remove_session_dir(session_id)
        return

    body = response.get_json(silent=True) or {}
    if status == 409 and body.get('code') == 'join_group_discarded':
        # The dialog discarded the group while this worker was ingesting;
        # the discard already aborted the session and removed its slices.
        db.session.expire(session)
        current = db.session.get(RecordingSession, session_id)
        if current is None or current.status != 'finalizing':
            _remove_session_dir(session_id)
        return
    if status == 409 and body.get('code') == 'upload_in_progress':
        # A claim left by a worker that died inside its window. The file is
        # fine, so the pending session stays finalizing for a later attempt.
        raise SlicedUploadIngestDeferred(
            body.get('error') or 'Upload is still being stored')
    if status == 409 and body.get('code') == 'upload_canceled':
        _fail_sliced_join_upload(session, body.get('error') or 'Upload canceled',
                                 group, declared_count)
        return
    message = body.get('error') or f'Ingestion rejected the upload (HTTP {status})'
    fail(message)


def _replay_sliced_upload_response(session):
    """Answer a retry of a finalize whose response the client lost.

    Without this, a lost response costs the user the whole upload again:
    the slices are gone and the session can no longer be finalized, so
    the client would start over on a file it already delivered in full.
    While the placeholder is still ``STITCHING`` the job may have been lost
    with the process that queued it, so the replay enqueues it again; the
    queue dedupes an active job, making the replay safe.

    A join part has no placeholder of its own. Its replay reports the
    joined recording when the group has one (completing a still-finalizing
    session), or answers ``join_pending``; while finalizing it re-enqueues
    the recording-less job, and once finalized it does not enqueue again.
    """
    existing = (db.session.get(Recording, session.finalized_recording_id)
                if session.finalized_recording_id else None)
    if existing is not None and existing.user_id != current_user.id:
        existing = None

    if _is_join_session(session):
        from src.services.upload_join import joined_recording
        join = _session_join_fields(session)
        if join is not None:
            if existing is None:
                existing = joined_recording(current_user.id, join[0])
            if existing is None:
                if session.status == 'finalizing':
                    return _finalize_sliced_join_into_job(session, join, replayed=True)
                return jsonify(_join_pending_body(
                    current_user.id, join, replayed=True)), 202
            if existing.user_id != current_user.id:
                return jsonify({
                    **api_error('session_recording_gone'),
                }), 409
            if session.status == 'finalizing':
                _complete_sliced_upload_session(session, existing.id)
            response_data = existing.to_dict(viewer_user=current_user)
            response_data['idempotent_replay'] = True
            return jsonify(response_data), 202

    if existing is None or existing.user_id != current_user.id:
        return jsonify({
            **api_error('session_recording_gone'),
        }), 409
    if existing.status == 'STITCHING':
        try:
            job_queue.enqueue(
                user_id=current_user.id,
                recording_id=existing.id,
                job_type='ingest_upload',
                params={'session_id': session.id},
                is_new_upload=True,
            )
        except Exception as e:
            current_app.logger.error(
                f"Could not re-enqueue ingest job for sliced upload session {session.id}: {e}")
            return jsonify({
                **existing.to_dict(viewer_user=current_user),
                'queue_error': unexpected_error_body(e)['error'],
            }), 500
    response_data = existing.to_dict(viewer_user=current_user)
    response_data['idempotent_replay'] = True
    return jsonify(response_data), 202


def _fail_sliced_upload(session, message, recording=None):
    """Mark a sliced upload failed and reclaim its slices.

    The slices cannot be reused: finalize only accepts a session still in
    ``recording``, and no sweep collects a terminal one, so leaving them
    behind leaks the whole file until an operator notices. Which is the
    worst possible moment, the common cause being a full disk.

    ``recording`` is the placeholder of a deferred finalize. Ingestion
    failed after the request had already answered with its id, so the row is
    marked failed with the message the ordinary upload path would have
    returned to the client.

    The session update is conditional on it still recording or finalizing,
    so a late failure cannot overwrite a discard that already aborted it.
    """
    session_id = session.id
    recording_id = recording.id if recording is not None else None
    now = datetime.utcnow()
    updated = db.session.query(RecordingSession).filter(
        RecordingSession.id == session_id,
        RecordingSession.status.in_(('recording', 'finalizing')),
    ).update({
        'status': 'failed',
        'error_message': message,
        'last_seen_at': now,
        'upload_filename': None,
        'finalize_metadata': None,
    }, synchronize_session=False)
    db.session.expire(session)
    if recording_id is not None:
        # The ingest may have deleted the row itself (a canceled upload),
        # so re-read it instead of writing to a detached instance.
        recording = db.session.get(Recording, recording_id)
        if recording is not None:
            from src.services.recording_outcome import mark_failed
            mark_failed(recording, message)
    db.session.commit()
    if updated:
        _remove_session_dir(session_id)


@recording_sessions_bp.route('/upload/session/<string:session_id>', methods=['DELETE'])
@login_required
def abort_session(session_id):
    """Abort an in-progress session and clean up its on-disk chunks.

    If the session has already finalized, this returns 409; finalized
    sessions are owned by the stitch or ingest worker, not the user. A
    sliced upload that is finalizing is refused too: its job reads the
    slices, so removing them would fail the ingestion under way.
    """
    session = db.session.get(RecordingSession, session_id)
    err = _ensure_owned(session)
    if err is not None:
        return err

    if session.status == 'finalized':
        return jsonify(api_error('session_already_finalized')), 409

    if session.status == 'finalizing' and session.is_sliced_upload:
        return jsonify(api_error('session_finalizing')), 409

    session.status = 'aborted'
    session.last_seen_at = datetime.utcnow()
    session.upload_filename = None
    session.finalize_metadata = None
    db.session.commit()

    # Best-effort directory cleanup; if the dir is already gone or the FS
    # complains, the periodic cleanup job will catch it.
    _remove_session_dir(session_id)

    return ('', 204)


def _abort_join_session(session_id, now=None):
    """Abort one join part session and remove its slices. Commits."""
    now = now or datetime.utcnow()
    aborted = _conditional_session_update(
        session_id,
        (RecordingSession.status.in_(('recording', 'finalizing')),),
        {
            'status': 'aborted',
            'last_seen_at': now,
            'upload_filename': None,
            'finalize_metadata': None,
        },
    )
    if aborted:
        _remove_session_dir(session_id)
    return bool(aborted)



# --- Cleanup hook -----------------------------------------------------------

def _owns_finalized_recording(session):
    """True when the session's recording exists and belongs to the session's
    user. A session whose recording was deleted is expired, never stitched
    into whatever recording later received the same id (#505)."""
    if not session.finalized_recording_id:
        return False
    recording = db.session.get(Recording, session.finalized_recording_id)
    return recording is not None and recording.user_id == session.user_id


def cleanup_expired_sessions(app=None):
    """Reap sessions whose ``last_seen_at`` is older than the TTL.

    Called from APScheduler. The policy prioritises NOT losing a user's
    audio when they disappear mid-recording (crash, closed laptop, dropped
    connection):

    - ``recording`` with chunks on the books → **auto-finalize**: assemble
      what was uploaded and land it in the user's library (same path as a
      manual finalize), rather than discarding it.
    - ``recording`` with no chunks → expire and delete the empty directory.
    - a sliced file upload still ``recording`` → expire, whatever it holds:
      the user still has the original file, and its slices are a truncated
      container rather than a playable partial recording.

    Expiry claims the row conditionally, so a session that came back to
    life between the candidate query and the claim (a resumed upload, a
    finalize) keeps its files instead of having them swept.
    - ``finalizing`` (already has a placeholder recording) but never reached
      a terminal state → **re-enqueue** the job that finishes it, the stitch
      for a recorder session and the deferred ingest for a sliced upload
      (enqueue dedupes an already-active job). A finalizing join part has
      no placeholder: its group is on the session, so its recording-less
      ingest is re-enqueued instead. Bumping ``last_seen_at`` here naturally
      rate-limits this to once per TTL window.

    Returns the number of sessions acted on.
    """
    if app is None:
        from flask import current_app as _ca
        app = _ca._get_current_object()

    with app.app_context():
        cutoff = datetime.utcnow() - timedelta(hours=_ttl_hours())
        candidates = RecordingSession.query.filter(
            RecordingSession.last_seen_at < cutoff,
            RecordingSession.status.in_(('recording', 'finalizing')),
        ).all()

        finalized = rekicked = expired = 0
        for s in candidates:
            try:
                if s.status == 'recording' and (s.chunk_count or 0) > 0 and not s.is_sliced_upload:
                    recovered_rec, _enq_err = _finalize_session_into_stitch(
                        s, user_id=s.user_id, title=None,
                        metadata={'recovered': True},
                    )
                    if recovered_rec is None:
                        # A concurrent finalize claimed this session between
                        # the candidate query and now — nothing to do.
                        continue
                    finalized += 1
                    app.logger.info(
                        f"Auto-finalized abandoned recording session {s.id} "
                        f"({s.chunk_count} chunks) for user {s.user_id}"
                    )
                elif (s.status == 'finalizing' and s.is_sliced_upload
                      and s.join_group):
                    s.last_seen_at = datetime.utcnow()
                    db.session.commit()
                    # A join part has no placeholder recording; its job is
                    # recording-less and finds the session, group and form
                    # through the session row.
                    try:
                        job_queue.enqueue(user_id=s.user_id, recording_id=None,
                                          job_type='ingest_upload', params={'session_id': s.id},
                                          is_new_upload=True)
                        rekicked += 1
                        app.logger.info(f"Re-enqueued ingest_upload for stalled join session {s.id}")
                    except Exception as e:
                        app.logger.warning(f"Could not re-enqueue ingest_upload for join session {s.id}: {e}")
                elif s.status == 'finalizing' and _owns_finalized_recording(s):
                    s.last_seen_at = datetime.utcnow()
                    db.session.commit()
                    # A sliced upload's deferred ingest is its own job type;
                    # a recorder session re-runs the stitch. Enqueue dedupes
                    # an active job, so a stalled one is re-queued rather
                    # than run twice.
                    job_type = 'ingest_upload' if s.is_sliced_upload else 'stitch'
                    try:
                        # Literal job types: tests/test_reprocess_owner.py
                        # refuses a computed one outside reprocessing.py.
                        if s.is_sliced_upload:
                            job_queue.enqueue(user_id=s.user_id, recording_id=s.finalized_recording_id,
                                              job_type='ingest_upload', params={'session_id': s.id},
                                              is_new_upload=True)
                        else:
                            job_queue.enqueue(user_id=s.user_id, recording_id=s.finalized_recording_id,
                                              job_type='stitch', params={'session_id': s.id},
                                              is_new_upload=True)
                        rekicked += 1
                        app.logger.info(f"Re-enqueued {job_type} for stalled session {s.id}")
                    except Exception as e:
                        app.logger.warning(f"Could not re-enqueue {job_type} for {s.id}: {e}")
                else:
                    # No chunks to save (or finalizing without a recording):
                    # nothing recoverable — expire and remove the directory.
                    claimed = db.session.query(RecordingSession).filter(
                        RecordingSession.id == s.id,
                        RecordingSession.status == s.status,
                        RecordingSession.last_seen_at < cutoff,
                    ).update({'status': 'expired', 'upload_filename': None, 'finalize_metadata': None},
                             synchronize_session=False)
                    db.session.commit()
                    if not claimed:
                        continue
                    _remove_session_dir(s.id, app)
                    expired += 1
            except Exception as e:
                app.logger.error(f"Cleanup failed for session {s.id}: {e}", exc_info=True)
                db.session.rollback()

        # Orphaned directories: a session dir whose DB row no longer exists
        # (wiped dev database, manual row deletion) is invisible to the
        # row-driven sweep above and lingers forever. Remove any directory
        # older than the TTL that has no matching RecordingSession row.
        orphans = 0
        try:
            root = _session_root()
            if os.path.isdir(root):
                cutoff_ts = cutoff.timestamp()
                for name in os.listdir(root):
                    path = os.path.join(root, name)
                    if not os.path.isdir(path):
                        continue
                    try:
                        if os.path.getmtime(path) >= cutoff_ts:
                            continue
                    except OSError:
                        continue
                    if db.session.get(RecordingSession, name) is None:
                        _remove_session_dir(name, app)
                        orphans += 1
        except Exception as e:
            app.logger.warning(f"Orphaned session-dir sweep failed: {e}")

        total = finalized + rekicked + expired + orphans
        if total:
            app.logger.info(
                f"Recording-session cleanup: {finalized} auto-finalized, "
                f"{rekicked} re-enqueued, {expired} expired, "
                f"{orphans} orphaned dir(s) removed"
            )
        return total


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes  # noqa: E402
_self, __getattr__ = module_attributes(__name__, 'DISABLE_BROWSER_RECORDING')
