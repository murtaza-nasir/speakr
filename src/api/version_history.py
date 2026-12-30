"""The version history of a recording's texts, for its owner in the browser
(src/services/version_history.py)."""

import json

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from src.database import db
from src.services import audit, version_history
from src.services.edit_conflicts import newer_text_refusal
from src.api.access_http import authorized_response
from src.services.recording_access import EDIT, OWN_STATE, VIEW, is_owner
from src.services.recording_changes import iso_z
from src.services.text_compare import compare
from src.utils.localization import api_error
from src.utils.speaker_labels import clean_participants

version_history_bp = Blueprint('version_history', __name__)

VERSIONS = '/api/recordings/<int:recording_id>/versions'


def _own(recording_id, effect, feature=True):
    """The recording, or the refusal. Only the owner sees that there is a
    history: an earlier version can hold a text that was removed before the
    recording was shared."""
    recording, error = authorized_response(recording_id, current_user, VIEW)
    if error:
        return None, error
    if not is_owner(recording, current_user) or feature and not version_history.is_on(current_user):
        return None, (jsonify(api_error('not_found')), 404)
    return (recording, None) if effect == VIEW else authorized_response(recording_id, current_user, effect)


def _version(recording, version_id):
    version = version_history.version_of(recording, version_id)
    return version, None if version else (jsonify(api_error('not_found')), 404)


def _row(version):
    who = version.user
    return {'id': version.id, 'changed_at': iso_z(version.last_at), 'kinds': version.reason.split(','),
            'token': version.token_name, 'by_me': version.user_id == current_user.id,
            'by': (who.name or who.username) if who else None}


@version_history_bp.get(VERSIONS)
@login_required
def list_versions(recording_id):
    """The versions of ?field=, or of the text changed last."""
    recording, error = _own(recording_id, VIEW)
    if error:
        return error
    counts, latest = version_history.counts_of(recording)
    field = request.args.get('field') or latest or 'transcript'
    if field not in version_history.COLUMNS:
        return jsonify(api_error('not_found')), 404
    return jsonify({'field': field, 'counts': counts, 'versions': [_row(v) for v in version_history.versions_of(recording, field)]})


@version_history_bp.get(VERSIONS + '/<int:version_id>')
@login_required
@audit.access('recording.content.read', details={'part': 'version'})
def show_version(recording_id, version_id):
    """What a restore would change, or with ?compare=edit what replaced the version."""
    recording, error = _own(recording_id, VIEW)
    if error:
        return error
    version, error = _version(recording, version_id)
    if error:
        return error
    text, after = version_history.texts_from(recording, version.field, version.id)
    if request.args.get('compare') == 'edit':
        return jsonify({**_row(version), **compare(text, after)})
    current = getattr(recording, version_history.COLUMNS[version.field])
    return jsonify({**_row(version), **compare(current, text)})


@version_history_bp.post(VERSIONS + '/<int:version_id>/restore')
@login_required
@audit.emits('recording.edited')
def restore_version(recording_id, version_id):
    """Put a version back. The text it replaces is kept as a version, whose id
    is returned; with {"undo": true} that version is put back and removed, and
    `participants` puts back what the restore changed there."""
    try:
        recording, error = _own(recording_id, EDIT)
        if error:
            return error
        version, error = _version(recording, version_id)
        if error:
            return error
        from src.utils.request_body import json_object_body
        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        field, column = version.field, version_history.COLUMNS[version.field]
        if field == 'notes':
            _recording, error = authorized_response(recording_id, current_user, OWN_STATE)
            if error:
                return error
        if field == 'transcript':
            from src.services.reprocessing import transcript_edit_error
            refused = transcript_edit_error(recording)
            if refused:
                return jsonify(api_error(refused)), 400
        text, _after = version_history.texts_from(recording, field, version.id)
        stored = getattr(recording, column)
        refusal = newer_text_refusal(data.get('base_versions'), {column: stored}, {column: text})
        if refusal:
            return refusal

        before = {v.id for v in version_history.versions_of(recording, field)}
        undone = data.get('undo') is True and version_history.drop_if_newest(recording, version)
        version_history.because(recording, None if undone else 'restore')
        participants = recording.participants
        if data.get('undo') is True:
            if isinstance(data.get('participants'), str):
                recording.participants = clean_participants(data['participants'])
        elif field == 'transcript':
            _update_participants(recording, text)
        _put_back(recording, column, text)
        audit.edited(recording, [field])
        db.session.commit()

        from src.file_exporter import export_recording
        if field == 'transcript':
            from src.api.recordings import reindex_recording_chunks_async
            reindex_recording_chunks_async(recording.id)
        export_recording(recording.id)
        from src.api.recordings import _web_recording
        # The version this restore made; none when nothing was replaced
        kept = next((v.id for v in version_history.versions_of(recording, field) if v.id not in before), None)
        reply = {'success': True, 'recording': _web_recording(recording), 'undo': kept}
        if (recording.participants or '') != (participants or ''):
            reply['participants_before'] = participants or ''
        return jsonify(reply)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error restoring a version of recording {recording_id}: {type(e).__name__}")
        return jsonify(api_error('unexpected_error')), 500


def _segments(text):
    try:
        segments = json.loads(text or '')
    except (ValueError, RecursionError):
        return None
    return segments if isinstance(segments, list) else None


def _put_back(recording, column, text):
    if column == 'transcription':
        segments = _segments(text)
        if segments is not None:
            text = json.dumps(segments, ensure_ascii=False)
    elif column == 'summary':
        # The prompt stored with the summary made the text that is replaced
        recording.clear_summary_prompt_used()
    setattr(recording, column, text)


def _update_participants(recording, text):
    """Participants taken from the replaced transcript follow the restored
    one. Others were entered by a person and stay."""
    from src.services.speaker import participants_from_segments
    segments, replaced = _segments(text), _segments(recording.transcription)
    if segments is not None and (recording.participants or '') == participants_from_segments(replaced or []):
        recording.participants = participants_from_segments(segments)


@version_history_bp.delete(VERSIONS)
@login_required
@audit.emits('recording.edited')
def delete_versions(recording_id):
    # Also while the history is off: what is stored can always be deleted
    recording, error = _own(recording_id, EDIT, feature=False)
    if error:
        return error
    version_history.forget([recording.id])
    audit.edited(recording, ['history'])
    db.session.commit()
    return jsonify({'success': True})
