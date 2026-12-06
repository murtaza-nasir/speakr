"""Creating a recording: the one place that builds a Recording row.

Every path that creates a recording calls new_recording: an upload through
the ingestion pipeline (POST /upload, the share target, API v1 uploads, the
voice recorder upload, sliced uploads and the file monitor), a joined
upload, a merge, a live-session finalize and a meeting bot's audio. Each path once built its own
Recording with its own defaults, and they drifted: the live-session
placeholder had its own title rule, a joined upload lost the source of the
upload, and a merge did not mark its audio-only output as audio only.

The shared rules held here:

- the owner, and no media yet (audio_path is set when the file is stored);
- the title rule of an upload (src/utils/titles.py): a typed title is kept
  and marked 'user', otherwise a placeholder from the file name, which the
  title step replaces with an AI title or the naming template;
- an initial status from recording_status.INITIAL_STATUSES;
- created_at from the model default and updated_at from the before_flush
  listener (src/services/recording_changes.py); no per-user rows, which
  are created when a user first changes a recording's state.

What differs between paths is passed as an argument: the status (an upload
waits as PENDING until its jobs are queued, a joined upload and a merge are
QUEUED with their merge job, a live session is STITCHING), the meeting date,
the file fields, and the fields only some paths have (the file hash and
trim range of an upload, the participants of a merge).

The recording is added to the session, not flushed. Its folder and tags
have their own owners: callers place it with folder_assign.assign_folder
before the first flush and tag it with tag_apply.attach_tags. Once the
recording is committed, the caller calls announce_created, the one sender
of recording.created.
tests/test_recording_create_owner.py fails when a module outside this one
constructs a Recording or sends recording.created;
tests/test_recording_create_paths.py drives every creation path through
the same checks.
"""
from sqlalchemy import inspect

from src.database import db
from src.models import Recording
from src.models.recording_status import INITIAL_STATUSES
from src.utils.titles import resolve_upload_title, upload_title_source

# Recording.processing_source of each creation path (the column is free
# text: tests and older rows have other values).
SOURCES = frozenset({
    'upload',               # the upload form, API v1 uploads, sliced uploads
    'share_target',         # the PWA share target
    'asr_voice_recorder',   # the API v1 voice recorder endpoint
    'auto_process',         # the file monitor
    'merge',                # a merge of recordings
    'recording_session',    # a live recording session
    'meeting_bot',          # a meeting bot's audio (src/services/meeting_bots/)
})


def new_recording(owner_id, *, source, status, original_filename, meeting_date, title=None,
                  mime_type=None, file_size=None, audio_duration_seconds=None, notes=None,
                  participants=None, prompt_variables=None, keep_audio_only=False,
                  file_hash=None, upload_trim_start=None, upload_trim_end=None):
    """Build a new recording of owner_id, add it to the session and return it.

    title is the title typed by the user, or None; original_filename names
    the placeholder when no title was typed. Raises ValueError for a status
    outside INITIAL_STATUSES, or without a file name.
    """
    if status not in INITIAL_STATUSES:
        raise ValueError(f"{status!r} is not an initial recording status")
    if not original_filename:
        raise ValueError("a new recording needs a file name for its placeholder title")
    recording = Recording(
        user_id=owner_id,
        audio_path=None,
        original_filename=original_filename,
        title=resolve_upload_title(title, original_filename),
        title_source=upload_title_source(title),
        status=status,
        processing_source=source,
        meeting_date=meeting_date,
        mime_type=mime_type,
        file_size=file_size,
        audio_duration_seconds=audio_duration_seconds,
        notes=notes,
        participants=participants,
        prompt_variables=prompt_variables,
        keep_audio_only=bool(keep_audio_only),
        file_hash=file_hash,
        upload_trim_start=upload_trim_start,
        upload_trim_end=upload_trim_end,
    )
    db.session.add(recording)
    return recording


def fill_recording(recording, *, original_filename, meeting_date, title=None,
                   mime_type=None, file_size=None, audio_duration_seconds=None, notes=None,
                   participants=None, prompt_variables=None, keep_audio_only=False,
                   file_hash=None, upload_trim_start=None, upload_trim_end=None):
    """Write the fields of new_recording onto a placeholder made by it earlier.

    A deferred sliced upload answers with a STITCHING placeholder before its
    file is read; the ingest job then fills that row with exactly what
    new_recording would have built for a single-shot upload (status PENDING).
    """
    if not original_filename:
        raise ValueError("a recording needs a file name for its placeholder title")
    recording.audio_path = None
    recording.original_filename = original_filename
    recording.title = resolve_upload_title(title, original_filename)
    recording.title_source = upload_title_source(title)
    # PENDING until enqueue_ingestion_jobs queues its first job, as an upload.
    recording.status = 'PENDING'
    recording.meeting_date = meeting_date
    recording.mime_type = mime_type
    recording.file_size = file_size
    recording.audio_duration_seconds = audio_duration_seconds
    recording.notes = notes
    recording.participants = participants
    recording.prompt_variables = prompt_variables
    recording.keep_audio_only = bool(keep_audio_only)
    recording.file_hash = file_hash
    recording.upload_trim_start = upload_trim_start
    recording.upload_trim_end = upload_trim_end
    return recording


def announce_created(recording):
    """Send recording.created for a new recording, once it is committed.

    Every creation path calls this after the commit that first stores the
    recording, so a webhook subscriber hears of every new recording once.
    Raises ValueError for a recording that is not yet in the database.
    """
    state = inspect(recording)
    if state.transient or state.pending:
        raise ValueError("recording.created is sent after the recording is committed")
    from src.services.webhook_dispatch import emit_recording_created
    emit_recording_created(recording)
