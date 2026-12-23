"""
Recording upload, processing, and management.

This blueprint was auto-generated from app.py route extraction.
"""

import os
import json
import re
from datetime import date, datetime, timedelta
from src.services import recording_access
from src.services.recording_access import (
    has_recording_access, editable_recording_ids, is_owner, listed_condition, not_owned_condition, owned_condition)
from src.services.recording_list import deferred_long_columns
from src.services.llm_settings import get_temperature
from src.services.job_queue import job_queue
from src.services import audit
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file, Response, current_app, make_response
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from werkzeug.exceptions import RequestEntityTooLarge
from sqlalchemy.orm import load_only
from sqlalchemy import select

from src.database import db
from src.utils.filenames import content_disposition, download_extension, download_fallback_name
from src.services.recording_deletion import delete_recording_completely, cleanup_orphaned_speakers_quietly
from src.models import (GroupMembership, Recording,
                        RecordingTag, SystemSetting, Tag, TranscriptChunk,
                        TranscriptTemplate)
from src.models.recording_status import IN_PROGRESS_STATUSES, RESETTABLE_STATUSES, SETTLED_STATUSES
from src.utils import is_transcription_error, md_to_html
from src.utils.route_errors import internal_error
from src.utils.request_body import (clean_fields, flag_fields, id_args_error, json_body, json_object_body, is_db_id,
                                    is_int_list, parse_flag)
from src.utils.assistant_limits import checked_history, checked_question, history_trimmed_event
from werkzeug.exceptions import HTTPException
from src.config import settings_spec
from src.config.app_config import USE_NEW_TRANSCRIPTION_ARCHITECTURE


# Model validation + the full default-resolution chain live in
# src.services.transcription_defaults. Re-exported here for tests that import
# it from this module.
from src.services.transcription_defaults import (  # noqa: F401
    resolve_transcription_model as _resolve_transcription_model,
)
from src.utils.dates import MeetingDateError, filter_day, filter_year_ok, parse_meeting_date
from src.utils.log_filters import loggable_error, loggable_locator
from src.utils.transcript_render import BASIC_TEMPLATE_FORMAT, parse_segments, render_segments
from src.services.speaker import (
    update_speaker_usage, apply_speaker_map, participants_from_segments, update_voice_profiles,
)

# Incognito mode - disabled by default, enable via environment variable
from src.services.document import (
    absolutize_markdown_links, add_document_header, append_conversation_turn,
    docx_attachment_response, link_base_url, markdown_attachment_response,
    new_document, process_markdown_to_docx,
)
from src.services.llm import call_chat_completion, get_chat_config, process_streaming_with_thinking, TokenBudgetExceeded
from src.services.embeddings import process_recording_chunks
from src.file_exporter import export_recording
from src.utils.mime import (served_media_mime, recording_media_response,
                            stale_media_redirect_response)
from src.utils.search import text_contains, text_equals, transcript_contains
from src.services.storage import get_storage_service
from src.services.recording_ingestion import ingest
from src.services.recording_filters import (
    needs_transcription_condition,
    needs_summary_condition,
    needs_speakers_condition,
)
# get_accessible_recording_ids stays importable from here (tests/test_accessible_recording_ids.py).
from src.services.recording_scope import get_accessible_recording_ids  # noqa: F401
from src.utils.localization import api_error, format_file_size, format_number, skipped_entry, translate
from src.utils.speaker_labels import MAX_SPEAKER_NAME_LENGTH
from src.utils.incognito_logging import incognito_route, incognito_log, describe_error, short_code
from src.utils.error_text import log_failure, user_error_text
from src.utils.token_auth import missing_scope_refusal
from src.utils.metadata_limits import metadata_error

# Status polling reads only the columns its answer and access check need;
# the transcript, summary, notes and embeddings are not loaded.
_STATUS_PROJECTION = (
    Recording.id, Recording.user_id, Recording.status, Recording.audio_path,
    Recording.audio_deleted_at, Recording.file_size, Recording.mime_type,
)
_BATCH_STATUS_PROJECTION = (Recording.id, Recording.user_id, Recording.status)

# Create blueprint
recordings_bp = Blueprint('recordings', __name__)

# Configuration from environment
ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()
# Most recordings one bulk tag change or bulk toggle may name (bulk_update_limit)
MAX_BULK_UPDATE = 100
USE_ASR_ENDPOINT = os.environ.get('USE_ASR_ENDPOINT', 'false').lower() == 'true'


def reindex_recording_chunks_async(recording_id):
    """Queue a rebuild of a recording's semantic-search (Inquire) chunks.

    The Inquire/RAG chunks are a snapshot of recording.transcription. When the
    transcription text changes (speaker names applied, transcript edited) the
    chunks must be rebuilt or Inquire keeps answering from the stale text (e.g.
    'SPEAKER_00' instead of the applied name). The rebuild is an index job on
    the index workers, as after transcription (#541): it survives a restart, is
    retried, and an edit made while it runs is picked up before it ends. No-op
    when Inquire mode is off.
    """
    if not ENABLE_INQUIRE_MODE:
        return
    try:
        recording = db.session.get(Recording, recording_id)
        if recording is not None:
            job_queue.enqueue(recording.user_id, recording_id, 'index_chunks')
    except Exception as e:
        current_app.logger.error(f"Could not queue the Inquire chunks for recording {recording_id}: {e}", exc_info=True)


# Global helpers (will be injected from app)
get_user_recording_status = None
set_user_recording_status = None
enrich_recording_dict_with_user_status = None
bcrypt = None
csrf = None
limiter = None
chunking_service = None

def init_recordings_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global get_user_recording_status, set_user_recording_status, enrich_recording_dict_with_user_status, bcrypt, csrf, limiter, chunking_service
    get_user_recording_status = kwargs.get('get_user_recording_status')
    set_user_recording_status = kwargs.get('set_user_recording_status')
    enrich_recording_dict_with_user_status = kwargs.get('enrich_recording_dict_with_user_status')
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')
    chunking_service = kwargs.get('chunking_service')


def _web_recording(recording, context=None, batch=None, duplicate_info_map=None):
    """An authorized detail or edit response can replace the open recording.

    Include the viewer's status and files in both cases. List endpoints use
    their own batched serializers so they never load files row by row.
    context and batch let the detail route reuse the access answer and the
    single-recording page lookups instead of querying them again.
    """
    from src.utils import system_settings

    if batch is not None:
        data = recording.to_dict(viewer_user=current_user, batch=batch,
                                 duplicate_info_map=duplicate_info_map)
        data['is_inbox'], data['is_highlighted'] = batch.user_status(recording)
        data['is_archived'] = batch.user_archived(recording)
    else:
        data = recording.to_dict(viewer_user=current_user,
                                 duplicate_info_map=duplicate_info_map)
        enrich_recording_dict_with_user_status(data, recording, current_user)
    data['is_owner'] = context.owner if context is not None else is_owner(recording, current_user)
    if system_settings.get('enable_attachments'):
        data['attachments'] = [item.to_dict() for item in recording.attachments]
    return data


# --- Routes ---

@recordings_bp.route('/recording/<int:recording_id>/download/transcript')
@login_required
@audit.access('recording.downloaded', details=lambda: {'part': 'transcript', 'format': audit.code(request.args.get('format'), ('txt', 'md'), 'txt')})
def download_transcript_with_template(recording_id):
    """Download transcript with custom template formatting."""
    arg_error = id_args_error(('template_id',))
    if arg_error:
        return arg_error
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        use_translation = request.args.get('translation') in ('1', 'true', 'yes')
        source_transcription = recording.transcription
        if use_translation and recording.transcription_translation:
            source_transcription = recording.transcription_translation

        if not source_transcription:
            return jsonify(api_error('no_transcription_for_recording')), 400

        # Get template ID from query params
        template_id = request.args.get('template_id', type=int)

        # Get the template
        if template_id:
            template = TranscriptTemplate.query.filter_by(
                id=template_id,
                user_id=current_user.id
            ).first()
        else:
            # Use default template
            template = TranscriptTemplate.query.filter_by(
                user_id=current_user.id,
                is_default=True
            ).first()

        # Plain text transcription: returned as-is (no template formatting applies)
        segments = parse_segments(source_transcription)
        is_diarized = segments is not None
        if not is_diarized:
            formatted_transcript = source_transcription
        elif not template:
            # No template found: use a basic format
            formatted_transcript = render_segments(segments, BASIC_TEMPLATE_FORMAT)
        else:
            formatted_transcript = render_segments(segments, template.template, template.header)

        # Output format: 'txt' (default) or 'md'. Markdown wraps the templated
        # body with a title heading so it renders as a proper document, and
        # swaps the extension + content-type. The transcript body itself is the
        # same templated text in both cases (the template lines are valid
        # markdown as-is).
        output_format = (request.args.get('format') or 'txt').lower()
        if output_format not in ('txt', 'md'):
            output_format = 'txt'

        if output_format == 'md':
            title = recording.title or 'Transcript'
            body = f"# {title}\n\n{formatted_transcript}\n"
            response = make_response(body)
            ext = 'md'
            content_type = 'text/markdown; charset=utf-8'
        else:
            response = make_response(formatted_transcript)
            ext = 'txt'
            content_type = 'text/plain; charset=utf-8'

        # Create response
        if is_diarized and template:
            filename = f"{recording.title or 'transcript'}_{template.name}.{ext}"
        elif is_diarized:
            filename = f"{recording.title or 'transcript'}_formatted.{ext}"
        else:
            # Plain text transcription
            filename = f"{recording.title or 'transcript'}.{ext}"
        # Strip only what is illegal in a filename; keep non-ASCII titles intact
        # and advertise them through RFC 5987 filename* (same approach as the
        # summary/chat/notes downloads below).
        response.headers['Content-Type'] = content_type
        response.headers['Content-Disposition'] = content_disposition(filename, f'transcript-{recording_id}.{ext}')

        return response

    except Exception as e:
        current_app.logger.error(f"Error downloading transcript: {e}")
        return jsonify(api_error('transcript_download_failed')), 500




def _recording_docx_metadata(recording):
    """The upload metadata shared by the summary and notes downloads."""
    from src.utils.timezones import to_user_local  # owner's local time (#412)
    metadata = [f'Uploaded: {to_user_local(recording.created_at, recording.owner).strftime("%Y-%m-%d %H:%M")}']
    if recording.meeting_date:
        metadata.append(f'Recording Date: {to_user_local(recording.meeting_date, recording.owner).strftime("%Y-%m-%d")}')
    if recording.participants:
        metadata.append(f'Participants: {recording.participants}')
    visible_tags = recording.get_visible_tags(current_user)
    if visible_tags:
        tags_str = ', '.join([tag.name for tag in visible_tags])
        metadata.append(f'Tags: {tags_str}')
    return metadata


def _recording_docx(recording, title, metadata):
    """A new Word document with the recording header and metadata."""
    doc = new_document()
    add_document_header(doc, f'{title}: {recording.title or "Untitled Recording"}', metadata)
    return doc


def _recording_docx_filename(recording, kind, recording_id, suffix=''):
    """The safe Word download filename for a recording."""
    safe_title = re.sub(r'[<>:"/\\|?*]', '', recording.title or 'Untitled')
    safe_title = re.sub(r'[-\s]+', '-', safe_title).strip('-')
    prefix = f'{kind}-{safe_title}' if safe_title else f'{kind}-recording-{recording_id}'
    return f'{prefix}{suffix}.docx'


@recordings_bp.route('/recording/<int:recording_id>/download/summary')
@login_required
@audit.access('recording.downloaded', details=lambda: {'part': 'summary', 'format': audit.code(request.args.get('format'), ('md',), 'docx')})
def download_summary_word(recording_id):
    """Download recording summary as a Word document, or as Markdown with ?format=md (#584)."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not recording.summary:
            return jsonify(api_error('no_summary')), 400

        if (request.args.get('format') or '').lower() == 'md':
            # The summary is stored as Markdown: it is sent as written, under
            # a title heading, with in-app links made absolute.
            title = recording.title or 'Summary'
            body = f"# {title}\n\n{absolutize_markdown_links(recording.summary.strip(), link_base_url())}\n"
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', f"summary-{recording.title or recording_id}.md")
            filename = re.sub(r'\s+', ' ', filename).strip()
            return markdown_attachment_response(body, filename, f'summary-{recording_id}.md')

        doc = _recording_docx(recording, 'Summary', _recording_docx_metadata(recording))

        # Process markdown content using the helper function
        process_markdown_to_docx(doc, recording.summary, link_base_url())

        filename = _recording_docx_filename(recording, 'summary', recording_id)
        return docx_attachment_response(doc, filename, f'download-{recording_id}.docx')

    except Exception as e:
        current_app.logger.error(f"Error generating summary Word document: {e}")
        return jsonify(api_error('word_document_failed')), 500



@recordings_bp.route('/recording/<int:recording_id>/download/chat', methods=['POST'])
@login_required
@audit.access('recording.downloaded', details={'part': 'chat', 'format': 'docx'})
def download_chat_word(recording_id):
    """Download chat conversation as a Word document."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # Get chat messages from request
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data or 'messages' not in data:
            return jsonify(api_error('no_messages_provided')), 400

        messages = data['messages']
        if not messages:
            return jsonify(api_error('no_messages_to_download')), 400

        # Title and metadata
        from src.utils.timezones import to_user_local, now_local, user_timezone  # owner's local time (#412)
        doc = _recording_docx(recording, 'Chat Conversation', [
            f'Recording Date: {to_user_local(recording.meeting_date or recording.created_at, recording.owner).strftime("%Y-%m-%d %H:%M")}',
            f'Chat Export Date: {now_local(user_timezone(current_user)).strftime("%Y-%m-%d %H:%M")}',
        ])

        # Add chat messages
        base_url = link_base_url()
        for message in messages:
            append_conversation_turn(
                doc,
                message.get('role', 'unknown'),
                message.get('content', ''),
                message.get('thinking', ''),
                base_url=base_url,
            )

        # Create safe filename; "scope": "response" (one answer and its
        # question) adds -response. Any other value, a non-string included,
        # names the whole chat.
        scope = data.get('scope')
        suffix = '-response' if isinstance(scope, str) and scope == 'response' else ''
        filename = _recording_docx_filename(recording, 'chat', recording_id, suffix)

        return docx_attachment_response(doc, filename, f'download-{recording_id}{suffix}.docx')

    except Exception as e:
        current_app.logger.error(f"Error generating chat Word document: {e}")
        return jsonify(api_error('word_document_failed')), 500



