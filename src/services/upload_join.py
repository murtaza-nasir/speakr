"""Joining several uploaded files into one recording.

The upload dialog sends each file with ``join_group`` (an id the browser
picks), ``join_index`` (its 0-based position) and ``join_count``. Each file
runs through the normal upload pipeline and is stored as an UploadJoinPart.
The request that completes the group claims every part in one conditional
UPDATE, so parallel or retried uploads can never join a group twice, creates
the recording from that request's upload options, and queues the existing
``merge`` job with the parts. The merge job joins the audio and queues one
transcription with the options the upload resolved.

Parts of a group that never completes (a closed tab, a failed part) are
removed by the hourly cleanup after PART_TTL_HOURS, or at once when the
dialog discards the group.

An UploadJoinGroup row serialises every state change of one (user, group)
pair. Locking it in the same transaction as the row changes removes the
check-then-act windows between discard, finalize, store, claim and create on
both SQLite and PostgreSQL; ``discarded_at`` tombstones a discarded group so
late work can never recreate a part or recording.
"""

import contextvars
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import uuid4

from flask import current_app
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError

from src.database import db
from src.models import Recording
from src.models.upload_join import UploadJoinGroup, UploadJoinPart
from src.utils.log_filters import loggable_error, loggable_locator

MAX_JOIN_PARTS = 20
PART_TTL_HOURS = 24
_GROUP_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')

# The join session whose worker is running in this context. The guards below
# check it so a part or recording is never written for a session that a group
# discard already aborted. A ContextVar keeps the facade's exact signature.
_active_join_session = contextvars.ContextVar('speakr_active_join_session', default=None)


class JoinError(ValueError):
    """An invalid join request. The message is safe to show."""


def parse_join_fields(form):
    """(group, index, count) from an upload form, None for a normal upload."""
    group = (form.get('join_group') or '').strip()
    if not group:
        return None
    if not _GROUP_RE.match(group):
        raise JoinError('Invalid join group.')
    try:
        index = int(form.get('join_index', ''))
        count = int(form.get('join_count', ''))
    except (TypeError, ValueError):
        raise JoinError('join_index and join_count must be integers.')
    if not 2 <= count <= MAX_JOIN_PARTS:
        raise JoinError(f'A joined recording takes between 2 and {MAX_JOIN_PARTS} files.')
    if not 0 <= index < count:
        raise JoinError('join_index is out of range.')
    return group, index, count


# --- per-group coordination --------------------------------------------------

def _sqlite_locked(error):
    return 'locked' in str(error).lower()


def lock_group(user_id, group, part_count=None):
    """Create the group row if needed, lock it and return it.

    Leaves the transaction open for the caller to commit or roll back. On
    SQLite a no-op UPDATE takes the database write lock; on PostgreSQL the
    row is selected FOR UPDATE. A SQLite snapshot that went stale while
    waiting is rolled back and retried so the caller sees a fresh state.
    Callers must not hold uncommitted writes when calling this.
    """
    now = datetime.utcnow()
    attempts = 0
    table = UploadJoinGroup.__table__
    while True:
        dialect = db.session.get_bind().dialect.name
        try:
            if dialect == 'sqlite':
                db.session.execute(
                    sqlite_insert(table).values(
                        user_id=user_id, group_id=group, part_count=part_count,
                        discarded_at=None, created_at=now,
                    ).on_conflict_do_nothing(index_elements=['user_id', 'group_id'])
                )
                # SQLite ignores an insert that hits the unique index without
                # taking the write lock; this no-op update takes it.
                db.session.execute(
                    table.update().where(
                        (table.c.user_id == user_id) & (table.c.group_id == group)
                    ).values(user_id=table.c.user_id)
                )
                query = UploadJoinGroup.query.filter_by(user_id=user_id, group_id=group)
            else:
                db.session.execute(
                    pg_insert(table).values(
                        user_id=user_id, group_id=group, part_count=part_count,
                        discarded_at=None, created_at=now,
                    ).on_conflict_do_nothing(index_elements=['user_id', 'group_id'])
                )
                query = (UploadJoinGroup.query
                         .filter_by(user_id=user_id, group_id=group)
                         .with_for_update())
            row = query.populate_existing().one()
            break
        except OperationalError as e:
            if dialect == 'sqlite' and _sqlite_locked(e) and attempts < 100:
                db.session.rollback()
                attempts += 1
                time.sleep(min(0.01 * attempts, 0.05))
                continue
            raise
    if part_count is not None and row.part_count is None:
        row.part_count = part_count
    return row


