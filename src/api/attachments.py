"""Files on a recording. Only the owner can spend its storage quota."""

import os
from contextlib import ExitStack
from uuid import uuid4

from flask import Blueprint, abort, current_app, jsonify, request, send_file
from flask_login import current_user, login_required
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from werkzeug.exceptions import RequestEntityTooLarge

from src.database import db
from src.models import Recording, RecordingAttachment
from src.services import audit, recording_access, storage_quota
from src.services.public_shares import active_share_or_404, link_includes_attachments
from src.services.storage import get_storage_service
from src.utils import system_settings
from src.utils.filenames import clean_download_name, content_disposition, download_fallback_name, shorten_filename
from src.utils.localization import api_error, format_number
from src.utils.request_body import is_db_id
from src.utils.route_errors import internal_error

attachments_bp = Blueprint('attachments', __name__)
FILES = '/api/recordings/<int:recording_id>/attachments'
BINARY = 'application/octet-stream'


class _TooManyFiles(Exception):
    """The recording reached max_attachments_per_recording during an upload."""


def _limit_mb():
    return system_settings.get('max_attachment_size_mb')


@attachments_bp.url_value_preprocessor
def _bound_upload(endpoint, values):
    # Flask-WTF can read the multipart form before the view (and before a
    # blueprint before_request hook). Set a request-local ceiling first.
    if request.method == 'POST':
        request.max_content_length = _limit_mb() * storage_quota.MB + 64 * 1024


@attachments_bp.errorhandler(RequestEntityTooLarge)
def _too_large(error=None):
    limit = _limit_mb()
    return jsonify(**api_error('file_too_large_max', maxSize=format_number(limit)), max_size_mb=limit), 413


def _file_limit():
    return system_settings.get('max_attachments_per_recording')


def _extension_refusal(filename):
    """The refusal for a new file, or None when its extension may be stored.

    Checked on the cleaned name, before the bytes are measured or stored.
    An empty allow-list leaves the current behaviour. An unreadable one
    refuses every new file, including names whose extension would have been
    allowed on their own."""
    parsed = system_settings.interpret_attachment_extensions(
        system_settings.get('allowed_attachment_extensions'))
    if parsed.open:
        return None
    if parsed.invalid:
        return jsonify(api_error('attachment_extensions_invalid')), 400
    dot = filename.rfind('.')
    extension = filename[dot + 1:].lower() if 0 < dot < len(filename) - 1 else ''
    if extension not in parsed.extensions:
        return jsonify(api_error(
            'attachment_extension_not_allowed', extensions=', '.join(parsed.extensions))), 400
    return None


def _too_many():
    limit = _file_limit()
    return jsonify(**api_error('too_many_attachments', max=format_number(limit)), max_files=limit), 409


def _authorized(recording_id, action, feature=True):
    """The recording, or the refusal. With feature=False the route also
    answers while attachments are turned off (removing a stored file)."""
    if (feature and not system_settings.get('enable_attachments')) or not is_db_id(recording_id):
        return None, (jsonify(api_error('not_found')), 404)
    recording, refused = recording_access.find(recording_id, current_user, action)
    if refused == recording_access.NOT_FOUND:
        return None, (jsonify(api_error('recording_not_found')), 404)
    if refused:
        return None, (jsonify(api_error('permission_denied')), 403)
    return recording, None


@attachments_bp.post(FILES)
@login_required
@audit.emits('recording.edited')
def upload_attachment(recording_id):
    recording, error = _authorized(recording_id, recording_access.OWN)
    if error:
        return error
    upload = request.files.get('file')
    if not upload or not upload.filename or len(list(request.files.items(multi=True))) != 1:
        return jsonify(api_error('no_file_selected')), 400
    basename = upload.filename.replace('\\', '/').rsplit('/', 1)[-1]
    filename = shorten_filename(clean_download_name(basename).strip(' .'))
    if not filename:
        return jsonify(api_error('no_file_selected')), 400
    refused = _extension_refusal(filename)
    if refused:
        return refused

    # Werkzeug spools the part into a seekable stream. Measure its actual
    # bytes, excluding the multipart envelope and ignoring client headers.
    size = upload.stream.seek(0, os.SEEK_END)
    if not size:
        return jsonify(api_error('empty_file')), 400
    if size > _limit_mb() * storage_quota.MB:
        return _too_large()
    upload.stream.seek(0)
    if RecordingAttachment.query.filter_by(recording_id=recording_id).count() >= _file_limit():
        return _too_many()

    try:
        created_at = recording.created_at
        owner_id = recording.user_id
        recording_pk = recording.id
        storage_quota.check_room(current_user, size)
        storage = get_storage_service()
        key = storage.build_recording_key('attachment-' + uuid4().hex, recording_id)
        locator = storage.build_default_locator(key)
        try:
            storage.save_fileobj(upload.stream, key, content_type=BINARY)
            # Keep slow storage I/O outside the quota lock. Recheck under
            # the lock in case a concurrent upload used the remaining room.
            storage_quota.reserve_room(current_user, size)
            # Fresh column readout (not the identity-mapped object) before the
            # flush: a recording deleted or transferred during the slow
            # storage write must refuse here, where the session is still clean.
            current = db.session.query(Recording.id, Recording.user_id, Recording.created_at) \
                .filter_by(id=recording_pk).first()
            if current is None or (current.id, current.user_id, current.created_at) \
                    != (recording_pk, owner_id, created_at):
                raise StaleDataError('Recording changed during attachment upload')
            item = RecordingAttachment(recording_id=recording_id, filename=filename,
                                       file_size=size, locator=locator)
            db.session.add(item)
            audit.edited(recording, ['attachments'])
            db.session.flush()
            # The flush updates the parent’s updated_at, holding its write
            # lock until commit. Recheck after storage I/O, including when
            # SQLite has reused the id of a deleted recording.
            db.session.refresh(recording, ['id', 'user_id', 'created_at'])
            if (recording.id != recording_pk or recording.user_id != owner_id
                    or recording.created_at != created_at
                    or not recording_access.is_owner(recording, current_user)):
                raise StaleDataError('Recording changed during attachment upload')
            # Counted again under the write lock: two uploads that both passed
            # the first check cannot both be stored past the limit.
            if RecordingAttachment.query.filter_by(recording_id=recording_id).count() > _file_limit():
                raise _TooManyFiles()
            data = item.to_dict()
            db.session.commit()
        except Exception:
            db.session.rollback()
            try:
                storage.delete(locator, missing_ok=True)
            except Exception as exc:
                current_app.logger.warning("Could not clean up orphaned attachment object %s "
                                           "for recording %s: %s", locator, recording_id,
                                           type(exc).__name__)
            raise
        return jsonify(data), 201
    except (StaleDataError, ObjectDeletedError):
        return jsonify(api_error('recording_not_found')), 404
    except _TooManyFiles:
        return _too_many()
    except storage_quota.StorageQuotaExceeded as exc:
        return exc.response()
    except Exception as exc:
        return internal_error(exc)


