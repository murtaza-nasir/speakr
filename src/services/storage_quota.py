"""Per-user storage quotas (#413).

Storage counts the owner's retained audio and attachments, including
attachments on recordings whose audio was removed. Sharing a recording
does not charge its recipients. `user.storage_quota_mb` is the
limit in megabytes (MiB); NULL means no limit.

Uploads are refused when they would go over the limit. A recording made in
the app is checked when it starts, never when it ends, so a recording in
progress is never lost to the quota. Its upload proves the check with the
recorder session opened at the start, which the upload uses up (#744); an
upload without one gets the normal check. Code that stores counted bytes calls
reserve_room in the transaction that inserts them, so two overlapping
uploads cannot both fit into the same free space (#509).
"""

import logging
import os
import shutil

from flask import current_app

from src.database import db

logger = logging.getLogger(__name__)

MB = 1024 * 1024
KIND_STORAGE_QUOTA_REACHED = 'storage.quota_reached'


def _mb(n):
    return f'{n / MB:,.1f} MB'


class StorageQuotaExceeded(Exception):
    def __init__(self, used_bytes, quota_bytes, file_bytes=0):
        self.used_bytes, self.quota_bytes, self.file_bytes = used_bytes, quota_bytes, file_bytes
        super().__init__(f"Storage quota exceeded: {used_bytes} used + {file_bytes} new > {quota_bytes}")

    def to_dict(self):
        return {
            'error': (f'This upload would exceed your storage quota: {_mb(self.used_bytes)} of '
                      f'{_mb(self.quota_bytes)} used, and the file is {_mb(self.file_bytes)}.'
                      if self.file_bytes else
                      f'Your storage quota is full: {_mb(self.used_bytes)} of {_mb(self.quota_bytes)} used.'),
            'code': 'storage_quota_exceeded',
            'used_bytes': self.used_bytes,
            'quota_bytes': self.quota_bytes,
            'file_bytes': self.file_bytes,
            'available_bytes': max(self.quota_bytes - self.used_bytes, 0),
        }

    def response(self):
        from flask import jsonify
        # 507 Insufficient Storage, as recording sessions return for their
        # in-progress cap.
        return jsonify(self.to_dict()), 507


def storage_total():
    """SQL aggregate over recordings, shared by quota checks and storage reports.

    Sum attachments per recording before adding the audio so that multiple
    files never multiply its size. The lookup uses the recording_id index.
    """
    from src.models import Recording, RecordingAttachment
    files = (db.select(db.func.sum(RecordingAttachment.file_size))
             .where(RecordingAttachment.recording_id == Recording.id)
             .correlate(Recording).scalar_subquery())
    audio = db.case((Recording.audio_deleted_at.is_(None), db.func.coalesce(Recording.file_size, 0)), else_=0)
    # PostgreSQL returns NUMERIC for sum(bigint). Keep bytes integral in JSON.
    return db.func.coalesce(db.cast(db.func.sum(audio + db.func.coalesce(files, 0)), db.BigInteger), 0)


def storage_used(user_id):
    from src.models import Recording
    return db.session.query(storage_total()).filter(Recording.user_id == user_id).scalar()


def quota_bytes(user):
    mb = getattr(user, 'storage_quota_mb', None)
    return int(mb) * MB if mb else None


def usage(user):
    """Used bytes, quota and percentage, for the account page and the API."""
    from src.services.budget import meter_level
    used = storage_used(user.id)
    quota = quota_bytes(user)
    return {
        'used_bytes': used,
        'quota_bytes': quota,
        'quota_mb': getattr(user, 'storage_quota_mb', None),
        'available_bytes': max(quota - used, 0) if quota else None,
        'percentage': round(used / quota * 100, 1) if quota else None,
        # The colour of the meter, with the levels of the budgets
        'level': meter_level(used, quota),
    }


def _session_root():
    upload_folder = current_app.config.get('UPLOAD_FOLDER') or '/data/uploads'
    return os.path.join(upload_folder, '_sessions')


def _session_dir(session_id):
    return os.path.join(_session_root(), session_id)


def _remove_session_dir(session_id, app=None):
    """Best-effort removal of a session's on-disk chunk directory."""
    logger = (app.logger if app is not None else current_app.logger)
    try:
        dir_path = _session_dir(session_id)
        if os.path.isdir(dir_path):
            shutil.rmtree(dir_path, ignore_errors=True)
    except Exception as e:
        logger.warning(f"Could not remove session dir {session_id}: {e}")