def group_is_discarded(user_id, group):
    """Whether the group was discarded (read-only)."""
    if not user_id or not group:
        return False
    row = (db.session.query(UploadJoinGroup.discarded_at)
           .filter(UploadJoinGroup.user_id == user_id,
                   UploadJoinGroup.group_id == group)
           .first())
    return bool(row and row[0] is not None)


@contextmanager
def active_join_session(session_id, user_id, group):
    """Bind the join session a worker is ingesting to this context."""
    token = _active_join_session.set((session_id, user_id, group))
    try:
        yield
    finally:
        _active_join_session.reset(token)


def _active_session_ok(user_id, group):
    """Whether this process is allowed to write for ``group``.

    Outside a join worker no session is bound, so writes are allowed (the
    direct upload path). Inside one the session row must still be finalizing
    and still belong to this group, read fresh from the database.
    """
    state = _active_join_session.get()
    if state is None:
        return True
    session_id, ctx_user, ctx_group = state
    if ctx_user != user_id or ctx_group != group:
        return False
    from src.models import RecordingSession
    row = (db.session.query(RecordingSession.id)
           .filter(RecordingSession.id == session_id,
                   RecordingSession.user_id == user_id,
                   RecordingSession.status == 'finalizing',
                   RecordingSession.join_group == group)
           .first())
    return row is not None


def join_write_blocked(user_id, group):
    """Whether a join write for this group must be refused."""
    return group_is_discarded(user_id, group) or not _active_session_ok(user_id, group)


def _delete_locator(storage, locator):
    if not locator:
        return True
    try:
        storage.delete(locator, missing_ok=True)
    except Exception as e:
        current_app.logger.warning(
            f"Could not delete join part media {loggable_locator(locator)}: "
            f"{loggable_error(e, locator)}")
        return False
    return True


def joined_recording(user_id, group):
    """The recording a group was already joined into, or None."""
    part = (UploadJoinPart.query
            .filter_by(user_id=user_id, group_id=group)
            .filter(UploadJoinPart.claimed_at.isnot(None))
            .first())
    if part is None or part.recording_id is None:
        return None
    return db.session.get(Recording, part.recording_id)


def received_count(user_id, group):
    return UploadJoinPart.query.filter_by(user_id=user_id, group_id=group).count()


def store_part(owner, join, filepath, *, original_filename, file_size, mime_type,
               duration, meeting_date, storage, now=None, trim_start=None, trim_end=None):
    """Store one uploaded part; a retried upload of the same part replaces it. Commits.

    Returns None when the group was discarded or the active join session is
    no longer valid (the uploaded media is removed again).
    """
    group, index, count = join
    now = now or datetime.utcnow()
    user_id = owner.id
    # Upload before taking the database lock: storage I/O must not block a
    # concurrent discard. The unique suffix avoids needing the part id first.
    key = storage.build_recording_key(original_filename, f'join-{uuid4().hex[:12]}', now=now)
    stored = storage.upload_local_file(filepath, key, content_type=mime_type, delete_source=True)
    locator = stored.locator
    previous_locator = None
    try:
        group_row = lock_group(user_id, group, count)
        if group_row.discarded_at is not None or not _active_session_ok(user_id, group):
            db.session.rollback()
            _delete_locator(storage, locator)
            return None
        part = (UploadJoinPart.query
                .filter_by(user_id=user_id, group_id=group, part_index=index)
                .populate_existing()
                .first())
        if part is not None and (part.claimed_at is not None or part.recording_id is not None):
            db.session.rollback()
            _delete_locator(storage, locator)
            return part
        previous_locator = part.audio_path if part is not None else None
        if part is None:
            part = UploadJoinPart(user_id=user_id, group_id=group, part_index=index, part_count=count)
            db.session.add(part)
        part.part_count = count
        part.audio_path = locator
        part.original_filename = original_filename
        part.file_size = file_size
        part.mime_type = mime_type
        part.audio_duration_seconds = duration
        part.trim_start = trim_start
        part.trim_end = trim_end
        part.meeting_date = meeting_date
        part.created_at = now
        group_row.part_count = count
        db.session.commit()
    except Exception:
        db.session.rollback()
        _delete_locator(storage, locator)
        raise

    if previous_locator and previous_locator != locator:
        _delete_locator(storage, previous_locator)
    return part