def _download(recording_id, attachment_id, *, authorized=False):
    """Stream an attachment object. The caller must have authorized access first.

    Both routes enforce it (login plus VIEW, or an active share link that
    includes attachments) and pass authorized=True. Refusing by default keeps
    a future caller from exposing files by forgetting the check.
    """
    if not authorized:
        current_app.logger.warning("Attachment download refused without caller authorization "
                                   "for recording %s", recording_id)
        return jsonify(api_error('not_found')), 404
    item = RecordingAttachment.query.filter_by(recording_id=recording_id, id=attachment_id).first()
    if not item:
        return jsonify(api_error('not_found')), 404
    try:
        storage = get_storage_service()
        if not storage.exists(item.locator):
            return jsonify(api_error('not_found')), 404
        # Stream through Speakr, including on S3. Never issue an independently
        # usable object URL or let an uploaded MIME type render in this origin.
        with ExitStack() as files:
            source = files.enter_context(storage.materialize(item.locator))
            response = send_file(source.local_path, mimetype=BINARY, as_attachment=True,
                                 download_name=item.filename, conditional=False, etag=False)
            response.headers['Content-Disposition'] = content_disposition(
                item.filename, download_fallback_name('attachment', item.filename))
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['Cache-Control'] = 'private, no-store'
            # Run the materializer's cleanup after the last byte or a disconnect.
            response.direct_passthrough = False
            response.call_on_close(files.pop_all().close)
            return response
    except FileNotFoundError:
        return jsonify(api_error('not_found')), 404
    except Exception as exc:
        # A public download path contains the link secret.
        current_app.logger.error("Attachment download failed for recording %s: %s",
                                 recording_id, type(exc).__name__)
        return jsonify(api_error('unexpected_error')), 500


@attachments_bp.get('/share/attachments/<string:public_id>/<string:attachment_id>')
def download_shared_attachment(public_id, attachment_id):
    share = active_share_or_404(public_id)
    if not link_includes_attachments(share):
        abort(404)
    response = current_app.make_response(_download(share.recording_id, attachment_id, authorized=True))
    if response.status_code == 200:
        audit.record('recording.downloaded', actor_kind='public_link', recording_id=share.recording_id,
                     recording_owner_id=share.user_id, details={'part': 'attachment'})
    return response


@attachments_bp.get(FILES + '/<string:attachment_id>')
@login_required
@audit.access('recording.downloaded', details={'part': 'attachment'})
def download_attachment(recording_id, attachment_id):
    _, error = _authorized(recording_id, recording_access.VIEW)
    return error or _download(recording_id, attachment_id, authorized=True)


@attachments_bp.delete(FILES + '/<string:attachment_id>')
@login_required
@audit.emits('recording.edited')
def delete_attachment(recording_id, attachment_id):
    # Also while attachments are turned off: a stored file still counts
    # toward the owner's quota, so the owner can remove it through the API.
    recording, error = _authorized(recording_id, recording_access.OWN, feature=False)
    if error:
        return error
    item = RecordingAttachment.query.filter_by(recording_id=recording_id, id=attachment_id).first()
    if not item:
        return jsonify(api_error('not_found')), 404
    kept = {column.name: getattr(item, column.name) for column in RecordingAttachment.__table__.columns}
    try:
        # The row first. When this commit fails nothing was removed, so no
        # row is left pointing at a deleted object.
        db.session.delete(item)
        audit.edited(recording, ['attachments'])
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return internal_error(exc)
    try:
        get_storage_service().delete(kept['locator'], missing_ok=True)
    except Exception as exc:
        # The object is still stored: the row is put back, so the file stays
        # listed, counted and removable.
        try:
            db.session.add(RecordingAttachment(**kept))
            db.session.commit()
        except Exception as restore_error:
            db.session.rollback()
            current_app.logger.error("Attachment %s of recording %s was removed from the list but its "
                                     "stored object %s could not be deleted and the row could not be "
                                     "restored (storage delete: %s, row restore: %s)",
                                     kept['id'], recording_id, kept['locator'],
                                     type(exc).__name__, type(restore_error).__name__)
        return internal_error(exc)
    return '', 204