def recorder_session_reserves(user, session_id, use=False):
    """Whether `session_id` names a recorder session of `user` still open for
    chunks (#744). It was opened only below the quota (POST /upload/session),
    so the recording it belongs to is accepted whatever its size, once.

    With use=True the session is used up in the same step, by a conditional
    UPDATE: of two uploads naming one session only one is exempt. A used
    session is ended like an aborted one: its chunks are removed, since the
    recording reaches the server as one file. Commits.
    """
    if not isinstance(session_id, str) or not session_id or len(session_id) > 36:
        return False
    from datetime import datetime
    from src.models import RecordingSession
    query = RecordingSession.query.filter(
        RecordingSession.id == session_id,
        RecordingSession.user_id == user.id,
        RecordingSession.kind == 'recorder',
        RecordingSession.status == 'recording',
    )
    if not use:
        return db.session.query(query.exists()).scalar()
    used = query.update({
        RecordingSession.status: 'aborted',
        RecordingSession.last_seen_at: datetime.utcnow(),
        RecordingSession.finalize_metadata: None,
    }, synchronize_session=False)
    db.session.commit()
    if used != 1:
        return False
    try:
        _remove_session_dir(session_id)
    except Exception as e:
        logger.warning(f"Could not remove the chunks of used recorder session {session_id}: {e}")
    return True


def check_room(user, file_bytes=0):
    """Raise StorageQuotaExceeded when `file_bytes` more would go over the quota.

    With file_bytes=0 it asks whether anything new may start at all, which is
    the check for a recording about to begin: refused at or over the quota.
    """
    quota = quota_bytes(user)
    if quota is None:
        return
    used = storage_used(user.id)
    over = used >= quota if not file_bytes else used + int(file_bytes) > quota
    if over:
        raise StorageQuotaExceeded(used, quota, int(file_bytes or 0))
    resolve_notice(user)


def reserve_room(user, file_bytes):
    """check_room, with the user's quota held until the transaction ends (#509).

    The caller then adds the recording that holds file_bytes and commits;
    another reserve_room for the same user waits for that commit and counts
    the new recording. On SQLite the lock is the database write lock, taken
    by an UPDATE that changes nothing; elsewhere it is a row lock on the
    user (SELECT ... FOR UPDATE). Raises StorageQuotaExceeded with the lock
    still held: the caller rolls back.
    """
    if quota_bytes(user) is None:
        return
    from src.models import User
    if db.engine.dialect.name == 'sqlite':
        table = User.__table__
        db.session.execute(table.update().where(table.c.id == user.id)
                           .values(storage_quota_mb=table.c.storage_quota_mb))
    else:
        db.session.query(User.id).filter(User.id == user.id).with_for_update().scalar()
    check_room(user, file_bytes)


def raise_notice(user, exc, filename=None):
    """Tell the user a file was left out, once: the notice is a condition,
    resolved when there is room again."""
    try:
        from src.services.notifications import notify
        notify(KIND_STORAGE_QUOTA_REACHED, 'notifications.storageQuotaReached',
               user_ids=[user.id], level='warning', link='/account',
               params={'used_mb': exc.used_bytes // MB, 'quota_mb': exc.quota_bytes // MB,
                       'filename': filename or ''},
               dedupe_key=f'{KIND_STORAGE_QUOTA_REACHED}:{user.id}')
    except Exception as e:
        logger.warning('Could not raise the storage quota notification for user %s: %s', user.id, e)


def resolve_notice(user):
    try:
        from src.models import Notification
        if not Notification.query.filter_by(user_id=user.id, dedupe_key=f'{KIND_STORAGE_QUOTA_REACHED}:{user.id}',
                                            resolved_at=None).first():
            return
        from src.services.notifications import resolve
        resolve(f'{KIND_STORAGE_QUOTA_REACHED}:{user.id}', user_ids=[user.id])
    except Exception as e:
        logger.debug('Could not resolve the storage quota notification for user %s: %s', user.id, e)


def default_quota_mb():
    """The admin's default for new accounts (System Settings), or None."""
    try:
        from src.models import SystemSetting
        value = int(SystemSetting.get_setting('default_storage_quota_mb', 0) or 0)
        return value if value > 0 else None
    except Exception:
        return None