def claim_group(user_id, group, count):
    """Claim a complete group for joining; its parts in order, or None.

    None when parts are missing, another request claimed the group first, or
    the group was discarded (or the active join session ended). The claim is
    committed under the group lock and the lock released before returning, so
    a discard can run while the caller creates the recording.
    """
    group_row = lock_group(user_id, group, count)
    if group_row.discarded_at is not None or not _active_session_ok(user_id, group):
        db.session.rollback()
        return None
    parts = (UploadJoinPart.query
             .filter_by(user_id=user_id, group_id=group)
             .filter(UploadJoinPart.claimed_at.is_(None))
             .order_by(UploadJoinPart.part_index)
             .populate_existing()
             .all())
    if [p.part_index for p in parts] != list(range(count)):
        db.session.rollback()
        return None
    if any(p.part_count != count or not p.audio_path for p in parts):
        db.session.rollback()
        return None
    claimed = (UploadJoinPart.query
               .filter_by(user_id=user_id, group_id=group)
               .filter(UploadJoinPart.claimed_at.is_(None))
               .update({'claimed_at': datetime.utcnow()}, synchronize_session=False))
    if claimed != count:
        db.session.rollback()
        return None
    group_row.part_count = count
    db.session.commit()
    return parts


def _kept_seconds(part):
    """Seconds of this part that the merge keeps. None when the length is unknown."""
    full = part.audio_duration_seconds
    if not full:
        return full
    start = part.trim_start or 0
    end = full if part.trim_end is None else min(part.trim_end, full)
    return max(0.0, end - start)


def _joined_filename(first_name):
    stem = os.path.splitext(os.path.basename(first_name or 'recording'))[0] or 'recording'
    return f"{stem}.m4a"


def create_joined_recording(owner, parts, *, title=None, notes=None, folder=None, tags=(),
                            prompt_variables=None, transcribe_params=None, source='upload'):
    """Create the recording for a claimed group and queue the merge job. Commits.

    source is the processing_source of the upload the parts came from.
    Rechecks the group tombstone and the active join session under the group
    lock; when blocked it removes the claimed parts (rows and media) again and
    returns None. The merge job is enqueued after the group lock and the
    recording commit are released.
    """
    from src.services.job_queue import job_queue
    from src.services.recording_create import new_recording

    owner_id = owner.id
    if not parts:
        return None
    group = parts[0].group_id
    group_row = lock_group(owner_id, group)
    blocked = group_row.discarded_at is not None or not _active_session_ok(owner_id, group)

    fresh_parts = (UploadJoinPart.query
                   .filter_by(user_id=owner_id, group_id=group)
                   .filter(UploadJoinPart.claimed_at.isnot(None))
                   .order_by(UploadJoinPart.part_index)
                   .populate_existing()
                   .all())
    existing_id = next((p.recording_id for p in fresh_parts if p.recording_id is not None), None)
    if existing_id is not None:
        recording = db.session.get(Recording, existing_id)
        db.session.commit()
        return recording

    if blocked:
        rows = (UploadJoinPart.query
                .filter_by(user_id=owner_id, group_id=group)
                .filter(UploadJoinPart.recording_id.is_(None))
                .populate_existing()
                .all())
        locators = [p.audio_path for p in rows if p.audio_path]
        for p in rows:
            db.session.delete(p)
        db.session.commit()
        if locators:
            from src.services.storage import get_storage_service
            storage = get_storage_service()
            for locator in locators:
                _delete_locator(storage, locator)
        return None

    if not fresh_parts:
        db.session.rollback()
        return None

    now = datetime.utcnow()
    original_filename = _joined_filename(fresh_parts[0].original_filename)
    meeting_dates = [p.meeting_date for p in fresh_parts if p.meeting_date]
    durations = [_kept_seconds(p) for p in fresh_parts]
    # QUEUED: the merge job is queued below.
    recording = new_recording(
        owner_id,
        source=source,
        status='QUEUED',
        original_filename=original_filename,
        title=title,
        file_size=sum(p.file_size or 0 for p in fresh_parts),
        meeting_date=min(meeting_dates) if meeting_dates else now,
        mime_type='audio/mp4',
        audio_duration_seconds=sum(durations) if all(d for d in durations) else None,
        notes=notes,
        prompt_variables=prompt_variables,
        keep_audio_only=True,  # the merge produces audio only
    )
    if folder is not None:
        # The folder and its shares (#515)
        from src.services.folder_assign import assign_folder
        assign_folder(recording, folder)
    db.session.flush()
    from src.services.tag_apply import attach_tags
    attach_tags(recording, list(tags))
    for p in fresh_parts:
        p.recording_id = recording.id
    recording_id = recording.id
    part_ids = [p.id for p in fresh_parts]
    db.session.commit()

    try:
        job_queue.enqueue(
            user_id=owner_id,
            recording_id=recording_id,
            job_type='merge',
            params={'part_ids': part_ids, 'transcribe_params': transcribe_params},
            is_new_upload=True,
        )
    except Exception as e:
        current_app.logger.error(f"Join enqueue failed for recording {recording_id}: {e}")
        from src.services.recording_outcome import mark_failed
        mark_failed(recording, f"Processing failed: {e}")
        db.session.commit()
    return recording