@recordings_bp.route('/recording/<int:recording_id>/download/notes')
@login_required
@audit.access('recording.downloaded', details=lambda: {'part': 'notes', 'format': audit.code(request.args.get('format'), ('md',), 'docx')})
def download_notes_word(recording_id):
    """Download recording notes as a Word document."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # The owner's notes for the owner, a recipient's own personal notes
        # otherwise, as in the detail view and API v1 (mailr spec Q2)
        notes = recording.get_user_notes(current_user)
        if not notes:
            return jsonify(api_error('no_notes')), 400

        doc = _recording_docx(recording, 'Notes', _recording_docx_metadata(recording))

        # Process markdown content using the helper function
        process_markdown_to_docx(doc, notes, link_base_url())

        filename = _recording_docx_filename(recording, 'notes', recording_id)
        return docx_attachment_response(doc, filename, f'download-{recording_id}.docx')

    except Exception as e:
        current_app.logger.error(f"Error generating notes Word document: {e}")
        return jsonify(api_error('word_document_failed')), 500



@recordings_bp.route('/api/recordings/export-existing', methods=['POST'])
@login_required
def export_existing_recordings():
    """Export the current user's already-processed recordings to disk.

    Auto-export only fires when a recording finishes processing, so anything
    transcribed before the feature was enabled never got written. This endpoint
    lets a user backfill those files to the configured AUTO_EXPORT_DIR on demand.
    It reuses the same writer as auto-export (`export_recording`), so the output
    format, per-user directory, and template resolution are all identical.
    """
    from src.file_exporter import ENABLE_AUTO_EXPORT, export_recording

    if not ENABLE_AUTO_EXPORT:
        return jsonify(api_error('auto_export_disabled')), 400

    try:
        # Candidate recordings: owned by the user and holding exportable content.
        recordings = Recording.query.filter(
            owned_condition(current_user),
            Recording.status == 'COMPLETED'
        ).filter(
            (Recording.transcription.isnot(None)) | (Recording.summary.isnot(None))
        ).all()

        recording_ids = [r.id for r in recordings]
        total = len(recording_ids)

        exported = 0
        failed = 0
        # export_recording opens its own app context and re-fetches by id, so it
        # is safe to call per-recording from within this request.
        for rid in recording_ids:
            try:
                if export_recording(rid):
                    exported += 1
                else:
                    failed += 1
            except Exception as e:
                current_app.logger.error(f"Bulk export failed for recording {rid}: {e}")
                failed += 1

        # The number of recordings written to the export folder, nothing else.
        audit.record('recording.exported', details={'count': exported})
        return jsonify({
            'exported': exported,
            'failed': failed,
            'total': total,
        })

    except Exception as e:
        current_app.logger.error(f"Error during bulk export: {e}")
        return jsonify(api_error('recordings_export_failed')), 500


@recordings_bp.route('/api/recordings/merge', methods=['POST'])
@login_required
@audit.emits('recording.merged')
def merge_recordings_endpoint():
    """Merge two or more of the current user's recordings into a new one.

    Body (JSON):
      - recording_ids (list[int], required, ordered): sources to merge, in the
        order they should be concatenated.
      - title (str, optional): title for the merged recording.
      - delete_originals (bool, optional): delete the sources after a successful
        merge (default False).
      - remove_original_audio (bool, optional): keep the sources but remove
        their audio after a successful merge (#413); ignored with
        delete_originals.

    Validation happens in-request; the audio concat runs later on a worker
    (job_type 'merge'), so a long merge never blocks the request. The merged
    recording is created immediately in PROCESSING and queued for the normal
    transcription + summarization pipeline. See src/services/recording_merge.py.
    """
    from src.services.recording_merge import (MAX_MERGE_SOURCES, MergeError, MergeScopeError, _UNSET,
                                              create_merge_recording)

    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    raw_ids = data.get('recording_ids')

    if not isinstance(raw_ids, list) or len(raw_ids) < 2:
        return jsonify(api_error('merge_needs_two')), 400
    if len(raw_ids) > MAX_MERGE_SOURCES:
        return jsonify(api_error('merge_too_many_sources', max=MAX_MERGE_SOURCES)), 400

    try:
        recording_ids = [int(rid) for rid in raw_ids]
    except (ValueError, TypeError, OverflowError):
        return jsonify(api_error('invalid_recording_ids')), 400
    # true is not recording 1, and an id past the column range names none (#664)
    if any(isinstance(rid, bool) for rid in raw_ids) or not is_int_list(recording_ids):
        return jsonify(api_error('invalid_recording_ids')), 400

    # A non-string title is a client error, never a server fault: the merge
    # worker calls .strip() on it.
    title_error = clean_fields(data, {'title': ('str', None)})
    if title_error:
        return title_error
    title = data.get('title')
    # "false" keeps the originals: a flag is parsed, never cast (#665)
    flags, flag_error = flag_fields(data, ('delete_originals', 'remove_original_audio'))
    if flag_error:
        return flag_error
    delete_originals = flags.get('delete_originals', False)
    remove_original_audio = flags.get('remove_original_audio', False) and not delete_originals

    # Deleting the sources or removing their audio is deletion: a scoped API
    # token needs the delete scope (the route itself only declares write),
    # and the normal delete routes refuse it while users_can_delete is off, so
    # a merge with either flag must refuse it too, before any merge is created.
    if delete_originals or remove_original_audio:
        from src.utils.token_auth import current_api_token, scope_error_response
        api_token = current_api_token()
        if api_token is not None and api_token.scope_set is not None and 'delete' not in api_token.scope_set:
            return scope_error_response({'delete'}, api_token)
        from src.services.recording_deletion import may_delete_recordings
        if not may_delete_recordings(current_user):
            return jsonify(api_error('recording_delete_admin_only')), 403

    # notes_source_id: which source's notes to keep on the merged recording.
    #   key absent      -> default to the first source
    #   null            -> keep no notes
    #   <id>            -> that source's notes
    if 'notes_source_id' in data:
        raw_notes_src = data.get('notes_source_id')
        if raw_notes_src is None:
            notes_source_id = None
        else:
            try:
                notes_source_id = int(raw_notes_src)
            except (ValueError, TypeError, OverflowError):
                notes_source_id = _UNSET
            if notes_source_id is not _UNSET and not is_db_id(notes_source_id):
                notes_source_id = _UNSET
    else:
        notes_source_id = _UNSET

    # Storage quota (#413): keeping the originals with their audio adds a copy,
    # and the answer names the two ways out the merge dialog offers. Deleting
    # the sources (or removing their audio) frees their bytes, but the merged
    # audio is re-encoded at 192 kbps and can exceed the sum freed, so only
    # the net growth over the freed bytes is exempt.
    from src.services.storage_quota import check_room, StorageQuotaExceeded
    from src.services.recording_merge import merge_quota_net_bytes
    source_rows = Recording.query.filter(
        Recording.id.in_(recording_ids),
        owned_condition(current_user), Recording.audio_deleted_at.is_(None)).all()
    net_bytes = merge_quota_net_bytes(source_rows, delete_originals=delete_originals,
                                      remove_original_audio=remove_original_audio)
    if net_bytes > 0:
        try:
            check_room(current_user, int(net_bytes))
        except StorageQuotaExceeded as quota_error:
            # The code and the byte fields are those of every quota refusal;
            # only the sentence is about a merge and not about an upload.
            data_out = quota_error.to_dict()
            data_out['error'] = translate(
                'server.apiError.merge_storage_quota',
                used=format_file_size(quota_error.used_bytes),
                quota=format_file_size(quota_error.quota_bytes),
                needed=format_file_size(quota_error.file_bytes))
            if not delete_originals and not remove_original_audio:
                data_out['merge_options'] = ['remove_original_audio', 'delete_originals']
            return jsonify(data_out), 507

    try:
        recording = create_merge_recording(
            current_user,
            recording_ids,
            title=title,
            delete_originals=delete_originals,
            notes_source_id=notes_source_id,
            remove_original_audio=remove_original_audio,
        )
    except MergeScopeError as e:
        return e.response
    except MergeError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        current_app.logger.error(f"Error merging recordings: {e}")
        return jsonify(api_error('merge_failed')), 500

    return jsonify({
        'success': True,
        'recording_id': recording.id,
        'recording': recording.to_dict(viewer_user=current_user),
    })


@recordings_bp.route('/api/recordings/<int:recording_id>/trim', methods=['POST'])
@login_required
@audit.emits('recording.trimmed')
def trim_recording_endpoint(recording_id):
    """Keep the audio between two times and the transcript with it (#660).

    Body (JSON): start, end (seconds of the stored audio), regenerate_summary
    (bool, optional). Only the owner may trim: the audio outside the range is
    gone. The cut runs on a worker (job_type 'trim'); the answer is 202 with the job id, and GET on this route tells how it went.
    See src/services/recording_trim.py.
    """
    from src.services.recording_trim import TrimError, request_trim

    recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
    if refused == recording_access.NOT_FOUND:
        return jsonify(api_error('recording_not_found')), 404
    if refused:
        return jsonify(api_error('trim_owner_only')), 403
    data, body_error = json_object_body()
    if body_error:
        return body_error
    regenerate = data.get('regenerate_summary', False)
    if not isinstance(regenerate, bool):
        return jsonify(api_error('trim_invalid_range')), 400
    for name in ('start', 'end'):
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return jsonify(api_error('trim_invalid_range')), 400
    try:
        job_id = request_trim(recording, current_user, data['start'], data['end'], regenerate_summary=regenerate)
    except TrimError as e:
        db.session.rollback()
        return jsonify(api_error(e.code)), 409 if e.code == 'trim_busy' else 400
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error queueing the trim of recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('trim_failed')), 500
    return jsonify({'success': True, 'job_id': job_id, 'state': 'queued'}), 202


@recordings_bp.route('/api/recordings/<int:recording_id>/trim', methods=['GET'])
@login_required
def trim_recording_status(recording_id):
    """How the newest trim of a recording went: queued, processing, completed or failed."""
    from src.services.recording_trim import ERROR_CODES, trim_state

    # Whoever may edit the recording sees how a trim of it went
    recording, refused = recording_access.find(recording_id, current_user, recording_access.EDIT)
    if refused == recording_access.NOT_FOUND:
        return jsonify(api_error('recording_not_found')), 404
    if refused:
        return jsonify(api_error('recording_edit_denied')), 403
    state = trim_state(recording_id)
    if state.get('state') == 'failed':
        code = (state.get('error') or '').strip()
        state['code'] = code if code in ERROR_CODES else 'trim_failed'
        state['error'] = translate(f"server.apiError.{state['code']}")
    return jsonify(state)


@recordings_bp.route('/recording/<int:recording_id>/generate_summary', methods=['POST'])
@login_required
@audit.emits('recording.reprocessed')
def generate_summary_endpoint(recording_id):
    """Generate summary for a recording that doesn't have one.

    Optional JSON body:
      - custom_prompt (string): user-supplied summarization instructions.
      - prompt_mode ('replace' | 'append', default 'replace'): in 'replace'
        mode the custom prompt overrides the resolved default; in 'append'
        mode it is appended after the resolved default as additional context.
      - additional_instructions (string): added for this run after the prompt
        that runs (#584).
      - prompt_variables (object): replaces the recording's template variables.

    The checks, the clearing and the job parameters are those of
    reprocess_summary (src/services/reprocessing.py); this route queues a
    'summarize' job and answers with a message only.
    """
    from src.services.reprocessing import ReprocessError, queue_summary_reprocess, reprocess_error
    try:
        recording = db.session.get(Recording, recording_id)
        error = reprocess_error(recording, current_user, denied_key='summary_generate_denied')
        if error:
            return jsonify(api_error(error[0])), error[1]

        # Optional custom prompt + mode (issue / discussion #253)
        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        variables = data.get('prompt_variables')
        try:
            queue_summary_reprocess(recording, current_user,
                                    custom_prompt=data.get('custom_prompt'),
                                    prompt_mode=data.get('prompt_mode'),
                                    prompt_variables=variables if isinstance(variables, dict) else None,
                                    additional_instructions=data.get('additional_instructions'),
                                    job_type='summarize')
        except ReprocessError as e:
            return jsonify(api_error(e.code)), e.status
        current_app.logger.info(f"Queued summary generation for recording {recording_id}")

        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.summaryGenerationQueued')
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error starting summary generation for recording {recording_id}: {e}")
        return internal_error(e)



@recordings_bp.route('/recording/<int:recording_id>/update_speakers', methods=['POST'])
@login_required
@audit.emits('recording.edited')
def update_speakers(recording_id):
    """Updates speaker labels in a transcription with provided names."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_edit_denied')), 403

        from src.services.reprocessing import transcript_edit_error
        edit_error = transcript_edit_error(recording)
        if edit_error:
            return jsonify(api_error(edit_error)), 400

        data, body_error = json_object_body()
        if body_error:
            return body_error
        speaker_map = data.get('speaker_map')
        regenerate_summary = data.get('regenerate_summary', False)

        if speaker_map is None:
            return jsonify(api_error('no_speaker_map')), 400
        from src.utils.speaker_labels import speaker_map_name_too_long
        if speaker_map_name_too_long(speaker_map):
            return jsonify(api_error('speaker_name_too_long', max=MAX_SPEAKER_NAME_LENGTH)), 400

        # Same rename and follow-up steps as API v1 /speakers/assign (#412).
        from src.services.speaker_assignment import apply_speaker_names
        result = apply_speaker_names(recording, current_user, speaker_map, regenerate_summary)
        summary_queued = result['summary_queued']
        summary_deferred = result['summary_deferred']

        # Return recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.speakersUpdated'),
            'recording': recording_dict,
            'summary_queued': summary_queued,
            'summary_deferred': summary_deferred
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating speakers for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500



def _overlong_speaker_name(transcript_data, speaker_map, recording):
    """True when the speaker map, or a segment of a transcript a person
    edited, gives a name past the width of the speaker columns (#636). A
    segment speaker the stored transcript already shows is accepted, so an
    older transcript can still be saved."""
    from src.utils.speaker_labels import speaker_map_name_too_long, speaker_name_too_long
    if speaker_map_name_too_long(speaker_map):
        return True
    stored = None
    for segment in transcript_data:
        speaker = segment.get('speaker') if isinstance(segment, dict) else None
        if not speaker_name_too_long(speaker):
            continue
        if stored is None:
            try:
                old = json.loads(recording.transcription or '')
            except (json.JSONDecodeError, TypeError):
                old = None
            stored = {s.get('speaker') for s in old if isinstance(s, dict)} if isinstance(old, list) else set()
        if speaker not in stored:
            return True
    return False


@recordings_bp.route('/recording/<int:recording_id>/update_transcript', methods=['POST'])
@login_required
@audit.emits('recording.edited')
def update_transcript(recording_id):
    """Updates the complete transcript data including text edits and speaker changes."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_edit_denied')), 403

        from src.services.reprocessing import transcript_edit_error
        edit_error = transcript_edit_error(recording)
        if edit_error:
            return jsonify(api_error(edit_error)), 400

        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        transcript_data = data.get('transcript_data')
        speaker_map = data.get('speaker_map', {})
        regenerate_summary = data.get('regenerate_summary', False)

        if not transcript_data or not isinstance(transcript_data, list):
            return jsonify(api_error('invalid_transcript_data')), 400
        if _overlong_speaker_name(transcript_data, speaker_map, recording):
            return jsonify(api_error('speaker_name_too_long', max=MAX_SPEAKER_NAME_LENGTH)), 400

        # Apply the names exactly as update_speakers does, including the voice
        # profiles and snippets: this route saves the names whenever the user
        # also staged a line edit in the speaker modal.
        from src.services.voice_profiles import speech_seconds_by_label
        seconds_by_key = speech_seconds_by_label(transcript_data)
        speaker_names_used, label_to_name = apply_speaker_map(transcript_data, speaker_map, current_user)

        # Saved speakers first (update_speaker_usage commits on its own), so
        # the segments link to them in the same commit as the names.
        if speaker_names_used:
            update_speaker_usage(speaker_names_used)
        from src.services.speaker_links import link_list
        link_list(transcript_data, recording)

        # Save the updated transcript
        recording.transcription = json.dumps(transcript_data, ensure_ascii=False)
        recording.participants = participants_from_segments(transcript_data)

        from src.services.speaker import labels_typed_as_names
        update_voice_profiles(recording, label_to_name, current_user, seconds_by_key,
                              shown_as=labels_typed_as_names(speaker_map))

        audit.edited(recording, ['transcript', 'speakers' if speaker_map else None])
        db.session.commit()

        # The transcript text changed — rebuild Inquire chunks so semantic
        # search reflects the edits (names, corrections). Background + best-effort.
        reindex_recording_chunks_async(recording_id)

        # The edit is saved; on a recording that is processing the follow-up
        # summary waits for the end of the processing, and the reply says so
        # (summary_deferred).
        summary_queued, summary_deferred = False, None
        if regenerate_summary:
            current_app.logger.info(f"Queueing summary regeneration for recording {recording_id} after transcript update.")
            from src.services.reprocessing import follow_up_summary_after_edit
            summary_queued, summary_deferred = follow_up_summary_after_edit(recording, current_user)
        if not summary_queued:
            # Re-export the recording if auto-export is enabled; a queued
            # summary exports it when it is done.
            export_recording(recording_id)

        # Return recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.transcriptUpdated'),
            'recording': recording_dict,
            'summary_queued': summary_queued,
            'summary_deferred': summary_deferred
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating transcript for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500



@recordings_bp.route('/recording/<int:recording_id>/auto_identify_speakers', methods=['POST'])
@login_required
def auto_identify_speakers(recording_id, *, include_error_detail=True):
    """
    Automatically identifies speakers in a transcription using an LLM.
    Strips existing names and re-identifies all speakers from scratch.

    The v1 API route delegates here with ``include_error_detail=False`` so its
    error contract keeps the generic ``unexpected_error`` body and does not
    quote the transcript back.
    """
    from src.services.speaker_identification import identify_speakers_from_transcript
    from src.services.llm import LLMNotConfiguredError

    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # View access is enough; a recording that is processing is refused.
        from src.services.reprocessing import is_processing
        if is_processing(recording):
            return jsonify(api_error('recording_already_processing')), 400

        if not recording.transcription:
            return jsonify(api_error('no_transcription_for_identification')), 400

        try:
            transcription_data = json.loads(recording.transcription)
        except (json.JSONDecodeError, TypeError):
            return jsonify(api_error('transcription_format_unsupported_for_identification')), 400

        if not isinstance(transcription_data, list):
            return jsonify(api_error('transcription_format_unsupported_for_identification')), 400

        speaker_map = identify_speakers_from_transcript(transcription_data, current_user.id)

        if not speaker_map:
            return jsonify(api_error('no_speakers_in_transcription')), 400

        return jsonify({'success': True, 'speaker_map': speaker_map})

    except LLMNotConfiguredError:
        return jsonify(api_error('text_model_not_configured')), 503
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 503
    except Exception as e:
        # An LLM error can quote the transcript: metadata at ERROR, the text
        # and the traceback at DEBUG; the answer has the provider's short message.
        log_failure(current_app.logger, 'error',
                    f"Error during auto speaker identification for recording {recording_id}", e, traceback=True)
        if include_error_detail:
            return jsonify(api_error('unexpected_error_detail',
                                     detail=user_error_text(e, db.session.get(Recording, recording_id)))), 500
        return jsonify(api_error('unexpected_error')), 500

# --- Chat with Transcription ---


@recordings_bp.route('/recording/<int:recording_id>/reprocess_transcription', methods=['POST'])
@login_required
@audit.emits('recording.reprocessed')
def reprocess_transcription(recording_id):
    """Reprocess transcription for a given recording."""
    try:
        # Checks, clearing and settings are shared with every reprocess path (#412).
        from src.services.reprocessing import queue_transcription_reprocess, ReprocessError, reprocess_error
        recording = db.session.get(Recording, recording_id)
        error = reprocess_error(recording, current_user)
        if error:
            return jsonify(api_error(error[0])), error[1]

        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        overrides = {
            'min_speakers': data.get('min_speakers'),
            'max_speakers': data.get('max_speakers'),
            'hotwords': data.get('hotwords'),
            'initial_prompt': data.get('initial_prompt'),
            'transcription_model': data.get('transcription_model'),
        }
        if 'language' in data:
            overrides['language'] = data.get('language')
        try:
            queue_transcription_reprocess(recording, current_user, overrides)
        except ReprocessError as e:
            return jsonify(api_error(e.code)), e.status
        current_app.logger.info(f"Queued transcription reprocessing for recording {recording_id}")

        # Get queue position for response
        queue_position = job_queue.get_position_in_queue(recording.id)
        queue_status = job_queue.get_queue_status()

        # Return recording with per-user status and queue info
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.transcriptionReprocessingQueued'),
            'recording': recording_dict,
            'queue_position': queue_position,
            'queue_status': queue_status
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error reprocessing transcription for recording {recording_id}: {e}")
        return internal_error(e)




@recordings_bp.route('/recording/<int:recording_id>/reprocess_summary', methods=['POST'])
@login_required
@audit.emits('recording.reprocessed')
def reprocess_summary(recording_id):
    """Reprocess summary for a given recording (requires existing transcription)."""
    try:
        # Checks, clearing and job parameters are shared with every reprocess
        # path, including API v1 and the bulk action (#412).
        from src.services.reprocessing import queue_summary_reprocess, ReprocessError, reprocess_error
        recording = db.session.get(Recording, recording_id)
        error = reprocess_error(recording, current_user)
        if error:
            return jsonify(api_error(error[0])), error[1]

        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        try:
            queue_summary_reprocess(recording, current_user,
                                    custom_prompt=data.get('custom_prompt'),
                                    prompt_mode=data.get('prompt_mode'),
                                    prompt_variables=data.get('prompt_variables'),
                                    additional_instructions=data.get('additional_instructions'))
        except ReprocessError as e:
            return jsonify(api_error(e.code)), e.status
        current_app.logger.info(f"Queued summary reprocessing for recording {recording_id}")

        # Refresh recording to get updated status
        db.session.refresh(recording)

        # Return recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.summaryReprocessingStarted'),
            'recording': recording_dict
        })

    except HTTPException:
        # A body that cannot be read is the client's error (400 or 415), not a 500.
        raise
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error reprocessing summary for recording {recording_id}: {e}")
        return internal_error(e)


def _summary_prompt_recording(recording_id):
    """The recording and an error response for the summary prompt routes.

    Only editors can regenerate a summary, so both routes need edit access.
    """
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return None, (jsonify(api_error('recording_not_found')), 404)
    if not has_recording_access(recording, current_user, require_edit=True):
        return None, (jsonify(api_error('recording_reprocess_denied')), 403)
    return recording, None


@recordings_bp.route('/recording/<int:recording_id>/summary_prompt', methods=['GET'])
@login_required
def get_summary_prompt(recording_id):
    """The summary prompt the current user would regenerate with (#584).

    Returns {prompt, source, source_name, source_key, is_owner, save_target,
    start_from, used}. Only the current user's own prompts are included;
    used is the prompt of the current summary when their run produced it.
    """
    recording, error = _summary_prompt_recording(recording_id)
    if error:
        return error
    from src.services.summary_prompt import describe_summary_prompt
    return jsonify(describe_summary_prompt(recording, current_user))


@recordings_bp.route('/recording/<int:recording_id>/summary_prompt', methods=['POST'])
@login_required
def save_summary_prompt_route(recording_id):
    """Save an edited summary prompt to a tag, the folder or the user's default (#584).

    JSON body: {target: 'tag' | 'folder' | 'user', id, prompt}. Returns the
    prompt description as the GET route does.
    """
    recording, error = _summary_prompt_recording(recording_id)
    if error:
        return error
    from src.services.summary_prompt import SummaryPromptError, describe_summary_prompt, save_summary_prompt
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    try:
        save_summary_prompt(recording, current_user, data.get('target'), data.get('id'), data.get('prompt'))
    except SummaryPromptError as e:
        db.session.rollback()
        return jsonify(api_error(e.code)), e.status
    return jsonify(describe_summary_prompt(recording, current_user))



@recordings_bp.route('/recording/<int:recording_id>/regenerate_title', methods=['POST'])
@login_required
@audit.emits('recording.reprocessed')
def regenerate_title(recording_id):
    """Regenerate the AI title for a recording based on its existing transcription."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_edit_denied')), 403

        from src.services.reprocessing import is_processing
        if is_processing(recording):
            return jsonify(api_error('recording_already_processing')), 400

        # Same title step as processing (naming template, AI title, fallbacks), so
        # regenerating gives the title the pipeline would give (#412). The checks
        # below apply only when the title needs an LLM call.
        from src.services.titling import compute_title, needs_ai_title
        if needs_ai_title(recording):
            if not recording.transcription or len(recording.transcription.strip()) < 10:
                return jsonify(api_error('no_transcription_for_title')), 400

            if is_transcription_error(recording.transcription):
                return jsonify(api_error('title_blocked_transcription_failed')), 400

            if not _text_model_configured():
                return jsonify(api_error('title_openrouter_not_configured')), 503

        new_title = compute_title(recording, raise_budget_errors=True)
        if not new_title:
            return jsonify(api_error('title_generation_failed')), 500

        recording.title = new_title
        recording.title_source = 'auto'
        audit.record_in_tx('recording.reprocessed', recording=recording, details={'kind': 'title'})
        db.session.commit()
        # Keep the exported file in step with the new title, as /save does.
        try:
            export_recording(recording.id)
        except Exception as export_error:
            current_app.logger.warning(f"Export after title regeneration failed for {recording.id}: {export_error}")

        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'title': new_title,
            'recording': recording_dict
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error regenerating title for recording {recording_id}: {e}")
        return internal_error(e)


@recordings_bp.route('/recording/<int:recording_id>/reset_status', methods=['POST'])
@login_required
def reset_status(recording_id):
    """Resets the status of a stuck or failed recording."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_modify_denied')), 403

        # Allow resetting if it's stuck or failed. QUEUED is included for a
        # recording whose job never ran: reprocess refuses it as "already
        # being processed", so this is its only way out. STITCHING is
        # included for a live recording whose stitch job was never queued;
        # its session and chunks are kept (RESETTABLE_STATUSES).
        if recording.status in RESETTABLE_STATUSES:
            from src.services.recording_outcome import mark_failed
            mark_failed(recording, "Manually reset from stuck or failed state.")
            # A reset drops the summary an edit deferred.
            from src.services.reprocessing import clear_deferred_follow_up_summary
            clear_deferred_follow_up_summary(recording)
            # A job still waiting in the queue would claim the recording
            # later and overwrite the reset. A running job cannot be stopped
            # from here; it finishes on its own and sets a final status.
            from src.services import job_actions
            job_actions.retire_waiting_jobs(recording.id)
            db.session.commit()
            current_app.logger.info(f"Manually reset status for recording {recording_id} to FAILED.")

            # Return recording with per-user status
            recording_dict = _web_recording(recording)
            return jsonify({'success': True, 'message': translate('server.apiMessage.recordingStatusReset'), 'recording': recording_dict})
        else:
            return jsonify(api_error('recording_not_resettable', status=recording.status)), 400

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error resetting status for recording {recording_id}: {e}")
        return internal_error(e)

# --- Authentication Routes ---


def _assistant_library_tools():
    """Whether the recording panel offers the library tools (Ambrose 2b):
    Inquire and its agent both on."""
    from src.services.inquire_agent import agent_enabled
    return bool(ENABLE_INQUIRE_MODE and agent_enabled())


def _text_model_configured():
    from src.services import llm_config
    return llm_config.is_configured('text')


def _chat_model_configured():
    from src.services import llm_config
    return llm_config.is_configured('chat')


@recordings_bp.route('/')
@recordings_bp.route('/recordings/<int:recording_id>')
@recordings_bp.route('/label/<label_name>')
@login_required
def index(recording_id=None, label_name=None):
    # recording_id is a deep link (#301): the server just serves the SPA shell
    # here; the frontend reads it from the path and pre-selects the recording.
    # label_name works the same way for /label/<name>: the shell is served and
    # the frontend resolves the name against the viewer's own accessible tags
    # and applies it as the tag filter, so one link points at a group of
    # recordings. Neither value is used server-side.
    # Check if user is a group admin
    is_team_admin = GroupMembership.query.filter_by(
        user_id=current_user.id,
        role='admin'
    ).first() is not None

    # Pass the ASR config, inquire mode config, and user language preference to the template
    user_language = current_user.ui_language if current_user.is_authenticated and current_user.ui_language else 'en'

    # Default target language for the translation modal: the account's
    # preferred output language, falling back to the interface language
    # (translation spec). The endpoint applies the same fallback when no
    # target is sent, so the modal simply shows what will be used.
    default_translation_language = ''
    if current_user.is_authenticated:
        if getattr(current_user, 'output_language', None):
            default_translation_language = _canonical_translation_language(current_user.output_language) or ''
        if not default_translation_language:
            from src.utils.language import output_language_name_for_code
            default_translation_language = output_language_name_for_code(user_language) or ''

    # The "Audio removed" filter matters when retention removes audio; users
    # who can delete recordings can also remove audio by hand.
    from src.services.folder_assign import folders_enabled
    from src.services.recording_deletion import may_delete_recordings
    enable_audio_removed_filter = ((_self.ENABLE_AUTO_DELETION and _self.DELETION_MODE == 'audio_only')
                                   or may_delete_recordings(current_user))

    # The capabilities of the default connector: the default model saved in
    # System settings, else the environment. Without a connector every
    # capability is off. The deprecated flag decides only with
    # USE_NEW_TRANSCRIPTION_ARCHITECTURE=false.
    legacy_asr = USE_ASR_ENDPOINT and not USE_NEW_TRANSCRIPTION_ARCHITECTURE
    connector_supports_diarization = legacy_asr
    connector_supports_speaker_count = legacy_asr  # ASR endpoint supports min/max speakers
    connector_supports_exact_speaker_count = False  # Exact-N connectors (openasr) declare it (#362)
    connector_supports_hotwords = legacy_asr
    connector_supports_initial_prompt = legacy_asr
    connector_supports_language = legacy_asr
    if USE_NEW_TRANSCRIPTION_ARCHITECTURE:
        try:
            from src.services import asr_config
            connector = asr_config.default_connector()
            if connector:
                connector_supports_diarization = connector.supports_diarization
                connector_supports_speaker_count = connector.supports_speaker_count_control
                connector_supports_exact_speaker_count = connector.supports_exact_speaker_count
                connector_supports_hotwords = connector.supports_hotwords
                connector_supports_initial_prompt = connector.supports_initial_prompt
                connector_supports_language = connector.supports_language_selection
        except Exception as e:
            current_app.logger.warning(f"Could not get connector capabilities: {e}")

    # Phase B of #287 (c)(d): server-side chunk streaming for in-app
    # recordings. Off by default; enabling the env var flips the
    # data-server-recording-chunks attribute and the audio composable
    # opens an /upload/session for each in-app recording instead of
    # accumulating the whole blob in RAM.
    server_recording_chunks_enabled = os.environ.get(
        'ENABLE_SERVER_RECORDING_CHUNKS', 'false'
    ).lower() == 'true'

    # Disable browser microphone/recording in the frontend (see the same
    # setting in src/app.py for the Permissions-Policy side). When ON, the
    # data-microphone-disabled attribute hides the "Record" tab and the
    # frontend never calls getUserMedia/getDisplayMedia. The microphone is
    # enabled by default; the hot setting disable_browser_recording
    # (.env DISABLE_BROWSER_RECORDING) disables it explicitly, and a value
    # saved in System Settings applies at the next read.
    microphone_disabled = _self.DISABLE_BROWSER_RECORDING

    # Absolute hours ceiling on in-app recordings (Phase C of #287 c/d).
    # Replaces the legacy hard-stop-on-size behaviour for users with
    # server-side streaming enabled; size-based stop still applies as a
    # fallback when streaming is off.
    try:
        recording_max_hours = float(os.environ.get('RECORDING_MAX_HOURS', '8'))
    except (TypeError, ValueError):
        recording_max_hours = 8.0

    # MediaRecorder timeslice (seconds) for in-app recordings: how often a
    # chunk is emitted and streamed to the server. Smaller = finer crash
    # recovery but more requests / files / DB commits; larger = less server
    # load. Default 5s. At scale (many concurrent recorders on SQLite) raise
    # this and/or RECORDING_SESSION_COMMIT_BATCH_SIZE. Clamped to [1, 60].
    try:
        recording_chunk_seconds = int(float(os.environ.get('RECORDING_CHUNK_SECONDS', '5')))
    except (TypeError, ValueError):
        recording_chunk_seconds = 5
    recording_chunk_seconds = max(1, min(60, recording_chunk_seconds))

    # Video bitrate cap (kbps) for the opt-in tab/window/screen video capture
    # (#303). Screen content compresses well, so the 2500 kbps default keeps
    # an hour of capture near 1 GB. Clamped to [100, 50000].
    try:
        recording_video_kbps = int(float(os.environ.get('RECORDING_VIDEO_KBPS', '2500')))
    except (TypeError, ValueError):
        recording_video_kbps = 2500
    recording_video_kbps = max(100, min(50000, recording_video_kbps))

    return render_template('index.html',
                         use_asr_endpoint=USE_ASR_ENDPOINT,  # Backwards compat
                         connector_supports_diarization=connector_supports_diarization,
                         connector_supports_speaker_count=connector_supports_speaker_count,
                         connector_supports_exact_speaker_count=connector_supports_exact_speaker_count,
                         connector_supports_hotwords=connector_supports_hotwords,
                         connector_supports_initial_prompt=connector_supports_initial_prompt,
                         connector_supports_language=connector_supports_language,
                         inquire_mode_enabled=ENABLE_INQUIRE_MODE,
                         enable_audio_removed_filter=enable_audio_removed_filter,
                         enable_internal_sharing=_self.ENABLE_INTERNAL_SHARING,
                         enable_folders=folders_enabled(),
                         user_language=user_language,
                         default_translation_language=default_translation_language,
                         is_team_admin=is_team_admin,
                         server_recording_chunks_enabled=server_recording_chunks_enabled,
                         microphone_disabled=microphone_disabled,
                         recording_max_hours=recording_max_hours,
                         # How long the offline recorder's note lasts after
                         # this load (REMEMBER_COOKIE_DAYS, #650).
                         remember_cookie_days=current_app.config['REMEMBER_COOKIE_DURATION'].days,
                         recording_chunk_seconds=recording_chunk_seconds,
                         recording_video_kbps=recording_video_kbps,
                         text_model_configured=_text_model_configured())


@recordings_bp.route('/recordings', methods=['GET'])
def get_recordings():
    """Legacy list route: redirect to the paginated list, logging each hit.

    The previous handler materialised every owned recording into one
    unbounded JSON array. The paginated endpoint below is what the web
    app uses; this redirect keeps any remaining callers working through
    it while the warning line shows whether the legacy route still sees
    use, ahead of a later removal decision. The query string is
    forwarded verbatim and is never written to the log.
    """
    current_app.logger.warning("Legacy GET /recordings redirected to /api/recordings")
    target = url_for('recordings.get_recordings_paginated')
    if request.query_string:
        # Raw bytes forwarded unchanged: latin-1 round-trips any byte, so
        # odd input cannot fail here, and percent-encoded (ASCII) query
        # strings pass through exactly as sent.
        target = f"{target}?{request.query_string.decode('latin-1')}"
    return redirect(target, code=302)


@recordings_bp.route('/api/recordings', methods=['GET'])
@login_required
def get_recordings_paginated():
    """Get recordings with pagination and server-side filtering (includes shared recordings)."""
    # A folder id or page past the column range names nothing: 400 (#664)
    arg_error = id_args_error(('folder', 'page', 'per_page'))
    if arg_error:
        return arg_error
    try:
        # Parse query parameters
        page = max(request.args.get('page', 1, type=int), 1)
        per_page = min(max(request.args.get('per_page', 25, type=int), 1), 100)  # Cap at 100 per page
        search_query = request.args.get('q', '').strip()
        # 'archived' is the user's own archive (#394); 'audio_removed' is the
        # state left when the media file was deleted and the transcript kept.
        show_archived = request.args.get('archived', '').lower() == 'true'
        show_audio_removed = request.args.get('audio_removed', '').lower() == 'true'
        show_shared = request.args.get('shared', '').lower() == 'true'
        show_starred = request.args.get('starred', '').lower() == 'true'
        show_inbox = request.args.get('inbox', '').lower() == 'true'
        needs_transcription = request.args.get('needs_transcription', '').lower() == 'true'
        needs_summary = request.args.get('needs_summary', '').lower() == 'true'
        needs_speakers = request.args.get('needs_speakers', '').lower() == 'true'
        sort_by = request.args.get('sort_by', 'created_at')  # 'created_at' or 'meeting_date'
        folder_filter = request.args.get('folder', '').strip()  # folder_id or 'none' for no folder
        status_filter = request.args.get('status', '').strip().upper()  # e.g. 'COMPLETED' (used by the merge picker)

        # The recordings listed for the user (recording_access.listed_condition),
        # as a condition: no bound parameter per accessible recording.
        stmt = select(Recording).where(listed_condition(current_user.id, 'all'))

        # Apply status filter (AND with other filters). Used by the merge picker
        # to request only mergeable (COMPLETED) recordings server-side.
        if status_filter:
            stmt = stmt.where(Recording.status == status_filter)

        # Audio removed filter (AND with other filters)
        if show_audio_removed:
            stmt = stmt.where(Recording.audio_deleted_at.is_not(None))

        # Archive: the archived view shows only archived recordings; the main
        # list hides them, except in search results, so archiving never makes
        # a recording unfindable.
        from src.services.recording_state import archived_condition
        if show_archived:
            stmt = stmt.where(archived_condition(Recording, current_user.id))
        elif not search_query:
            stmt = stmt.where(db.not_(archived_condition(Recording, current_user.id)))

        # Apply shared filter (AND with other filters)
        if show_shared:
            # Only show recordings shared with current user (not owned by them)
            stmt = stmt.where(not_owned_condition(current_user))

        # Apply starred filter (AND with other filters)
        # For starred/inbox we need to consider both owned recordings and shared recordings
        if show_starred:
            from src.models.sharing import SharedRecordingState
            # For owned recordings: check Recording.is_highlighted
            # For shared recordings: check SharedRecordingState.is_highlighted
            starred_subq = select(SharedRecordingState.recording_id).where(
                db.and_(
                    SharedRecordingState.user_id == current_user.id,
                    SharedRecordingState.is_highlighted == True
                )
            ).scalar_subquery()
            stmt = stmt.where(
                db.or_(
                    db.and_(owned_condition(current_user), Recording.is_highlighted == True),
                    Recording.id.in_(starred_subq)
                )
            )

        # Apply inbox filter (AND with other filters)
        if show_inbox:
            from src.models.sharing import SharedRecordingState
            # For owned recordings: check Recording.is_inbox
            # For shared recordings: check SharedRecordingState.is_inbox
            inbox_subq = select(SharedRecordingState.recording_id).where(
                db.and_(
                    SharedRecordingState.user_id == current_user.id,
                    SharedRecordingState.is_inbox == True
                )
            ).scalar_subquery()
            stmt = stmt.where(
                db.or_(
                    db.and_(owned_condition(current_user), Recording.is_inbox == True),
                    Recording.id.in_(inbox_subq)
                )
            )

        # Apply folder filter (AND with other filters)
        if folder_filter:
            if folder_filter.lower() == 'none':
                # Recordings with no folder the user sees
                from src.services.recording_access import no_visible_folder_condition
                stmt = stmt.where(no_visible_folder_condition(current_user))
            elif folder_filter.isdecimal():
                folder_id = int(folder_filter)
                # include_children=true adds the folder's descendants (#585).
                if request.args.get('include_children', '').lower() == 'true':
                    from src.services.folder_tree import folder_filter_ids
                    stmt = stmt.where(Recording.folder_id.in_(folder_filter_ids(folder_id)))
                else:
                    stmt = stmt.where(Recording.folder_id == folder_id)
                # Only through a folder the user sees on the recording, so a
                # personal folder of another user cannot be probed through a
                # shared recording (#851).
                from src.services.recording_access import visible_folder_condition
                stmt = stmt.where(visible_folder_condition(current_user))
            else:
                # A bad value is refused, not ignored (#514).
                return jsonify({'error': translate('server.apiError.invalid_folder_id'),
                                'code': 'invalid_parameter'}), 400

        if needs_transcription:
            stmt = stmt.where(needs_transcription_condition())

        if needs_summary:
            stmt = stmt.where(needs_summary_condition())

        if needs_speakers:
            stmt = stmt.where(needs_speakers_condition())

        # Apply search filters if provided
        text_query = ''
        if search_query:
            # Extract date filters. A token starts the query or follows a
            # space, so a word such as candidate:x stays text (#631).
            date_filters = re.findall(r'(?<!\S)date:(\S+)', search_query.lower())
            date_from_filters = re.findall(r'(?<!\S)date_from:(\S+)', search_query.lower())
            date_to_filters = re.findall(r'(?<!\S)date_to:(\S+)', search_query.lower())
            tag_filters = re.findall(r'tag:(\S+)', search_query.lower())
            speaker_filters = re.findall(r'speaker:(\S+)', search_query.lower())

            # Remove special syntax to get text search
            text_query = re.sub(r'(?<!\S)date:\S+', '', search_query, flags=re.IGNORECASE)
            text_query = re.sub(r'(?<!\S)date_from:\S+', '', text_query, flags=re.IGNORECASE)
            text_query = re.sub(r'(?<!\S)date_to:\S+', '', text_query, flags=re.IGNORECASE)
            text_query = re.sub(r'tag:\S+', '', text_query, flags=re.IGNORECASE)
            text_query = re.sub(r'speaker:\S+', '', text_query, flags=re.IGNORECASE).strip()

            # Apply date filters (#412). Each filter is a range of local calendar
            # days in the viewer's timezone (sent by the browser, else the account
            # zone), converted to UTC because meeting_date / created_at are stored
            # as naive UTC. Ranges are half-open [start, end): the last day is
            # included up to midnight (date_to and lastmonth dropped it before).
            from src.utils.timezones import local_day_start_utc, now_local, request_timezone
            _zone = request_timezone(request.args.get('tz'), current_user)
            _today = now_local(_zone).date()

            def _days(first, after_last=None):
                start_utc = local_day_start_utc(first, _zone)
                end_utc = local_day_start_utc(after_last, _zone) if after_last else None
                meeting = [Recording.meeting_date >= start_utc]
                created = [Recording.created_at >= start_utc]
                if end_utc is not None:
                    meeting.append(Recording.meeting_date < end_utc)
                    created.append(Recording.created_at < end_utc)
                return db.or_(db.and_(*meeting),
                              db.and_(Recording.meeting_date.is_(None), *created))

            def _month_start(year, month):
                return date(year, month, 1)

            def _next_month(d):
                return date(d.year + (d.month == 12), d.month % 12 + 1, 1)

            # A date that is not a day, month or year from 1800 to 2100 is
            # refused, as a bad folder id is, not dropped (#631).
            def _bad_date(field):
                key = 'invalid_date_preset' if field == 'date' else 'invalid_date_filter'
                return jsonify({'error': translate(f'server.apiError.{key}', field=field),
                                'code': 'invalid_parameter'}), 400

            for field, values in (('date_from', date_from_filters), ('date_to', date_to_filters)):
                if any(filter_day(v) is None for v in values):
                    return _bad_date(field)

            for date_filter in date_filters:
                if date_filter == 'today':
                    stmt = stmt.where(_days(_today, _today + timedelta(days=1)))
                elif date_filter == 'yesterday':
                    stmt = stmt.where(_days(_today - timedelta(days=1), _today))
                elif date_filter == 'thisweek':
                    stmt = stmt.where(_days(_today - timedelta(days=_today.weekday())))
                elif date_filter == 'lastweek':
                    this_week = _today - timedelta(days=_today.weekday())
                    stmt = stmt.where(_days(this_week - timedelta(days=7), this_week))
                elif date_filter == 'thismonth':
                    stmt = stmt.where(_days(_today.replace(day=1)))
                elif date_filter == 'lastmonth':
                    this_month = _today.replace(day=1)
                    last_month = (this_month - timedelta(days=1)).replace(day=1)
                    stmt = stmt.where(_days(last_month, this_month))
                elif re.match(r'^\d{4}-\d{2}-\d{2}$', date_filter):
                    target = filter_day(date_filter)
                    if target is None:
                        return _bad_date('date')
                    stmt = stmt.where(_days(target, target + timedelta(days=1)))
                elif re.match(r'^\d{4}-\d{2}$', date_filter):
                    year, month = map(int, date_filter.split('-'))
                    if not (1 <= month <= 12 and filter_year_ok(year)):
                        return _bad_date('date')
                    first = _month_start(year, month)
                    stmt = stmt.where(_days(first, _next_month(first)))
                elif re.match(r'^\d{4}$', date_filter):
                    year = int(date_filter)
                    if not filter_year_ok(year):
                        return _bad_date('date')
                    stmt = stmt.where(_days(date(year, 1, 1), date(year + 1, 1, 1)))
                else:
                    return _bad_date('date')

            # Apply date range filters (date_to includes that whole day)
            # (Checked above: each value is a day from 1800 to 2100.)
            if date_from_filters:
                stmt = stmt.where(_days(filter_day(date_from_filters[0])))

            if date_to_filters:
                date_to = filter_day(date_to_filters[0])
                end_utc = local_day_start_utc(date_to + timedelta(days=1), _zone)
                stmt = stmt.where(db.or_(
                    Recording.meeting_date < end_utc,
                    db.and_(Recording.meeting_date.is_(None), Recording.created_at < end_utc)))

            # Apply tag filters
            if tag_filters:
                # Join with tags table and filter by tag names
                tag_conditions = []
                for tag_filter in tag_filters:
                    # Replace underscores back to spaces for matching
                    tag_name = tag_filter.replace('_', ' ')
                    # Exact, case-insensitive: the filter is built from a tag
                    # the user picked (sidebar chip, or a /label/<name> link),
                    # so 'foo' must not also drag in 'foobar'. Equality is
                    # used over ilike so '%' and '_' in a tag name stay literal.
                    tag_conditions.append(text_equals(Tag.name, tag_name))

                # Only the tags the user sees (visible_tag_ids), so a private
                # tag of another user on a shared recording matches nothing,
                # like a name that does not exist.
                from src.services.library_labels import visible_tag_ids
                named = db.session.execute(select(Tag.id).where(db.or_(*tag_conditions))).scalars().all()
                stmt = stmt.join(RecordingTag).where(
                    RecordingTag.tag_id.in_(sorted(visible_tag_ids(current_user.id, named))))

            # Apply speaker filters
            if speaker_filters:
                speaker_conditions = []
                from src.utils.speaker_labels import is_generic_speaker_label
                for speaker_filter in speaker_filters:
                    # A diarization label (speaker:SPEAKER_00) names nobody:
                    # the filter is ignored.
                    if is_generic_speaker_label(speaker_filter):
                        continue
                    # Replace underscores back to spaces for matching
                    speaker_name = speaker_filter.replace('_', ' ')
                    speaker_conditions.append(text_contains(Recording.participants, speaker_name))
                if speaker_conditions:
                    stmt = stmt.where(db.or_(*speaker_conditions))

            # Apply text search
            if text_query:
                from src.models.sharing import SharedRecordingState

                # Search in user-specific notes:
                # - For owned recordings: search Recording.notes
                # - For shared recordings: search SharedRecordingState.personal_notes

                # Every character typed is matched literally (#485)
                text_conditions = [
                    text_contains(Recording.title, text_query),
                    text_contains(Recording.participants, text_query),
                    transcript_contains(Recording.transcription, text_query),
                    # Search owner's notes for owned recordings
                    db.and_(
                        owned_condition(current_user),
                        text_contains(Recording.notes, text_query)
                    )
                ]

                # Add search for personal notes in shared recordings
                # Use a subquery to check if personal_notes match
                shared_notes_subq = select(SharedRecordingState.recording_id).where(
                    db.and_(
                        SharedRecordingState.user_id == current_user.id,
                        text_contains(SharedRecordingState.personal_notes, text_query)
                    )
                ).scalar_subquery()

                text_conditions.append(Recording.id.in_(shared_notes_subq))

                stmt = stmt.where(db.or_(*text_conditions))

        # Apply ordering based on sort_by parameter
        if sort_by == 'meeting_date':
            # Sort by meeting_date first, fall back to created_at if no meeting_date
            stmt = stmt.order_by(
                db.case(
                    (Recording.meeting_date.is_not(None), Recording.meeting_date),
                    else_=db.func.date(Recording.created_at)
                ).desc(),
                Recording.created_at.desc()
            )
        else:
            # Default: sort by created_at (upload/processing date)
            stmt = stmt.order_by(Recording.created_at.desc())

        # Get total count for pagination info; the order does not change the
        # count, so it is left out of the counting query (D#441)
        offset = (page - 1) * per_page
        if text_query:
            # A text search reads every transcript, so it runs once: all
            # matching ids in list order give the total and the page.
            ids = db.session.execute(stmt.with_only_columns(
                Recording.id, maintain_column_froms=True)).scalars().all()
            total_count = len(ids)
            page_ids = ids[offset:offset + per_page]
            stmt = select(Recording).where(Recording.id.in_(page_ids))
        else:
            count_stmt = select(db.func.count()).select_from(stmt.order_by(None).subquery())
            total_count = db.session.execute(count_stmt).scalar()
            stmt = stmt.offset(offset).limit(per_page)

        # Execute query. Tags, folders and their names load for the whole
        # page, and the long text columns the list never shows stay behind (D#483).
        from src.services.recording_list import RecordingListBatch, list_load_options
        recordings = db.session.execute(stmt.options(*list_load_options())).scalars().all()
        if text_query:
            by_id = {r.id: r for r in recordings}
            recordings = [by_id[i] for i in page_ids if i in by_id]

        # Batch-load this viewer's shares for the page so serialization can resolve
        # the #314 share-reason tag/folder without an N+1 query.
        page_rec_ids = [r.id for r in recordings]
        share_map = recording_access.shares_of(current_user, page_rec_ids)

        # What the rows need beyond their own columns, read once for the page
        # rather than per row (D#483)
        batch = RecordingListBatch(recordings, current_user, share_map)
        editable_ids = editable_recording_ids(recordings, current_user, share_map)
        from src.services.recording_deletion import delete_refusal, may_delete_recordings
        may_delete = may_delete_recordings(current_user)  # read once for the list

        # Enrich recordings with sharing metadata
        enriched_recordings = []
        for recording in recordings:
            rec_dict = recording.to_list_dict(viewer_user=current_user, share_map=share_map, batch=batch)

            # Add sharing metadata
            owns = is_owner(recording, current_user)
            rec_dict['is_owner'] = owns

            # Get per-user status (owner uses Recording fields, recipients use SharedRecordingState)
            user_inbox, user_highlighted = batch.user_status(recording)
            rec_dict['is_inbox'] = user_inbox
            rec_dict['is_highlighted'] = user_highlighted
            rec_dict['is_archived'] = batch.user_archived(recording)

            # Add edit permission info (has_recording_access rules)
            rec_dict['can_edit'] = recording.id in editable_ids

            # Whether the delete route would accept it (recording_deletion)
            rec_dict['can_delete'] = delete_refusal(current_user, recording, via_api=False,
                                                    allowed=may_delete) is None

            if not owns:
                # This is a shared recording - get owner info and share permissions
                owner = batch.owners.get(recording.user_id)
                rec_dict['owner_username'] = _owner_username_for_recipient(owner)
                rec_dict['is_shared'] = True
                # Don't show outgoing share count for recordings you don't own
                rec_dict['shared_with_count'] = 0
                rec_dict['public_share_count'] = 0

                # Get share permissions (reuse the batched map)
                share = share_map.get(recording.id)

                if share:
                    rec_dict['share_info'] = {
                        'share_id': share.id,
                        'owner_username': _owner_username_for_recipient(owner),
                        'can_edit': share.can_edit,
                        'can_reshare': share.can_reshare,
                        'shared_at': share.created_at.isoformat()
                    }
                else:
                    # Fallback if share record not found (shouldn't happen)
                    rec_dict['share_info'] = {
                        'can_edit': False,
                        'can_reshare': False
                    }
            else:
                rec_dict['is_shared'] = False

            # Check if recording has group tags (among the tags shown)
            has_group_tags = any(tag.is_group_tag for tag in batch.display_tags(recording))
            rec_dict['has_group_tags'] = has_group_tags

            enriched_recordings.append(rec_dict)

        # Calculate pagination metadata
        total_pages = (total_count + per_page - 1) // per_page
        has_next = page < total_pages
        has_prev = page > 1

        response = jsonify({
            'recordings': enriched_recordings,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total_count,
                'total_pages': total_pages,
                'has_next': has_next,
                'has_prev': has_prev
            }
        })
        from src.services.recording_changes import WEB_CACHE_CONTROL, list_etag_response
        return list_etag_response(response, total_count, cache_control=WEB_CACHE_CONTROL)

    except Exception as e:
        current_app.logger.error(f"Error fetching paginated recordings: {e}")
        return internal_error(e)


@recordings_bp.route('/save', methods=['POST'])
@login_required
def save_metadata():
    """Save recording metadata (title, participants, notes, summary, etc.)."""
    # The body is read before the try, so a body that cannot be read is a
    # 400 or 415, and the handler below never formats an unread body (#654).
    data, body_error = json_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    if not isinstance(data, dict):
        return jsonify(api_error('body_must_be_object')), 400
    recording_id = data.get('id')
    try:
        if not recording_id:
            return jsonify(api_error('no_recording_id')), 400

        recording = db.session.get(Recording, recording_id)
        # Check if user has at least view access
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # Wrong types and over-long values are refused before any change (#624)
        error = metadata_error(data, {'title': recording.title, 'participants': recording.participants,
                                      'notes': recording.get_user_notes(current_user),
                                      'summary': recording.summary})
        if error:
            return jsonify(error), 400

        # Handle notes separately - no edit permission required (user-specific)
        if 'notes' in data:
            if is_owner(recording, current_user):
                # Owner saves to Recording.notes
                # Stored as written: notes and summaries are Markdown, and the
                # HTML cleaner would turn "> quote" into "&gt; quote". They are
                # cleaned when converted to HTML (md_to_html), the only form ever
                # shown as HTML.
                recording.notes = data['notes']
            else:
                # Shared user saves to personal_notes (requires SharedRecordingState)
                from src.models.sharing import SharedRecordingState
                state = SharedRecordingState.query.filter_by(
                    recording_id=recording.id,
                    user_id=current_user.id
                ).first()

                if not state:
                    # Create SharedRecordingState if it doesn't exist
                    state = SharedRecordingState(
                        recording_id=recording.id,
                        user_id=current_user.id,
                        is_inbox=True,
                        is_highlighted=False
                    )
                    db.session.add(state)

                state.personal_notes = data['notes']

        # Determine if any fields requiring edit permission are being updated
        edit_fields = ['title', 'participants', 'summary', 'meeting_date']
        requires_edit = any(field in data for field in edit_fields)

        # If edit fields are present, check for edit permission
        if requires_edit and not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_edit_denied')), 403

        # Update fields requiring edit permission
        if requires_edit:
            if 'title' in data:
                if data['title'] != recording.title:
                    recording.title_source = 'user'
                recording.title = data['title']
            if 'participants' in data:
                from src.utils.speaker_labels import clean_participants
                recording.participants = clean_participants(data['participants'])
            if 'summary' in data:
                recording.summary = data['summary']
                # An edited summary keeps its prompt; an emptied one has none.
                if not (data['summary'] or '').strip():
                    recording.clear_summary_prompt_used()
            if 'meeting_date' in data:
                # One reading for every path (src/utils/dates.py). A value
                # that is not a date leaves the stored date as it is; the
                # other fields of the save are kept.
                try:
                    recording.meeting_date = parse_meeting_date(data['meeting_date'])
                except MeetingDateError as e:
                    current_app.logger.warning(f"Could not parse meeting_date '{data.get('meeting_date')}': {e}")

        # Handle per-user status fields (only requires view permission)
        if 'is_inbox' in data or 'is_highlighted' in data:
            set_user_recording_status(
                recording,
                current_user,
                is_inbox=data.get('is_inbox'),
                is_highlighted=data.get('is_highlighted')
            )
        if 'is_archived' in data:
            from src.services.recording_state import set_user_archived
            set_user_archived(recording, current_user, data.get('is_archived'))

        # The notes of a recipient are personal notes, not an edit of the recording.
        audit.edited(recording, [f for f in edit_fields if requires_edit and f in data]
                     + (['notes'] if 'notes' in data and is_owner(recording, current_user) else []))
        db.session.commit()

        # Re-export the recording if auto-export is enabled and editable fields were changed
        if requires_edit:
            export_recording(recording_id)

        # Return recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({'success': True, 'recording': recording_dict})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error saving metadata for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error_saving')), 500


def apply_transcription_update(recording_id, new_transcription=None, new_translation=None):
    """Canonical transcript/translation persistence shared by web and /api/v1.

    Returns ``(recording, None)`` on success or ``(None, (response, status))`` on error.
    """
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return None, (jsonify(api_error('recording_not_found')), 404)

    if not has_recording_access(recording, current_user, require_edit=True):
        return None, (jsonify(api_error('recording_edit_denied')), 403)

    from src.services.reprocessing import transcript_edit_error
    edit_error = transcript_edit_error(recording)
    if edit_error:
        return None, (jsonify(api_error(edit_error)), 400)

    if new_transcription is None and new_translation is None:
        return None, (jsonify(api_error('no_transcription_data')), 400)

    # The incoming data could be a JSON string (from ASR edit) or plain text
    if new_transcription is not None:
        recording.transcription = new_transcription
    if new_translation is not None:
        recording.transcription_translation = new_translation
        # Keep transcription_translation_language unchanged.

    audit.edited(recording, ['transcript' if new_transcription is not None else None,
                             'translation' if new_translation is not None else None])
    db.session.commit()
    current_app.logger.info(f"Transcription for recording {recording_id} was updated.")

    # Re-export the recording if auto-export is enabled
    export_recording(recording_id)
    return recording, None


@recordings_bp.route('/recording/<int:recording_id>/update_transcription', methods=['POST'])
@login_required
@audit.emits('recording.edited')
def update_transcription(recording_id):
    """Updates the transcription content for a recording."""
    try:
        from src.services.reprocessing import transcript_edit_error
        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        rec = db.session.get(Recording, recording_id)
        if not rec or not has_recording_access(rec, current_user):
            return jsonify(api_error('recording_not_found')), 404
        if not has_recording_access(rec, current_user, require_edit=True):
            return jsonify(api_error('permission_denied')), 403
        if (edit_err := transcript_edit_error(rec)):
            return jsonify(api_error(edit_err)), 400
        recording, error = apply_transcription_update(
            recording_id,
            new_transcription=data.get('transcription'),
            new_translation=data.get('transcription_translation'),
        )
        if error:
            return error

        # Return recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({'success': True, 'message': translate('server.apiMessage.transcriptionUpdated'), 'recording': recording_dict})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating transcription for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error_updating_transcription')), 500


from src.utils.language import canonical_translation_language as _canonical_translation_language


@recordings_bp.route('/recording/<int:recording_id>/translate_transcription', methods=['POST'])
@login_required
@audit.emits('recording.reprocessed')
def translate_transcription(recording_id):
    """Queue a translation of a recording's transcription."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_edit_denied')), 403

        from src.services.reprocessing import is_processing
        if is_processing(recording):
            return jsonify(api_error('recording_already_processing')), 400

        if not recording.transcription or len(recording.transcription.strip()) < 10:
            return jsonify(api_error('translation_no_transcription')), 400

        from src.utils.error_formatting import is_transcription_error
        if is_transcription_error(recording.transcription):
            return jsonify(api_error('translation_blocked_transcription_failed')), 400

        from src.services import llm
        if not llm.TRANSLATION_MODEL_CONFIGURED:
            return jsonify(api_error('translation_llm_not_configured')), 503

        data, body_error = json_object_body(optional=True)
        if body_error:
            return body_error
        raw_target = data.get('target_language')

        if raw_target is None or str(raw_target).strip() == '':
            # Resolve to the user's output language, then interface language.
            target_language = None
            if getattr(current_user, 'output_language', None):
                target_language = _canonical_translation_language(current_user.output_language)
            if not target_language:
                try:
                    from src.utils.language import output_language_name_for_code

                    target_language = output_language_name_for_code(getattr(current_user, 'ui_language', None))
                except Exception:
                    target_language = None
        else:
            target_language = _canonical_translation_language(raw_target)
            if target_language is None:
                return jsonify(api_error('translation_invalid_language')), 400

        from src.models import ProcessingJob

        # A second request while one runs would only queue behind it (or get
        # the same job back from enqueue), so say that it is already running.
        running = ProcessingJob.query.filter(
            ProcessingJob.recording_id == recording.id,
            ProcessingJob.job_type == 'translate_transcription',
            ProcessingJob.status.in_(['queued', 'processing']),
        ).first()
        if running:
            return jsonify({
                'success': True,
                'job_id': running.id,
                'already_running': True,
                'message': translate('server.apiMessage.translationAlreadyRunning'),
            })

        # The job resolves a missing language the same way, then English.
        from src.services.transcription_translation import _resolve_target_language, _same_language

        effective_target = target_language or _resolve_target_language(current_user.id, None) or 'English'
        # Only a language chosen at transcription time counts; an
        # auto-detected recording goes to the model (see _same_language).
        if _same_language(recording.transcription_requested_language, effective_target):
            return jsonify({
                'success': True,
                'job_id': None,
                'same_language': True,
                'language': effective_target,
                'message': translate('server.apiMessage.translationSameLanguage', target=effective_target),
            })

        from src.services.reprocessing import queue_translation
        job_id = queue_translation(recording, current_user, target_language)

        return jsonify({
            'success': True,
            'job_id': job_id,
            'message': translate('server.apiMessage.translationQueued')
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error starting translation for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error_updating_transcription')), 500


def _toggle_personal_flag(recording_id, getter, setter, response_key, label):
    """Flip one personal flag for the viewer and answer its new value.

    Inbox, highlight and archive differ only in which value they read, which
    setter they call and the key they answer, so the load, view-access check,
    commit, rollback and error log stay in one place. A personal flag needs
    view access, not edit.
    """
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        value = setter(recording, current_user, not getter(recording, current_user))
        return jsonify({'success': True, response_key: value})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error toggling {label} for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# Toggle inbox status endpoint


@recordings_bp.route('/recording/<int:recording_id>/toggle_inbox', methods=['POST'])
@login_required
def toggle_inbox(recording_id):
    return _toggle_personal_flag(
        recording_id,
        lambda recording, user: get_user_recording_status(recording, user)[0],
        lambda recording, user, value: set_user_recording_status(recording, user, is_inbox=value)[0],
        'is_inbox', 'inbox status')


# Toggle highlighted status endpoint


@recordings_bp.route('/recording/<int:recording_id>/toggle_highlight', methods=['POST'])
@login_required
def toggle_highlight(recording_id):
    return _toggle_personal_flag(
        recording_id,
        lambda recording, user: get_user_recording_status(recording, user)[1],
        lambda recording, user, value: set_user_recording_status(recording, user, is_highlighted=value)[1],
        'is_highlighted', 'highlighted status')


@recordings_bp.route('/recording/<int:recording_id>/toggle_archive', methods=['POST'])
@login_required
def toggle_archive(recording_id):
    """Archive or unarchive a recording for the current user (#394)."""
    from src.services.recording_state import get_user_archived, set_user_archived
    return _toggle_personal_flag(recording_id, get_user_archived, set_user_archived, 'is_archived', 'archive')


@recordings_bp.route('/recording/<int:recording_id>/delete_audio', methods=['POST'])
@login_required
@audit.emits('recording.audio.deleted')
def delete_recording_audio(recording_id):
    """Delete a recording's media file and keep the transcript, summary and notes.

    Same permission as deleting the recording. The recording then shows as
    "Audio removed", exactly like audio-only retention leaves it.
    """
    try:
        from src.services.recording_deletion import NOT_OWNER, deletable_recording, delete_refusal
        recording = deletable_recording(recording_id, current_user, via_api=False)
        if recording is None:
            return jsonify(api_error('recording_not_found')), 404
        refusal = delete_refusal(current_user, recording, via_api=False)
        if refusal == NOT_OWNER:
            return jsonify(api_error('recording_delete_denied')), 403
        if refusal:
            return jsonify(api_error('recording_delete_admin_only')), 403
        if recording.audio_deleted_at:
            return jsonify(api_error('audio_already_removed')), 409
        if recording.status not in SETTLED_STATUSES:
            return jsonify(api_error('audio_remove_while_processing')), 409

        from src.services.retention import remove_recording_audio
        remove_recording_audio(recording)
        current_app.logger.info(f"User {current_user.id} removed the audio of recording {recording_id}")

        recording_dict = _web_recording(recording)
        return jsonify({'success': True, 'recording': recording_dict})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error removing audio for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# Shares per signed-in user (#435): a forced share from another page cannot
# fill an account or queue paid transcriptions without bound.
try:
    from limits import parse as _parse_limit
    SHARE_TARGET_LIMIT = _parse_limit(os.environ.get('SHARE_TARGET_RATE_LIMIT', '20 per hour'))
except Exception:
    SHARE_TARGET_LIMIT = None


def _share_target_allowed(user_id):
    if SHARE_TARGET_LIMIT is None or limiter is None or not getattr(limiter, 'enabled', True):
        return True
    return limiter.limiter.hit(SHARE_TARGET_LIMIT, 'share_target', str(user_id))


@recordings_bp.route('/share-target', methods=['POST', 'GET'])
@login_required
def share_target():
    """PWA Web Share Target receiver (issue #285).

    Android Chrome / iOS Safari 16.4+ POST a multipart/form-data body to
    this endpoint when the user picks Speakr from the native share sheet.
    The file arrives under the field name declared in the manifest
    (``shared_audio``). Any text/title/url params the share sheet sent
    become the recording's notes.

    CSRF is exempted at app startup (the share sheet has no way to
    round-trip a CSRF token). Authentication still happens via the
    session cookie carried by the browser; unauthenticated visitors hit
    @login_required and are bounced to the login page. A POST that a
    browser marks as sent from another site (``Sec-Fetch-Site``) is
    refused (#435): a share from the operating system's share sheet is
    marked ``none``, and a page elsewhere could otherwise submit a forged
    share with the signed-in user's cookies.

    Implementation: save the file to ``UPLOAD_FOLDER``, create a Recording
    row applying the same user / folder / tag defaults as ``upload_file``
    where they are unambiguous (no tags / folder context in a share),
    then enqueue a transcription job through the existing job queue.
    Redirect the browser to the SPA so the user lands on the recordings
    list with the new row visible.
    """
    if request.method == 'GET':
        # Some platforms pre-flight with GET. Just land the user on the SPA.
        return redirect(url_for('recordings.index'))

    # Browsers without Fetch Metadata send no header and are let through.
    if request.headers.get('Sec-Fetch-Site', '').lower() in ('cross-site', 'same-site'):
        current_app.logger.warning(
            f"share-target POST from another site refused for user {current_user.id}")
        return redirect(url_for('recordings.index') + '?share_target_error=cross_site')

    if not _share_target_allowed(current_user.id):
        current_app.logger.warning(f"share-target rate limit reached for user {current_user.id}")
        return redirect(url_for('recordings.index') + '?share_target_error=rate_limited')

    shared = request.files.get('shared_audio') or request.files.get('file')
    if not shared or not getattr(shared, 'filename', ''):
        return redirect(url_for('recordings.index') + '?share_target_error=missing_file')

    # The file goes through the same ingestion as every upload (#412 audit
    # P13): storage backend (local or S3), file hash and duplicate check,
    # meeting date, MIME type, title placeholder, recording.created and the
    # transcription job. A share sheet carries no tag or folder; its title,
    # text and url become the title and notes.
    from werkzeug.datastructures import MultiDict
    form = MultiDict()
    share_title = (request.form.get('title') or '').strip()
    if share_title:
        form['title'] = share_title
    notes_parts = [(request.form.get(k) or '').strip() for k in ('title', 'text', 'url')]
    notes_parts = [v for v in notes_parts if v]
    if notes_parts:
        form['notes'] = '\n\n'.join(notes_parts)

    try:
        result = ingest_uploaded_recording(owner=current_user, uploaded_file=shared, form=form,
                                           processing_source='share_target')
    except RequestEntityTooLarge:
        return redirect(url_for('recordings.index') + '?share_target_error=too_large')
    resp, status = result if isinstance(result, tuple) else (result, result.status_code)
    data = resp.get_json(silent=True) or {}
    if status >= 400 or not data.get('id'):
        current_app.logger.warning(f"share-target ingest failed ({status}): {data.get('error')}")
        if data.get('code') in ('audio_decode_failed', 'empty_file'):
            error = 'unreadable'
        else:
            error = {413: 'too_large', 507: 'storage_quota'}.get(status, 'save_failed')
        return redirect(url_for('recordings.index') + f'?share_target_error={error}')

    return redirect(url_for('recordings.index') + f"?share_target=ok&recording_id={data['id']}")


@recordings_bp.route('/upload', methods=['POST'])
@login_required
def upload_file():
    return ingest_uploaded_recording(
        owner=current_user,
        uploaded_file=request.files.get('file'),
        form=request.form,
    )


def ingest_uploaded_recording(
    *,
    owner,
    uploaded_file=None,
    form,
    original_filename=None,
    processing_source='upload',
    success_status=202,
    reuse_duplicate=False,
    prepare=None,
    on_conflict=None,
    source=None,
    enforce_upload_limits=True,
    existing_recording=None,
    recorded_in_app=None,
    replay_duplicates=True,
):
    """Run an uploaded file through Speakr's standard ingestion pipeline.

    enforce_upload_limits=False leaves out the upload size limits (the request
    ceiling, max_file_size_mb and the limit on the extracted audio of a video),
    which protect HTTP requests; the file monitor sets it for watched files.

    prepare(recording), when given, runs before the file is stored and the
    recording is first committed, so fields it sets (API v1 participants,
    references, the idempotency key) arrive with the recording itself.
    on_conflict(), when given, answers an upload whose rows hit a unique
    index (a concurrent retry with the same idempotency key, #476) with a
    response, or None for the usual error.

    existing_recording fills that placeholder row instead of creating a new
    one: a caller that had to answer with a recording id before the file was
    ingested (a sliced upload) creates the row first, and this step then
    writes into it through exactly the same pipeline. recorded_in_app is the
    storage-quota exemption decided by the request that answered before the
    ingest, for the same reason.

    replay_duplicates=False always stores the file, also while the System
    Setting replay_duplicate_uploads is on (the file monitor, meeting bots).
    """
    return ingest(
        owner=owner,
        uploaded_file=uploaded_file,
        form=form,
        original_filename=original_filename,
        processing_source=processing_source,
        success_status=success_status,
        reuse_duplicate=reuse_duplicate,
        prepare=prepare,
        on_conflict=on_conflict,
        source=source,
        enforce_upload_limits=enforce_upload_limits,
        existing_recording=existing_recording,
        recorded_in_app=recorded_in_app,
        replay_duplicates=replay_duplicates,
    )


def _ingest_join_part(owner, join, filepath, storage, now, *, original_filename, file_size,
                      mime_type, duration, meeting_date, title, notes, folder, tags,
                      prompt_variables, transcribe_params, duplicate_warning, success_status,
                      trim_start=None, trim_end=None, processing_source='upload'):
    """Store one file of a join; the file that completes the group creates the recording."""
    from src.services.upload_join import (
        store_part, claim_group, create_joined_recording, joined_recording, received_count)
    group, index, count = join
    store_part(owner, join, filepath, original_filename=original_filename, file_size=file_size,
               mime_type=mime_type, duration=duration, meeting_date=meeting_date,
               storage=storage, now=now, trim_start=trim_start, trim_end=trim_end)

    parts = claim_group(owner.id, group, count)
    if parts is None:
        recording = joined_recording(owner.id, group)
        if recording is not None:
            response_data = recording.to_dict(viewer_user=owner)
        else:
            response_data = {'join_pending': True, 'join_group': group, 'join_index': index,
                             'received': received_count(owner.id, group), 'total': count}
        if duplicate_warning:
            response_data['duplicate_warning'] = duplicate_warning
        return jsonify(response_data), success_status

    recording = create_joined_recording(
        owner, parts, title=title, notes=notes, folder=folder, tags=tags,
        prompt_variables=prompt_variables, transcribe_params=transcribe_params,
        source=processing_source)
    current_app.logger.info(f"Joined {count} uploaded files into recording {recording.id}")
    from src.services.recording_create import announce_created
    announce_created(recording)
    response_data = recording.to_dict(viewer_user=owner)
    response_data['joined_parts'] = count
    if duplicate_warning:
        response_data['duplicate_warning'] = duplicate_warning
    return jsonify(response_data), success_status


@recordings_bp.route('/upload/join/<string:group>', methods=['DELETE'])
@login_required
def discard_upload_join(group):
    """Discard the uploaded parts of a join the dialog gave up on."""
    from src.services.upload_join import discard_group
    removed = discard_group(current_user.id, group)
    return jsonify({'success': True, 'removed': removed})


@recordings_bp.route('/upload/cancel', methods=['POST'])
@login_required
def cancel_upload_route():
    """Discard what an aborted upload leaves on the server.

    Body: {"client_upload_id": "<the id sent with the upload form>"}. The
    browser aborts its request first and then calls this. An ingestion that
    is still running discards its file or its recording when it reads the
    mark; a recording it has already stored is deleted here
    (recording_deleted), unless it is COMPLETED or older than 15 minutes
    (recording_kept). An id the server has never seen is marked as well: its
    upload may still arrive.
    """
    from src.services.upload_cancel import cancel_upload, client_upload_id_from
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    client_upload_id = client_upload_id_from(data)
    if not client_upload_id:
        return jsonify(api_error('invalid_client_upload_id')), 400
    try:
        result = cancel_upload(current_user, client_upload_id)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error canceling an upload of user {current_user.id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500
    return jsonify({'success': True, **result})


@recordings_bp.route('/api/recordings/incognito', methods=['POST'])
@login_required
@incognito_route
def upload_incognito():
    """The incognito upload, and the one audit row of an incognito request.

    The row (incognito.used) holds the account, the time and the outcome.
    Nothing about the file or its content is recorded, and incognito chat and
    summary requests are not recorded at all.
    """
    from src.services import audit
    try:
        response = current_app.make_response(_upload_incognito_request())
    except Exception:
        audit.record('incognito.used', outcome='failed')
        raise
    status = response.status_code
    audit.record('incognito.used',
                 outcome='success' if status < 400 else 'denied' if status == 403 else 'failed')
    return response


def _incognito_kept_file(filepath, original_filename, form):
    """The file transcription should hear, and an error response or None.

    The range is the one a normal upload accepts: whole seconds, nothing kept
    or a start past the file is refused, and a range that still covers the
    whole file is no range. A real cut is the same encode the upload conversion
    uses, so the file passed on already starts at the beginning of the kept
    audio. The original stays in the request folder until that folder is removed.
    """
    from src.services.recording_ingestion import UploadTrimError, probe_upload, resolve_upload_trim
    from src.utils.audio_conversion import convert_if_needed
    from src.utils.ffmpeg_utils import FFmpegError, FFmpegNotFoundError, FFmpegTimeoutError

    probe = probe_upload(filepath=filepath, original_filename=original_filename)
    try:
        trim_params = resolve_upload_trim(form, filepath, probe.codec_info)
    except UploadTrimError as trim_error:
        return filepath, (jsonify(api_error(trim_error.code)), 400)
    if not trim_params:
        return filepath, None
    try:
        converted = convert_if_needed(
            filepath,
            original_filename=original_filename,
            codec_info=probe.codec_info,
            delete_original=False,
            keep_start=trim_params.get('trim_start'),
            keep_end=trim_params.get('trim_end'),
        )
    except FFmpegNotFoundError:
        return filepath, (jsonify(api_error('audio_converter_missing')), 500)
    except FFmpegTimeoutError:
        return filepath, (jsonify({
            'error': translate('server.apiError.audio_conversion_timeout'),
            'code': 'audio_conversion_timeout',
        }), 500)
    except FFmpegError:
        return filepath, (jsonify(api_error('audio_decode_failed')), 400)
    return converted.output_path, None


def _upload_incognito_request():
    """
    Process audio in incognito mode - no database storage.
    Returns transcript/summary directly in response.

    This endpoint is designed for HIPAA-friendly transcription where
    audio data is processed but never persisted to the database.
    Results are returned directly and only stored client-side in sessionStorage.
    """
    # Check if incognito mode is enabled
    if not _self.ENABLE_INCOGNITO_MODE:
        return jsonify(api_error('incognito_disabled')), 403

    import tempfile
    from datetime import datetime
    from src.tasks.processing import transcribe_incognito, generate_incognito_summary

    temp_filepath = None
    request_dir = None

    try:
        if 'file' not in request.files:
            return jsonify(api_error('no_file_provided')), 400

        file = request.files['file']
        if file.filename == '':
            return jsonify(api_error('no_file_selected')), 400

        original_filename = file.filename
        safe_filename = secure_filename(original_filename)

        # Get file size
        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)

        if file_size == 0:
            return jsonify({'incognito': True, **api_error('empty_file')}), 400

        # Mirror the regular /upload route's option-B size policy:
        # video files (by extension) use the larger video cap because
        # incognito always extracts audio (it never retains the video
        # stream), so it's effectively always in audio-only mode.
        # Audio uploads use the regular cap.
        _VIDEO_EXTS = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.wmv', '.flv', '.ts', '.mts'}
        _is_video = os.path.splitext(original_filename)[1].lower() in _VIDEO_EXTS
        regular_limit_mb = int(SystemSetting.get_setting('max_file_size_mb', 250))
        audio_only_limit_mb = int(
            SystemSetting.get_setting('max_audio_only_video_size_mb', regular_limit_mb * 4)
        )
        effective_limit_mb = audio_only_limit_mb if _is_video else regular_limit_mb
        if file_size > effective_limit_mb * 1024 * 1024:
            return jsonify({
                **api_error('file_too_large_max', maxSize=format_number(effective_limit_mb)),
                'max_size_mb': float(effective_limit_mb),
            }), 413

        # The monthly transcription budget applies to an incognito request as
        # to any other. It is checked before the upload is saved, so nothing
        # of a refused request reaches the disk.
        from src.services import budget
        try:
            budget.enforce_budget(current_user.id, budget.TRANSCRIPTION)
        except budget.TranscriptionBudgetExceeded as exceeded:
            incognito_log.warning(f"[Incognito] User {current_user.id} exceeded the transcription budget")
            return jsonify({'incognito': True, 'error': exceeded.message, 'budget_exceeded': True}), 403

        # Save to temp file - use secure temp directory. Suffix carries only
        # the extension, not the user's filename: the temp path is logged and
        # filenames can themselves be sensitive (no PHI in logs or paths).
        _ext = os.path.splitext(safe_filename)[1].lower() or '.audio'
        # The request has a folder of its own under the incognito temporary
        # folder: the upload, its converted copies and its chunks are written
        # there and removed together (src/services/incognito_temp.py).
        from src.services import incognito_temp
        request_dir = incognito_temp.new_request_dir()
        with tempfile.NamedTemporaryFile(delete=False, suffix=_ext, dir=request_dir) as tmp:
            temp_filepath = tmp.name
            from src.services.recording_source import UPLOAD_BUFFER_BYTES
            file.save(temp_filepath, buffer_size=UPLOAD_BUFFER_BYTES)
            incognito_log.info(f"[Incognito] Temp file saved: {temp_filepath}")

        # Cut before transcription. A bad range is the same 400 a normal
        # upload returns, and the finally block removes the temp files.
        # No Recording is created on this path.
        temp_filepath, trim_response = _incognito_kept_file(
            temp_filepath, original_filename, request.form)
        if trim_response:
            return trim_response

        # Get optional parameters
        # An empty language falls through to the user's default, as on upload;
        # "auto" forces auto-detection (resolved in transcribe_incognito, #412).
        language = request.form.get('language', '')
        min_speakers = request.form.get('min_speakers')
        max_speakers = request.form.get('max_speakers')
        hotwords = request.form.get('hotwords', '').strip() or None
        initial_prompt = request.form.get('initial_prompt', '').strip() or None
        transcription_model = request.form.get('transcription_model', '').strip() or None
        auto_summarize = request.form.get('auto_summarize', 'false').lower() == 'true'
        # The admin switch that disables automatic summaries applies here too (#412).
        _admin_off = SystemSetting.get_setting('disable_auto_summarization', False)
        if (_admin_off if isinstance(_admin_off, bool) else str(_admin_off).lower() == 'true'):
            auto_summarize = False

        # Convert to int if provided
        if min_speakers:
            try:
                min_speakers = int(min_speakers)
            except (ValueError, TypeError):
                min_speakers = None
        if max_speakers:
            try:
                max_speakers = int(max_speakers)
            except (ValueError, TypeError):
                max_speakers = None

        # Log only metadata - NEVER log content for HIPAA compliance. The
        # user's filename is deliberately excluded too (extension only):
        # filenames routinely contain names/dates and count as PHI.
        incognito_log.info(f"[Incognito] Processing request from user {current_user.id}: "
                           f"ext={_ext}, size={file_size/1024/1024:.2f}MB, "
                           f"language={short_code(language)}, auto_summarize={auto_summarize}")

        # Perform transcription synchronously (no database operations)
        result = transcribe_incognito(
            filepath=temp_filepath,
            original_filename=original_filename,
            language=language,
            min_speakers=min_speakers,
            max_speakers=max_speakers,
            hotwords=hotwords,
            initial_prompt=initial_prompt,
            user=current_user,
            transcription_model=transcription_model
        )

        if result.get('error'):
            incognito_log.error(f"[Incognito] Transcription failed: type={result.get('error_type')}, "
                                f"code={result.get('error_code')}")
            if result.get('error_code') == 'transcription_budget_exceeded':
                return jsonify({'incognito': True, 'error': result['error'], 'budget_exceeded': True}), 403
            # result['error'] is English; a known kind of failure carries
            # error_code and is answered in the interface language (#477).
            if result.get('error_code') == 'audio_decode_failed':
                return jsonify({
                    'incognito': True,
                    **api_error('audio_decode_failed'),
                }), 400
            error_text = result['error']
            if result.get('error_code') in ('audio_converter_missing', 'audio_conversion_timeout'):
                error_text = translate(f"server.apiError.{result['error_code']}")
            return jsonify({
                'incognito': True,
                'error': error_text,
                'error_type': result.get('error_type'),
            }), 500

        # Optionally generate summary
        summary = None
        summary_budget_message = None
        if auto_summarize and result.get('transcription'):
            incognito_log.info("[Incognito] Auto-summarize requested, generating summary...")
            try:
                summary = generate_incognito_summary(result['transcription'], current_user)
            except TokenBudgetExceeded as budget_error:
                # The transcript is still answered; the summary is left out.
                summary_budget_message = str(budget_error)

        # Build response
        # Render markdown to HTML for summary display
        summary_html = None
        if summary:
            summary_html = md_to_html(summary)

        response_data = {
            'incognito': True,
            'transcription': result.get('transcription'),
            'summary': summary,
            'summary_html': summary_html,
            'title': result.get('title', 'Incognito Recording'),
            'audio_duration_seconds': result.get('audio_duration_seconds'),
            'processing_time_seconds': result.get('processing_time_seconds'),
            'created_at': datetime.utcnow().isoformat() + 'Z',
            'original_filename': original_filename,
            'file_size': file_size
        }
        if summary_budget_message:
            response_data['summary_error'] = summary_budget_message
            response_data['summary_budget_exceeded'] = True

        incognito_log.info(f"[Incognito] Request completed successfully for user {current_user.id}")

        return jsonify(response_data), 200

    except RequestEntityTooLarge:
        max_size_mb = current_app.config['MAX_CONTENT_LENGTH'] / (1024 * 1024)
        incognito_log.warning(f"[Incognito] Upload failed: File too large (>{max_size_mb}MB)")
        return jsonify({
            'incognito': True,
            **api_error('file_too_large_max', maxSize=format_number(max_size_mb)),
            'max_size_mb': max_size_mb
        }), 413

    except Exception as e:
        incognito_log.error(f"[Incognito] Error during processing: {describe_error(e)}")
        return jsonify({
            'incognito': True,
            **api_error('unexpected_error_processing')
        }), 500

    finally:
        # CRITICAL: Always delete temp file for HIPAA compliance
        if temp_filepath and os.path.exists(temp_filepath):
            try:
                os.remove(temp_filepath)
                incognito_log.info(f"[Incognito] Temp file deleted: {temp_filepath}")
            except Exception as cleanup_error:
                incognito_log.error(f"[Incognito] Failed to delete temp file {temp_filepath}: "
                                    f"{describe_error(cleanup_error)}")
        if request_dir:
            from src.services import incognito_temp
            if incognito_temp.remove_request_dir(request_dir):
                incognito_log.info("[Incognito] Request temp folder removed")
            else:
                incognito_log.error("[Incognito] Request temp folder could not be removed; "
                                    "the hourly sweep removes it later")


@recordings_bp.route('/api/recordings/incognito/chat', methods=['POST'])
@login_required
@incognito_route
def chat_incognito():
    """
    Chat with an incognito recording's transcription.
    Since incognito recordings don't exist in the database, the transcription
    is passed directly in the request.
    """
    # Check if incognito mode is enabled
    if not _self.ENABLE_INCOGNITO_MODE:
        return jsonify(api_error('incognito_disabled')), 403

    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400

        transcription = data.get('transcription')
        user_message = data.get('message')
        message_history = data.get('message_history', [])
        participants = data.get('participants', '')
        notes = data.get('notes', '')

        if not transcription or not isinstance(transcription, str):
            return jsonify(api_error('no_transcription_provided')), 400
        # Stripped; blank or holding NUL is no question (#670)
        user_message, message_error = checked_question(user_message, api_error('no_message_provided'))
        if message_error:
            return jsonify(message_error), 400
        raw_history = message_history
        message_history, bad_history = checked_history(message_history)
        if bad_history:
            return jsonify(bad_history), 400
        from src.utils.localization import request_language as _request_language
        history_notice = history_trimmed_event(raw_history, message_history, _request_language())

        # Check if a chat model is available
        if not _chat_model_configured():
            return jsonify(api_error('chat_client_not_configured')), 503

        # Same prompt as API v1 chat (src/services/recording_chat.py). An
        # incognito recording has no database row: the transcript, participants
        # and notes come from this request (#527).
        from src.services.assistant_events import recording_events
        from src.services.recording_chat import IncognitoTranscript, build_chat_messages
        transcript = IncognitoTranscript(transcription, participants, notes)
        messages, segments = build_chat_messages(transcript, current_user, user_message, message_history,
                                                 with_sources=True)

        user_id = current_user.id
        app = current_app._get_current_object()

        incognito_log.info(f"[Incognito Chat] User {user_id} sending message "
                           f"({len(user_message)} characters, transcript {len(transcription)} characters, "
                           f"{len(message_history)} earlier messages)")

        # Resolved here, in the request context, before the response streams.
        chat_temperature = get_temperature('chat')

        def generate():
            """Stream the chat response."""
            # The budget check and the usage row need the database while the
            # answer streams, as in the recording panel's /chat.
            ctx = app.app_context()
            ctx.push()
            try:
                # Counted against the user's monthly token budget: the usage
                # row holds numbers and the model name only. The same events
                # as the recording panel's /chat; [DONE] stays last for a tab
                # loaded before this change.
                response = call_chat_completion(messages, temperature=chat_temperature, stream=True,
                                                user_id=user_id, operation_type='chat')
                stream = process_streaming_with_thinking(response, user_id=user_id, operation_type='chat',
                                                         model_name=get_chat_config()['model_name'],
                                                         app=app)
                if history_notice:
                    yield history_notice
                for event in recording_events(stream, segments):
                    yield event

                yield "data: [DONE]\n\n"

            except TokenBudgetExceeded as e:
                incognito_log.warning(f"[Incognito Chat] Token budget exceeded for user {user_id}")
                yield f"data: {json.dumps({'error': str(e), 'budget_exceeded': True})}\n\n"
            except Exception as e:
                incognito_log.error(f"[Incognito Chat] Error during streaming: {describe_error(e)}")
                # Provide more helpful error message for connection issues
                error_msg = str(e).lower()
                if 'connection' in error_msg or 'connect' in error_msg or 'refused' in error_msg:
                    yield f"data: {json.dumps(api_error('llm_connection_failed'))}\n\n"
                else:
                    # The provider's text can quote the transcript or the
                    # message: the answer is a fixed message.
                    yield f"data: {json.dumps(api_error('chat_error'))}\n\n"
            finally:
                ctx.pop()

        return Response(generate(), mimetype='text/event-stream')

    except Exception as e:
        incognito_log.error(f"[Incognito Chat] Error: {describe_error(e)}")
        # Provide more helpful error message for connection issues
        error_msg = str(e).lower()
        if 'connection' in error_msg or 'connect' in error_msg or 'refused' in error_msg:
            return jsonify(api_error('llm_connection_failed')), 503
        return jsonify(api_error('chat_error')), 500


@recordings_bp.route('/api/recordings/incognito/summary', methods=['POST'])
@login_required
@incognito_route
def generate_incognito_summary_endpoint():
    """
    Generate summary for an incognito recording on demand.
    Since incognito recordings don't exist in the database, the transcription
    is passed directly in the request.
    """
    # Check if incognito mode is enabled
    if not _self.ENABLE_INCOGNITO_MODE:
        return jsonify(api_error('incognito_disabled')), 403

    from src.tasks.processing import generate_incognito_summary
    from src.utils import md_to_html

    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400

        transcription = data.get('transcription')
        if not transcription:
            return jsonify(api_error('no_transcription_provided')), 400

        # Check if a text model is available
        if not _text_model_configured():
            return jsonify(api_error('summary_llm_not_configured')), 503

        incognito_log.info(f"[Incognito Summary] User {current_user.id} requesting summary generation "
                           f"(transcript {len(transcription)} characters)")

        # Generate summary using existing function
        summary = generate_incognito_summary(transcription, current_user)

        if summary:
            summary_html = md_to_html(summary)
            return jsonify({
                'summary': summary,
                'summary_html': summary_html
            })
        else:
            return jsonify(api_error('summary_generation_failed')), 503

    except TokenBudgetExceeded as e:
        incognito_log.warning(f"[Incognito Summary] Token budget exceeded for user {current_user.id}")
        return jsonify({'error': str(e), 'budget_exceeded': True}), 403
    except Exception as e:
        incognito_log.error(f"[Incognito Summary] Error: {describe_error(e)}")
        # Provide more helpful error message for connection issues
        error_msg = str(e).lower()
        if 'connection' in error_msg or 'connect' in error_msg or 'refused' in error_msg:
            return jsonify(api_error('llm_connection_failed')), 503
        # The exception text can quote the transcript: the answer is a fixed message.
        return jsonify(api_error('summary_generation_failed')), 500


# Status Endpoint


@recordings_bp.route('/recording/<int:recording_id>', methods=['DELETE'])
@login_required
@audit.emits('recording.deleted')
def delete_recording(recording_id):
    try:
        from src.services.recording_deletion import NOT_OWNER, deletable_recording, delete_refusal
        recording = deletable_recording(recording_id, current_user, via_api=False)
        if recording is None:
            return jsonify(api_error('recording_not_found')), 404
        refusal = delete_refusal(current_user, recording, via_api=False)
        if refusal == NOT_OWNER:
            return jsonify(api_error('recording_delete_denied')), 403
        if refusal:
            return jsonify(api_error('recording_delete_admin_only')), 403

        # Log embeddings cleanup for Inquire Mode if enabled
        if ENABLE_INQUIRE_MODE:
            chunk_count = TranscriptChunk.query.filter_by(recording_id=recording_id).count()
            if chunk_count > 0:
                current_app.logger.info(f"Deleting {chunk_count} transcript chunks with embeddings for recording {recording_id}")

        from src.services.recording_deletion import delete_recording_completely, cleanup_orphaned_speakers_quietly
        delete_recording_completely(recording, storage=get_storage_service())
        cleanup_orphaned_speakers_quietly()

        return jsonify({'success': True})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error_deleting')), 500


# --- Inbox and Archive Endpoints ---

@recordings_bp.route('/api/inbox_recordings', methods=['GET'])
@login_required
def get_inbox_recordings():
    """Get recordings that are in the inbox and currently processing."""
    from sqlalchemy import select
    try:
        stmt = select(Recording).where(
            owned_condition(current_user),
            Recording.is_inbox == True,
            Recording.status.in_(IN_PROGRESS_STATUSES)
        ).order_by(Recording.created_at.desc())

        # Page lookups read once, not per row (D#483)
        from src.services.recording_list import RecordingListBatch, list_load_options
        recordings = db.session.execute(stmt.options(*list_load_options())).scalars().all()
        batch = RecordingListBatch(recordings, current_user)
        return jsonify([recording.to_list_dict(viewer_user=current_user, batch=batch) for recording in recordings])
    except Exception as e:
        current_app.logger.error(f"Error fetching inbox recordings: {e}")
        return internal_error(e)


@recordings_bp.route('/api/recordings/audio-removed', methods=['GET'])
@recordings_bp.route('/api/recordings/archived', methods=['GET'])
@login_required
def get_archived_recordings():
    """Get recordings where audio has been deleted but transcription remains.

    /api/recordings/archived is the name from before #394 and is kept for
    existing callers; it does not list recordings archived by the user (use
    GET /api/recordings?archived=true for those).
    """
    from sqlalchemy import select
    try:
        # Find recordings owned by current user where audio_deleted_at is not null
        stmt = select(Recording).where(
            owned_condition(current_user),
            Recording.audio_deleted_at.is_not(None)
        ).order_by(Recording.audio_deleted_at.desc())

        # Page lookups read once, not per row (D#483)
        from src.services.recording_list import RecordingListBatch, list_load_options
        recordings = db.session.execute(stmt.options(*list_load_options())).scalars().all()
        batch = RecordingListBatch(recordings, current_user)
        return jsonify([recording.to_list_dict(viewer_user=current_user, batch=batch) for recording in recordings])
    except Exception as e:
        current_app.logger.error(f"Error fetching archived recordings: {e}")
        return internal_error(e)


def _owner_username_for_recipient(owner):
    """The owner's username as a person the recording is shared with gets it.

    Follows show_usernames_in_ui, as the shared-with-me list does
    (src/api/shares.py): None while usernames are hidden.
    """
    if not _self.SHOW_USERNAMES_IN_UI:
        return None
    return owner.username if owner else "Unknown"


# --- Recording Detail and Audio Endpoints ---

@recordings_bp.route('/api/recordings/<int:recording_id>', methods=['GET'])
@login_required
@audit.access('recording.viewed', dedup=audit.DEDUP_VIEW, not_modified=True)
def get_recording_detail(recording_id):
    """Get full details for a specific recording including markdown HTML."""
    try:
        from src.services.recording_list import RecordingListBatch, full_load_options
        context, refused = recording_access.resolve(
            recording_id, current_user, recording_access.VIEW, load_options=full_load_options())
        if refused:
            return jsonify(api_error('recording_not_found')), 404
        recording = context.recording

        share_map = {} if context.owner or context.share is None else {recording.id: context.share}
        batch = RecordingListBatch([recording], current_user, share_map=share_map,
                                   duplicates=False, share_counts=context.owner)
        duplicate_info_map = {}
        if recording.file_hash and context.owner:
            duplicate_info = recording.get_duplicate_info()
            if duplicate_info is not None:
                duplicate_info_map[recording.file_hash] = duplicate_info

        rec_dict = _web_recording(recording, context=context, batch=batch,
                                  duplicate_info_map=duplicate_info_map)
        owns = context.owner

        # Add edit permission info (the access context has the share)
        rec_dict['can_edit'] = context.can_edit

        # Whether the delete route would accept it (recording_deletion)
        from src.services.recording_deletion import delete_refusal
        rec_dict['can_delete'] = delete_refusal(current_user, recording, via_api=False) is None

        # Add sharing-related fields
        if not owns:
            # This is a shared recording - get owner info and share permissions
            owner = batch.owners.get(recording.user_id)
            rec_dict['owner_username'] = _owner_username_for_recipient(owner)
            rec_dict['is_shared'] = True
            # Don't show outgoing share count for recordings you don't own
            rec_dict['shared_with_count'] = 0
            rec_dict['public_share_count'] = 0

            share = context.share

            if share:
                rec_dict['share_info'] = {
                    'share_id': share.id,
                    'owner_username': _owner_username_for_recipient(owner),
                    'can_edit': share.can_edit,
                    'can_reshare': share.can_reshare,
                    'shared_at': share.created_at.isoformat()
                }
            else:
                # Fallback if share record not found (shouldn't happen)
                rec_dict['share_info'] = {
                    'can_edit': False,
                    'can_reshare': False
                }
        else:
            rec_dict['is_shared'] = False

        # Check if recording has group tags (among the tags shown)
        visible_tags = batch.display_tags(recording)
        has_group_tags = any(tag.is_group_tag for tag in visible_tags) if visible_tags else False
        rec_dict['has_group_tags'] = has_group_tags

        response = jsonify(rec_dict)
        from src.services.recording_changes import WEB_CACHE_CONTROL, detail_etag_response
        return detail_etag_response(response, 'r', recording_id, recording, cache_control=WEB_CACHE_CONTROL)
    except Exception as e:
        current_app.logger.error(f"Error fetching recording detail: {e}")
        return internal_error(e)


@recordings_bp.route('/recording/<int:recording_id>/status', methods=['GET'])
# The older address answers with the same small object; it once returned the
# whole recording on every poll (#728).
@recordings_bp.route('/status/<int:recording_id>', methods=['GET'])
@login_required
def get_recording_status_only(recording_id):
    """
    Lightweight endpoint that returns only the status field.
    Used for polling during processing/summarization.
    Note: Rate limiting exemption is configured at app level.
    """
    try:
        recording = db.session.get(
            Recording, recording_id, options=[load_only(*_STATUS_PROJECTION)])
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # Return the status plus audio_ready so pollers can enable playback the
        # moment a merge/stitch finishes writing the audio file (#323).
        # audio_revision: the players load the file again when it changes (#707).
        return jsonify({
            'status': recording.status,
            'audio_ready': bool(recording.audio_path) and recording.audio_deleted_at is None,
            'audio_revision': recording.audio_revision,
        })
    except Exception as e:
        current_app.logger.error(f"Error fetching status for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/batch-status', methods=['POST'])
@login_required
def get_batch_recording_status():
    """
    Batch endpoint to get status for multiple recordings at once.
    More efficient than polling individual status endpoints.

    Request body: {"recording_ids": [1, 2, 3]}
    Response: {"statuses": {"1": "COMPLETED", "2": "PROCESSING", "3": "FAILED"}}
    """
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data or 'recording_ids' not in data:
            return jsonify(api_error('recording_ids_required')), 400

        recording_ids = data['recording_ids']
        if not isinstance(recording_ids, list):
            return jsonify(api_error('invalid_recording_ids_list')), 400

        # Limit batch size to prevent abuse
        if len(recording_ids) > 50:
            return jsonify(api_error('batch_limit_50')), 400

        # Query all recordings at once, loading only the status and the fields
        # needed to decide access; shares are read once for the whole batch.
        recordings = Recording.query.options(
            load_only(*_BATCH_STATUS_PROJECTION)).filter(Recording.id.in_(recording_ids)).all()

        # Build response with only accessible recordings
        viewable = recording_access.viewable_recording_ids(recordings, current_user)
        statuses = {
            str(recording.id): recording.status
            for recording in recordings
            if recording.id in viewable
        }

        return jsonify({'statuses': statuses})
    except Exception as e:
        current_app.logger.error(f"Error fetching batch status: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/job-queue-status', methods=['GET'])
@login_required
def get_job_queue_status():
    """
    Get detailed job queue status for all jobs (active, completed, and failed).
    Returns status for the user's jobs, and those of others on the user's
    recordings, within the last hour.
    """
    try:
        from sqlalchemy.orm import load_only
        from src.models import ProcessingJob
        from src.services import job_actions
        from src.services.job_queue import job_queue, queue_name_for
        from datetime import timedelta

        # Get all jobs for the user (active + recent completed/failed within last hour)
        cutoff_time = datetime.utcnow() - timedelta(hours=1)
        # Inquire chunk jobs run unseen after a recording is completed.
        # populate_existing refreshes the rows this answer shows from the
        # database without expiring the whole session; params and
        # restore_state are large and this answer never reads them.
        all_jobs = ProcessingJob.query.options(load_only(
            ProcessingJob.id, ProcessingJob.user_id, ProcessingJob.recording_id, ProcessingJob.job_type,
            ProcessingJob.status, ProcessingJob.is_new_upload, ProcessingJob.error_message,
            ProcessingJob.progress_done, ProcessingJob.progress_total, ProcessingJob.progress_kind,
            ProcessingJob.stage, ProcessingJob.stage_detail, ProcessingJob.cancel_requested_at,
            ProcessingJob.created_at, ProcessingJob.started_at, ProcessingJob.completed_at,
        )).filter(
            job_actions.listed_jobs_condition(current_user),
            ProcessingJob.job_type.notin_(job_queue.jobs_for_queue('index')),
            db.or_(
                ProcessingJob.status.in_(['queued', 'processing']),
                db.and_(
                    ProcessingJob.status.in_(['completed', 'failed']),
                    ProcessingJob.completed_at >= cutoff_time
                )
            )
        ).order_by(ProcessingJob.created_at.desc()) \
            .execution_options(populate_existing=True).all()

        places = {}
        queued_queues = sorted({queue_name_for(job.job_type) for job in all_jobs
                                if job.status == 'queued'})
        if queued_queues:
            snapshot = job_queue.queue_snapshot(queued_queues)
            for name in queued_queues:
                state = snapshot[name]
                currently_processing = state['processing']
                for place, job_id in enumerate(state['order'], 1):
                    places[job_id] = place + currently_processing

        from src.utils.dates import utc_iso

        # The titles of the recordings the user may still view: a job outlives
        # the share it was started through
        rec_ids = {job.recording_id for job in all_jobs if job.recording_id is not None}
        rec_titles = {}
        if rec_ids:
            rows = db.session.query(
                Recording.id, Recording.user_id, Recording.title, Recording.original_filename
            ).filter(Recording.id.in_(rec_ids)).all()
            viewable = recording_access.viewable_recording_ids(rows, current_user)
            rec_titles = {row.id: row.title or row.original_filename or 'Untitled'
                          for row in rows if row.id in viewable}

        job_details = []
        for job in all_jobs:
            recording_title = rec_titles.get(job.recording_id)

            queue_type = queue_name_for(job.job_type)
            position = places.get(job.id)
            finished = job.completed_at if job.status in ('completed', 'failed') else None

            job_details.append({
                'id': job.id,
                'recording_id': job.recording_id,
                'recording_title': recording_title,
                'job_status': job.status,
                'job_type': job.job_type,
                'queue_type': queue_type,
                'position': position,
                'is_new_upload': job.is_new_upload,
                # An error can quote the recording
                'error_message': job.error_message if job.recording_id in rec_titles else None,
                'progress_done': job.progress_done,
                'progress_total': job.progress_total,
                # A real number or nothing: {'done', 'total'} in chunks, or
                # {'fraction'} a service measured. Never an estimate.
                'progress': job.progress(),
                'progress_kind': job.progress_kind_or_default(),
                'stage': job.job_stage(),
                'stage_detail': job.stage_detail if job.status == 'processing' else None,
                'queue_position': position,
                'queue': queue_type if job.status == 'queued' else None,
                'cancel_requested': job.cancel_requested_at is not None,
                'can_cancel': job.can_cancel(),
                # A job someone else started on the user's recording is not retried here
                'can_retry': job.status == 'failed' and job_actions.may_act(current_user, job),
                # UTC, with the Z marker.
                'created_at': utc_iso(job.created_at),
                'started_at': utc_iso(job.started_at),
                'completed_at': utc_iso(job.completed_at),
                'finished_at': utc_iso(finished),
            })

        return jsonify({'jobs': job_details, 'server_time': utc_iso(datetime.utcnow())})
    except Exception as e:
        current_app.logger.error(f"Error fetching job queue status: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


def _job_action_error(outcome):
    return jsonify(api_error(outcome.error)), outcome.status


@recordings_bp.route('/api/recordings/jobs/<int:job_id>/retry', methods=['POST'])
@login_required
@audit.emits('admin.job.retried')
def retry_failed_job(job_id):
    """Retry a failed job (src/services/job_actions.py)."""
    from src.services import job_actions
    try:
        outcome = job_actions.retry(job_id, current_user)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error retrying job {job_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500
    if not outcome.ok:
        return _job_action_error(outcome)
    return jsonify({'success': True, 'message': outcome.message})


@recordings_bp.route('/api/recordings/jobs/<int:job_id>', methods=['DELETE'])
@login_required
@audit.emits('recording.job.canceled', 'admin.job.canceled', 'admin.job.deleted')
def delete_job(job_id):
    """Cancel a waiting or running job, or remove a finished one from the list.

    By the state of the job:

    - queued: the job is removed and its recording is settled (200,
      ``canceled: true``).
    - processing: the job is marked for cancel and its worker stops at the
      next safe point (202, ``cancel_requested: true``). The row stays in
      the queue status, with ``cancel_requested``, until the worker has
      stopped. A second request gives the same answer.
    - completed: the row is removed; the recording is untouched (200).
    - failed: the row is removed. For a failed new upload the recording and
      its audio are deleted with it (200). That deletion follows the rule of
      every other one: a scoped API token needs the delete scope, and it is
      refused while users may not delete recordings (403).

    A stitch or merge job that waits or runs is not canceled (409,
    job_not_cancelable). The user who started the job, the owner of its
    recording and a full administrator may do all of this (src/services/job_actions.py). The recording after a
    cancel: src/services/job_cancel.py.
    """
    from src.services import job_actions
    try:
        outcome = job_actions.cancel_or_delete(job_id, current_user, scope_refusal=missing_scope_refusal)
        if outcome.response is not None:
            return outcome.response
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting job {job_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500
    if not outcome.ok:
        return _job_action_error(outcome)
    if outcome.result == 'deleted':
        return jsonify({'success': True, 'message': outcome.message})
    canceled = outcome.result == 'removed'
    return jsonify({'success': True, 'canceled': canceled, 'cancel_requested': not canceled,
                    'message': outcome.message}), outcome.status


@recordings_bp.route('/api/recordings/jobs/clear-completed', methods=['POST'])
@login_required
def clear_completed_jobs():
    """Clear all completed jobs in the current user's list."""
    from src.services import job_actions
    try:
        deleted = job_actions.clear(current_user, 'completed', job_actions.listed_jobs_condition(current_user))
        return jsonify({'success': True, 'deleted': deleted})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error clearing completed jobs: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/jobs/clear-failed', methods=['POST'])
@login_required
def clear_failed_jobs():
    """Remove all failed jobs from the current user's queue list.

    Only the job rows go. The recordings stay in the library as FAILED, where
    each can be reprocessed or deleted; DELETE on one failed job of a new
    upload is the call that deletes its recording as well.
    """
    from src.services import job_actions
    try:
        deleted = job_actions.clear(current_user, 'failed', job_actions.listed_jobs_condition(current_user))
        return jsonify({'success': True, 'deleted': deleted})
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error clearing failed jobs: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


def _playable_recording(recording_id):
    """The recording when the current user may play its audio, else None.

    The one access rule of the audio routes: the owner, or a user the
    recording is shared with while internal sharing is on.
    """
    recording, refused = recording_access.find(recording_id, current_user, recording_access.VIEW)
    if refused or not recording.audio_path:
        return None
    return recording


@recordings_bp.route('/audio/<int:recording_id>/peaks')
@login_required
def get_audio_peaks(recording_id):
    """Waveform peaks of a recording's audio (src/services/waveform_peaks.py).

    For the timeline of the segment editor. Whoever may play the audio may
    read its peaks, and nobody else. Answers:
        200  the peaks file (application/octet-stream)
        202  it is being computed; ask again in `retry_after` seconds
        204  there are none (no audio file, or it cannot be decoded)
        404  no such recording for this user
    """
    try:
        recording = _playable_recording(recording_id)
        if recording is None:
            return jsonify(api_error('recording_or_audio_not_found')), 404
        if recording.audio_deleted_at:
            return '', 204
        from src.services.waveform_peaks import get_peaks
        result = get_peaks(get_storage_service(), current_app.config['UPLOAD_FOLDER'], recording.id,
                           recording.audio_path, log=current_app.logger)
        if result.status == 'pending':
            response = jsonify({'status': 'pending', 'retry_after': 2})
            response.headers['Retry-After'] = '2'
            response.headers['Cache-Control'] = 'no-store'
            return response, 202
        if result.status != 'ready':
            return '', 204
        response = send_file(result.path, mimetype='application/octet-stream', conditional=True,
                             etag=result.etag, max_age=0)
        response.headers['Cache-Control'] = 'private, no-cache'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
    except HTTPException:
        # A range past the end stays a 416 with its Content-Range (#703)
        raise
    except Exception as e:
        current_app.logger.error(f"Error serving waveform peaks for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/audio/<int:recording_id>')
@login_required
@audit.access(audit.media_event, also=audit.MEDIA_EVENTS)
def get_audio(recording_id):
    """Serve audio file for a recording.

    Query parameters:
        download: If 'true', serves file as attachment for download
    """
    try:
        recording = _playable_recording(recording_id)
        if recording is None:
            return jsonify(api_error('recording_or_audio_not_found')), 404
        storage = get_storage_service()

        # Check if download is requested
        download = request.args.get('download', 'false').lower() == 'true'
        serve_mime = served_media_mime(recording.mime_type, recording.audio_path)
        download_name = None
        if download:
            # Generate filename from recording title or use default
            filename = recording.title or f'recording_{recording_id}'
            # Sanitize filename; the extension is the stored format's (#762)
            filename = "".join(c for c in filename if c.isalnum() or c in (' ', '-', '_')).strip()
            ext = download_extension(serve_mime, recording.audio_path, recording.original_filename)
            download_name = f"{filename}{ext}"
        delivery = storage.get_audio_delivery(
            recording.audio_path,
            download=download,
            mime_type=serve_mime,
            download_name=download_name,
            fallback_name=download_fallback_name(f'recording-{recording_id}', download_name),
            is_public=False,
        )

        if delivery.mode == 'redirect_url':
            # A range under an earlier revision is refused here (#707)
            rejection = stale_media_redirect_response(recording, download=download)
            if rejection is not None:
                return rejection
            return redirect(delivery.url, code=302)

        if not delivery.local_path or not os.path.exists(delivery.local_path):
            current_app.logger.error(f"Audio file of recording {recording.id} missing from server: {loggable_locator(recording.audio_path)}")
            return jsonify(api_error('audio_file_missing')), 404

        return recording_media_response(recording, delivery.local_path, serve_mime,
                                        download=download, download_name=download_name)
    except HTTPException:
        # A range past the end stays a 416 with its Content-Range (#703)
        raise
    except Exception as e:
        current_app.logger.error(f"Error serving audio for recording {recording_id}: {loggable_error(e)}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# --- Chat with Transcription ---

@recordings_bp.route('/chat', methods=['POST'])
@login_required
def chat_with_transcription():
    """Chat with a specific recording's transcription."""
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('no_data_provided')), 400

        recording_id = data.get('recording_id')
        user_message = data.get('message')
        message_history = data.get('message_history', [])

        if not recording_id:
            return jsonify(api_error('no_recording_id')), 400
        # An id in the column range, never a lookup that overflows (#664)
        if not is_db_id(recording_id):
            return jsonify(api_error('recording_not_found')), 404
        # Stripped; blank or holding NUL is no question (#670)
        user_message, message_error = checked_question(user_message, api_error('no_message_provided'))
        if message_error:
            return jsonify(message_error), 400
        raw_history = message_history
        message_history, bad_history = checked_history(message_history)
        if bad_history:
            return jsonify(bad_history), 400
        from src.utils.localization import request_language as _request_language
        history_notice = history_trimmed_event(raw_history, message_history, _request_language())

        # Get the recording
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # Check if transcription exists
        if not recording.transcription or len(recording.transcription.strip()) < 10:
            return jsonify(api_error('no_transcription_for_recording')), 400

        # Check if transcription is an error message (not actual content)
        if is_transcription_error(recording.transcription):
            return jsonify(api_error('chat_blocked_transcription_failed')), 400

        # Check if a chat model is available
        if not _chat_model_configured():
            return jsonify(api_error('chat_client_not_configured')), 503

        # One prompt builder for every recording chat (web panel, incognito,
        # API v1): the whole transcript with segment markers when it has
        # segments, the participants, the notes this user can see, the
        # output language and the assistant's name (Ambrose phase 2a). The
        # history keeps the numbering the panel showed for earlier citations.
        from src.services.assistant_events import (agent_user_context, panel_history, recording_events,
                                                   tools_for_surface)
        from src.services.inquire_agent import run_inquire_agent
        from src.services.recording_chat import build_chat_messages, transcript_cut
        from src.utils.localization import request_language
        messages, segments = build_chat_messages(recording, current_user, user_message,
                                                 panel_history(message_history), with_sources=True)

        # Library tools on an open recording (Ambrose 2b): with the agent on,
        # the model may also search the other recordings the user can access.
        # The panel has no filters (they live on the Ask page), so any
        # filter_* fields in the request are ignored. With the agent off, or
        # when the endpoint rejects tool calls, the answer is the
        # transcript-only one.
        recording_scope = None
        if _assistant_library_tools():
            filters = {}
            limit = SystemSetting.get_setting('transcript_length_limit', 30000)
            recording_scope = {
                'messages': messages,
                'recording_id': recording.id,
                'markers': bool(segments),
                'cut': transcript_cut(recording, segments, limit),
            }
            user_ctx = agent_user_context(current_user, request_language())

        # Capture context before generator starts (app context may not be available inside generator)
        user_id = current_user.id
        app = current_app._get_current_object()

        # Resolved here, in the request context, before the response streams.
        chat_temperature = get_temperature('chat')

        def transcript_only():
            """The single-call answer from the transcript in the prompt."""
            stream = call_chat_completion(
                messages=messages,
                temperature=chat_temperature,
                max_tokens=int(os.environ.get("CHAT_MAX_TOKENS", "2000")),
                stream=True,
                user_id=user_id,
                operation_type='chat'
            )
            # Thinking tags split off; `source` events are added below. The
            # usage row records the chat model the role resolved to.
            yield from process_streaming_with_thinking(
                stream, user_id=user_id, operation_type='chat',
                model_name=get_chat_config()['model_name'], app=app)

        # Read here, in the request: the recording is not loaded while the
        # answer streams.
        _echo_sources = [value for value in (recording.transcription, recording.summary, recording.notes,
                                             recording.title, recording.participants,
                                             recording.original_filename, user_message)
                         if isinstance(value, str)]

        def chat_error_text(error):
            return user_error_text(error, extra_sources=_echo_sources)

        def generate():
            # Push app context for entire generator execution
            # This is needed because call_chat_completion checks budget which requires db access
            ctx = app.app_context()
            ctx.push()
            try:
                if recording_scope is None:
                    raw = transcript_only()
                else:
                    raw = run_inquire_agent(
                        app, user_id, user_ctx, user_message, [], None, filters,
                        legacy_fallback=transcript_only, llm_call=call_chat_completion,
                        tool_names=tools_for_surface('recording'), recording_scope=recording_scope,
                        operation_type='chat')
                # `source` events for the model's segment citations
                # (src/services/assistant_events.py).
                if history_notice:
                    yield history_notice
                for event in recording_events(raw, segments):
                    yield event

            except TokenBudgetExceeded as e:
                app.logger.warning(f"Token budget exceeded for user {user_id}: {e}")
                yield f"data: {json.dumps({'error': str(e), 'budget_exceeded': True})}\n\n"
            except Exception as e:
                log_failure(app.logger, 'error',
                            f"Error during chat stream generation for recording {recording_id}", e)
                # Provide more helpful error message for connection issues
                error_msg = str(e).lower()
                if 'connection' in error_msg or 'connect' in error_msg or 'refused' in error_msg:
                    yield f"data: {json.dumps(api_error('llm_connection_failed'))}\n\n"
                else:
                    # The provider's short message, without what it repeats
                    # of the transcript or the question.
                    yield f"data: {json.dumps({'error': chat_error_text(e)})}\n\n"
            finally:
                ctx.pop()

        return Response(generate(), mimetype='text/event-stream')

    except Exception as e:
        log_failure(current_app.logger, 'error', "Error in chat endpoint", e)
        error_msg = str(e).lower()
        if 'connection' in error_msg or 'connect' in error_msg or 'refused' in error_msg:
            return jsonify(api_error('llm_connection_failed')), 503
        _data = request.get_json(silent=True) or {}
        _recording = db.session.get(Recording, _data.get('recording_id')) if is_db_id(_data.get('recording_id')) else None
        return jsonify({'error': user_error_text(
            e, _recording, extra_sources=[v for v in (_data.get('message'),) if isinstance(v, str)])}), 500


@recordings_bp.route('/api/recordings/<int:recording_id>/options', methods=['GET'])
@login_required
def get_recording_options(recording_id):
    """The tags and folders the caller may use on this recording, as ids.

    tag_ids can be put on and removable_tag_ids taken off (tag_apply.py),
    folder_ids are the folders it may go into, and no_folder says whether it
    may leave its folder (folder_assign.py). A folder the caller cannot see
    is answered as no folder. The interface offers these, so it has no copy
    of the rules.
    """
    from src.models import Folder, GroupMembership
    from src.services.folder_assign import folder_assign_error, folders_enabled
    from src.services.recording_access import EDIT, can
    from src.services.recording_scope import visible_folder
    from src.services.tag_apply import tag_apply_error, tag_remove_error
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    groups = [g for (g,) in db.session.query(GroupMembership.group_id).filter_by(user_id=current_user.id)]

    def usable(model):
        return model.query.filter(db.or_(
            db.and_(model.group_id.is_(None), model.user_id == current_user.id), model.group_id.in_(groups)))

    tags = {tag.id: tag for tag in usable(Tag)}
    on = {tag.id: tag for tag in recording.get_visible_tags(current_user)}
    may_move = folders_enabled() and can(current_user, recording, EDIT)
    folders = [folder for folder in usable(Folder)] if may_move else []
    denied = 'target_folder_access_denied'
    share = recording_access.shares_of(current_user, [recording.id]).get(recording.id)
    return jsonify({
        'tag_ids': sorted(i for i, tag in tags.items()
                          if i not in on and not tag_apply_error(current_user, recording, tag)),
        'removable_tag_ids': sorted(i for i, tag in on.items() if not tag_remove_error(current_user, recording, tag)),
        'folder_ids': sorted(f.id for f in folders if not folder_assign_error(recording, f, current_user, denied)),
        'no_folder': may_move and (visible_folder(recording, current_user.id, share) is None
                                   or not folder_assign_error(recording, None, current_user, denied)),
    })


# --- Tag Management for Recordings ---

@recordings_bp.route('/api/recordings/<int:recording_id>/tags', methods=['POST'])
@login_required
def add_tag_to_recording(recording_id):
    """Add a tag to a recording. Triggers auto-share for group tags."""
    try:
        recording = db.session.get(Recording, recording_id)
        # Check if user has view access to this recording
        # (Edit permission will be checked for group tags specifically)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        data, body_error = json_object_body()
        if body_error:
            return body_error
        tag_id = data.get('tag_id')

        if not tag_id:
            return jsonify(api_error('tag_id_required')), 400

        tag = db.session.get(Tag, tag_id)
        if not tag:
            return jsonify(api_error('tag_not_found')), 404

        # One rule for every path that puts a tag on a recording
        # (src/services/tag_apply.py): only the tag's owner uses a personal
        # tag, with view access; a group tag needs a member who owns the
        # recording, or an admin of the group with edit and re-share
        # permission (#578, #579).
        from src.services.tag_apply import adopt_tag, attach_tags, share_scope_refusal, tag_apply_error
        error_key = tag_apply_error(current_user, recording, tag)
        if error_key:
            return jsonify(api_error(error_key)), 403

        refusal = share_scope_refusal([tag], recording=recording, sharing_enabled=_self.ENABLE_INTERNAL_SHARING)
        if refusal is not None:
            return refusal

        if RecordingTag.query.filter_by(recording_id=recording_id, tag_id=tag.id).first():
            # The owner may take over a tag that someone else put on, and
            # agree to its current share settings
            if is_owner(recording, current_user) and adopt_tag(recording, tag,
                                                               sharing_enabled=_self.ENABLE_INTERNAL_SHARING):
                db.session.commit()
                return jsonify({'success': True, 'recording': _web_recording(recording), 'tag': tag.to_dict()})
            return jsonify(api_error('tag_already_on_recording')), 400

        # After the last tag; a group tag with sharing shares the completed
        # recording (src/services/tag_sharing.py)
        attach_tags(recording, [tag], by_owner=is_owner(recording, current_user),
                    sharing_enabled=_self.ENABLE_INTERNAL_SHARING)

        db.session.commit()

        # Return updated recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'recording': recording_dict,
            'tag': tag.to_dict()
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error adding tag to recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/<int:recording_id>/tags/<int:tag_id>', methods=['DELETE'])
@login_required
def remove_tag_from_recording(recording_id, tag_id):
    """Remove a tag from a recording. Cleans up auto-shares for group tags."""
    try:
        recording = db.session.get(Recording, recording_id)
        # Check if user has view access to this recording
        # (Edit permission will be checked for group tags specifically)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # One rule for putting a tag on a recording and taking it off
        # (src/services/tag_apply.py): only its owner takes off a personal
        # tag, with view access; a group tag needs a member who owns the
        # recording or administers the group, with edit access, or the
        # recording's owner.
        from src.services.tag_apply import detach_tags, tag_remove_error
        tag = db.session.get(Tag, tag_id)
        error_key = tag_remove_error(current_user, recording, tag)
        if error_key == 'tag_not_found':
            return jsonify(api_error('tag_not_on_recording')), 404
        if error_key:
            return jsonify(api_error(error_key)), 403

        # The shares the tag gave end with it, unless another group tag or
        # the recording's group folder still gives them (#570, #582)
        if not detach_tags(recording, [tag]):
            return jsonify(api_error('tag_not_on_recording')), 404

        db.session.commit()

        # Return updated recording with per-user status
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'recording': recording_dict
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error removing tag from recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/<int:recording_id>/tags/reorder', methods=['PUT'])
@login_required
def reorder_recording_tags(recording_id):
    """Reorder tags on a recording. Updates the order field for each RecordingTag."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        # Check if user has edit access to this recording
        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('recording_modify_denied')), 403

        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data or 'tag_ids' not in data:
            return jsonify(api_error('missing_tag_ids')), 400

        # Every item is checked before the first change (#657)
        tag_ids = data.get('tag_ids', [])
        if not is_int_list(tag_ids):
            return jsonify(api_error('invalid_tag_ids')), 400

        # Update order for each tag; a repeated id keeps its first place,
        # so the order stays without gaps
        for order, tag_id in enumerate(dict.fromkeys(tag_ids), 1):
            recording_tag = RecordingTag.query.filter_by(
                recording_id=recording_id,
                tag_id=tag_id
            ).first()
            if recording_tag:
                recording_tag.order = order

        db.session.commit()

        # Return updated recording
        recording_dict = _web_recording(recording)
        return jsonify({
            'success': True,
            'recording': recording_dict
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error reordering tags on recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# --- Bulk Operations ---

@recordings_bp.route('/api/recordings/bulk', methods=['DELETE'])
@login_required
@audit.emits('recording.deleted')
def bulk_delete_recordings():
    """Delete multiple recordings at once."""
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data or 'recording_ids' not in data:
            return jsonify(api_error('missing_recording_ids')), 400

        recording_ids = data.get('recording_ids', [])
        # A list of ids, every item checked before the first change (#666)
        if not is_int_list(recording_ids):
            return jsonify(api_error('invalid_recording_ids_list')), 400
        if len(recording_ids) == 0:
            return jsonify(api_error('recording_ids_empty')), 400

        from src.services.recording_deletion import (
            MAX_BATCH_DELETE, deletable_recording, delete_refusal, may_delete_recordings)
        # Limit bulk operations to prevent abuse
        if len(recording_ids) > MAX_BATCH_DELETE:
            return jsonify(api_error('bulk_delete_limit', max=MAX_BATCH_DELETE)), 400

        allowed = may_delete_recordings(current_user)
        if not allowed:
            return jsonify(api_error('recording_delete_admin_only')), 403

        deleted_ids = []
        errors = []

        for recording_id in recording_ids:
            try:
                recording = deletable_recording(recording_id, current_user, via_api=False)
                if recording is None:
                    errors.append(f"Recording {recording_id} not found")
                    continue

                if delete_refusal(current_user, recording, via_api=False, allowed=allowed):
                    errors.append(f"No permission for recording {recording_id}")
                    continue

                delete_recording_completely(recording, storage=get_storage_service())
                deleted_ids.append(recording_id)

            except Exception as e:
                db.session.rollback()
                current_app.logger.error(f"Error deleting recording {recording_id}: {e}")
                errors.append(f"Error with recording {recording_id}")

        if deleted_ids:
            cleanup_orphaned_speakers_quietly()

        return jsonify({
            'success': True,
            'deleted_ids': deleted_ids,
            'deleted_count': len(deleted_ids),
            'errors': errors if errors else None
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error in bulk delete: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/bulk-tags', methods=['POST'])
@login_required
def bulk_update_tags():
    """Add or remove a tag from multiple recordings."""
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('missing_request_body')), 400

        recording_ids = data.get('recording_ids', [])
        tag_id = data.get('tag_id')
        action = data.get('action', 'add')  # 'add' or 'remove'

        if not recording_ids or not tag_id:
            return jsonify(api_error('missing_recording_ids_or_tag_id')), 400
        # A list of ids, every item checked before the first change (#666)
        if not is_int_list(recording_ids):
            return jsonify(api_error('invalid_recording_ids_list')), 400
        if not is_db_id(tag_id):
            return jsonify(api_error('invalid_integer_value')), 400

        if action not in ['add', 'remove']:
            return jsonify(api_error('invalid_bulk_tag_action')), 400

        if len(recording_ids) > MAX_BULK_UPDATE:
            return jsonify(api_error('bulk_update_limit', max=MAX_BULK_UPDATE)), 400

        # Verify tag exists and user has access
        tag = db.session.get(Tag, tag_id)
        if not tag:
            return jsonify(api_error('tag_not_found')), 404

        # The tag first, then each recording, by the rule of every path that
        # puts a tag on a recording or takes it off (src/services/tag_apply.py)
        from src.services.tag_apply import (attach_tags, detach_tags, share_scope_refusal, tag_apply_error,
                                            tag_remove_error, tag_use_error)
        # A group tag the caller cannot use may still come off the caller's
        # own recordings (tag_remove_error), so a removal of a group tag is
        # decided per recording
        tag_error = tag_use_error(current_user.id, tag)
        if tag_error and not (action == 'remove' and tag.group_id):
            return jsonify(api_error('tag_use_denied' if tag_error == 'personal_tag_apply_own_only'
                                     else tag_error)), 403

        affected_ids = []
        # A recording the request leaves out is named here with the reason
        # (skipped_entry), as the bulk folder move does; a missing recording
        # and one the caller cannot see answer alike
        skipped = []

        def refused(recording, rule):
            if not recording or not has_recording_access(recording, current_user):
                return 'recording_not_found'
            return rule(current_user, recording, tag)

        if action == 'add':
            # A personal tag needs view access; a group tag edit access, and
            # on another user's recording a group admin with re-share
            # permission (#578). Others are skipped.
            recs_by_id = {
                r.id: r for r in Recording.query.options(*deferred_long_columns()).filter(
                    Recording.id.in_(set(recording_ids))).all()
            } if recording_ids else {}
            targets = []
            for recording_id in recording_ids:
                recording = recs_by_id.get(recording_id)
                error_key = refused(recording, tag_apply_error)
                if error_key:
                    skipped.append(skipped_entry(recording_id, error_key))
                else:
                    targets.append(recording)
            for recording in targets:
                refusal = share_scope_refusal([tag], recording=recording,
                                              sharing_enabled=_self.ENABLE_INTERNAL_SHARING)
                if refusal is not None:
                    return refusal
            for recording in targets:
                try:
                    # A group tag shares the same way as on the single-tag route (#591)
                    if attach_tags(recording, [tag], by_owner=is_owner(recording, current_user),
                                   sharing_enabled=_self.ENABLE_INTERNAL_SHARING):
                        affected_ids.append(recording.id)
                except Exception as e:
                    current_app.logger.error(f"Error updating tag for recording {recording.id}: {e}")
                    skipped.append(skipped_entry(recording.id, 'unexpected_error'))

        else:
            # The rule of the single remove: only its owner takes off a
            # personal tag, with view access; a group tag needs the group
            # rule, or the recording's owner. Others are skipped. The shares
            # the tag gave end with it (#570, #582).
            for recording_id in recording_ids:
                try:
                    recording = db.session.get(Recording, recording_id)
                    error_key = refused(recording, tag_remove_error)
                    if error_key:
                        skipped.append(skipped_entry(recording_id, error_key))
                        continue
                    if detach_tags(recording, [tag]):
                        affected_ids.append(recording_id)
                except Exception as e:
                    current_app.logger.error(f"Error updating tag for recording {recording_id}: {e}")
                    skipped.append(skipped_entry(recording_id, 'unexpected_error'))

        db.session.commit()

        return jsonify({
            'success': True,
            'affected_ids': affected_ids,
            'affected_count': len(affected_ids),
            'skipped': skipped,
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error in bulk tag update: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/bulk-reprocess', methods=['POST'])
@login_required
def bulk_reprocess():
    """Queue multiple recordings for reprocessing."""
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('missing_request_body')), 400

        recording_ids = data.get('recording_ids', [])
        reprocess_type = data.get('type', 'summary')  # 'transcription' or 'summary'

        if not recording_ids:
            return jsonify(api_error('missing_recording_ids')), 400
        # A list of ids, every item checked before the first change (#666)
        if not is_int_list(recording_ids):
            return jsonify(api_error('invalid_recording_ids_list')), 400

        if reprocess_type not in ['transcription', 'summary']:
            return jsonify(api_error('invalid_reprocess_type')), 400

        # Who may reprocess, the batch cap, the checks, clearing and settings
        # are those of a single reprocess (#412).
        from src.services.reprocessing import (
            batch_size_error, queue_transcription_reprocess, queue_summary_reprocess, reprocess_error,
            ReprocessError)
        cap_error = batch_size_error(recording_ids)
        if cap_error:
            return jsonify(cap_error), 400

        # A recording the rule refuses, or that cannot be queued, is left out
        # of queued_ids and named in skipped with its code, as in the bulk
        # folder move.
        queued_ids = []
        skipped = []
        recs_by_id = {
            r.id: r for r in Recording.query.options(*deferred_long_columns()).filter(
                Recording.id.in_(set(recording_ids))).all()
        } if recording_ids else {}

        for recording_id in recording_ids:
            try:
                recording = recs_by_id.get(recording_id)
                error = reprocess_error(recording, current_user)
                if error:
                    skipped.append(skipped_entry(recording_id, error[0]))
                    continue

                try:
                    if reprocess_type == 'transcription':
                        queue_transcription_reprocess(recording, current_user)
                    else:
                        queue_summary_reprocess(recording, current_user)
                except ReprocessError as e:
                    skipped.append(skipped_entry(recording_id, e.code))
                    continue

                queued_ids.append(recording_id)

            except Exception as e:
                db.session.rollback()
                current_app.logger.error(f"Error queueing reprocess for recording {recording_id}: {e}")
                skipped.append(skipped_entry(recording_id, 'unexpected_error'))

        db.session.commit()

        return jsonify({
            'success': True,
            'queued_ids': queued_ids,
            'queued_count': len(queued_ids),
            'skipped': skipped
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error in bulk reprocess: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@recordings_bp.route('/api/recordings/bulk-toggle', methods=['POST'])
@login_required
def bulk_toggle():
    """Toggle inbox or highlight for multiple recordings."""
    try:
        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data:
            return jsonify(api_error('missing_request_body')), 400

        recording_ids = data.get('recording_ids', [])
        field = data.get('field')  # 'inbox', 'highlight' or 'archive'
        value = data.get('value')  # True or False

        if not recording_ids or field is None or value is None:
            return jsonify(api_error('missing_bulk_status_fields')), 400
        # A list of ids, every item checked before the first change (#666)
        if not is_int_list(recording_ids):
            return jsonify(api_error('invalid_recording_ids_list')), 400

        if field not in ['inbox', 'highlight', 'archive']:
            return jsonify(api_error('invalid_bulk_status_field')), 400

        # A flag, read like every other one: "false" is false (#674)
        value = parse_flag(value)
        if value is None:
            return jsonify(api_error('invalid_boolean_flag', key='value')), 400

        if len(recording_ids) > MAX_BULK_UPDATE:
            return jsonify(api_error('bulk_update_limit', max=MAX_BULK_UPDATE)), 400

        affected_ids = []
        recs_by_id = {
            r.id: r for r in Recording.query.options(*deferred_long_columns()).filter(
                Recording.id.in_(set(recording_ids))).all()
        } if recording_ids else {}

        for recording_id in recording_ids:
            try:
                recording = recs_by_id.get(recording_id)
                if not recording:
                    continue

                # Authorization: only act on recordings the user actually has
                # access to. Without this, set_user_recording_status would
                # create a per-user status row for ANY recording id (treating
                # the caller as a "shared recipient"), leaking a cross-user
                # existence oracle and polluting the table. Mirrors the single
                # toggle_inbox / toggle_highlight endpoints.
                if not has_recording_access(recording, current_user):
                    continue

                # Use set_user_recording_status which handles both owners and shared users
                if field == 'inbox':
                    set_user_recording_status(recording, current_user, is_inbox=value, commit=False)
                elif field == 'archive':
                    from src.services.recording_state import set_user_archived
                    set_user_archived(recording, current_user, value, commit=False)
                else:
                    set_user_recording_status(recording, current_user, is_highlighted=value, commit=False)

                affected_ids.append(recording_id)

            except Exception as e:
                current_app.logger.error(f"Error toggling {field} for recording {recording_id}: {e}")

        db.session.commit()

        return jsonify({
            'success': True,
            'affected_ids': affected_ids,
            'affected_count': len(affected_ids)
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error in bulk toggle: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


# --- Auto-deletion and Chunks Processing ---

@recordings_bp.route('/api/recordings/<int:recording_id>/toggle_deletion_exempt', methods=['POST'])
@login_required
@audit.emits('recording.edited')
def toggle_deletion_exempt(recording_id):
    """Toggle the deletion_exempt flag for a recording."""
    try:
        # The owner's alone; a site admin has no bypass (recording_access)
        recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
        if refused == recording_access.NOT_FOUND:
            return jsonify(api_error('recording_not_found')), 404
        if refused:
            return jsonify(api_error('permission_denied')), 403

        # Toggle the flag
        recording.deletion_exempt = not recording.deletion_exempt
        audit.edited(recording, ['deletion_exempt'])
        db.session.commit()

        return jsonify({
            'success': True,
            'deletion_exempt': recording.deletion_exempt
        })
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error toggling deletion exempt for recording {recording_id}: {e}")
        return internal_error(e)


@recordings_bp.route('/api/recording/<int:recording_id>/process_chunks', methods=['POST'])
@login_required
def process_recording_chunks_endpoint(recording_id):
    """Process chunks for a specific recording."""
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not is_owner(recording, current_user):
            return jsonify(api_error('permission_denied')), 403

        success = process_recording_chunks(recording_id)
        if success:
            return jsonify({'message': translate('server.apiMessage.chunksProcessed')})
        else:
            return jsonify(api_error('chunk_processing_failed')), 500

    except Exception as e:
        current_app.logger.error(f"Error in process chunks endpoint: {e}")
        return internal_error(e)


# --- Inquire Mode API Endpoints ---


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_AUTO_DELETION',
    'DELETION_MODE',
    'ENABLE_INTERNAL_SHARING',
    'ENABLE_INCOGNITO_MODE',
    'SHOW_USERNAMES_IN_UI',
    'DISABLE_BROWSER_RECORDING',
)