def _delete_media(storage, part):
    if part.audio_path:
        try:
            storage.delete(part.audio_path, missing_ok=True)
        except Exception as e:
            current_app.logger.warning(f"Could not delete join part media {loggable_locator(part.audio_path)}: {loggable_error(e, part.audio_path)}")
            return False
        part.audio_path = None
    return True


def release_parts_media(parts, storage):
    """After a successful join: drop the parts' media, keep the rows. Commits."""
    for p in parts:
        _delete_media(storage, p)
    db.session.commit()


def remember_group_count(user_id, group, count):
    """Remember a group's declared part count without tombstoning it. Commits."""
    if not group:
        return
    row = lock_group(user_id, group, count if count else None)
    if count and row.part_count is None:
        row.part_count = count
    db.session.commit()


def discard_group(user_id, group, storage=None):
    """Remove a group's unjoined parts, for a join the dialog gave up. Commits.

    Used for automatic failure cleanup: it does not tombstone the group, so a
    new upload or retry of the same group stays possible.
    """
    lock_group(user_id, group)
    parts = (UploadJoinPart.query
             .filter_by(user_id=user_id, group_id=group)
             .filter(UploadJoinPart.claimed_at.is_(None))
             .populate_existing()
             .all())
    if not parts:
        db.session.rollback()
        return 0
    locators = [p.audio_path for p in parts if p.audio_path]
    for p in parts:
        db.session.delete(p)
    db.session.commit()
    if locators:
        if storage is None:
            from src.services.storage import get_storage_service
            storage = get_storage_service()
        for locator in locators:
            _delete_locator(storage, locator)
    return len(parts)


def discard_join_group(user_id, group):
    """Tombstone a discarded group, abort its join sessions and remove unclaimed parts.

    All row changes happen in one group-locked transaction. Returns
    ``(removed_parts, media_locators, aborted_session_ids)``; the caller
    removes directories and media after the commit. Claimed parts, joined
    recordings and job rows are left untouched.
    """
    from src.models import RecordingSession

    now = datetime.utcnow()
    group_row = lock_group(user_id, group, None)
    if group_row.discarded_at is None:
        group_row.discarded_at = now

    sessions = (RecordingSession.query
                .filter(RecordingSession.user_id == user_id,
                        RecordingSession.join_group == group,
                        RecordingSession.status.in_(('recording', 'finalizing')))
                .populate_existing()
                .all())
    aborted_ids = []
    for session in sessions:
        claimed = db.session.query(RecordingSession).filter(
            RecordingSession.id == session.id,
            RecordingSession.status.in_(('recording', 'finalizing')),
        ).update({
            'status': 'aborted',
            'last_seen_at': now,
            'upload_filename': None,
            'finalize_metadata': None,
        }, synchronize_session=False)
        if claimed:
            aborted_ids.append(session.id)

    parts = (UploadJoinPart.query
             .filter_by(user_id=user_id, group_id=group)
             .filter(UploadJoinPart.claimed_at.is_(None))
             .populate_existing()
             .all())
    locators = [p.audio_path for p in parts if p.audio_path]
    removed = len(parts)
    for p in parts:
        db.session.delete(p)
    db.session.commit()
    return removed, locators, aborted_ids


def cleanup_stale_parts(max_age_hours=PART_TTL_HOURS, storage=None):
    """Remove old parts and discard tombstones; returns how many rows went.

    Unjoined parts lose media and row. A joined part keeps its media while
    its recording is still being merged, and is otherwise removed too. A
    discarded group's tombstone is kept for the same TTL so late work is
    still refused, then deleted with the rest of the expired rows.
    """
    if storage is None:
        from src.services.storage import get_storage_service
        storage = get_storage_service()
    cutoff = datetime.utcnow() - timedelta(hours=max_age_hours)
    removed = 0
    for p in UploadJoinPart.query.filter(UploadJoinPart.created_at < cutoff).all():
        if p.claimed_at is not None and p.audio_path:
            rec = db.session.get(Recording, p.recording_id) if p.recording_id else None
            if rec is not None and rec.status == 'QUEUED' and not rec.audio_path:
                continue  # still waiting for its merge
        if not _delete_media(storage, p):
            continue
        db.session.delete(p)
        removed += 1
    removed += (UploadJoinGroup.query
                .filter(UploadJoinGroup.discarded_at.isnot(None),
                        UploadJoinGroup.discarded_at < cutoff)
                .delete(synchronize_session=False))
    db.session.commit()
    return removed
