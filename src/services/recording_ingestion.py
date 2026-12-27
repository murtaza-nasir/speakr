"""Upload ingestion: the pipeline behind ``ingest_uploaded_recording``.

``ingest_uploaded_recording`` (src/api/recordings.py) runs every upload
through one pipeline: POST /upload, the share target, API v1 uploads,
sliced upload finalization and the file monitor. It is a facade for
:func:`ingest`, which runs the steps below in order inside the outer error
handling and the staging cleanup (discussion #556).

Duplicate detection:

* :func:`lookup_duplicate` hashes the staged upload and finds an earlier
  recording of the same bytes and the same kept span.
* :func:`handle_duplicate_replay` answers an upload that repeats an earlier
  one with that recording. The voice-recorder endpoint always asks for it
  (``reuse_duplicate``). Every other upload is stored again as a new
  recording with a ``duplicate_warning``, unless the administrator turned
  on ``replay_duplicate_uploads``: then :func:`find_replayable_duplicate`
  picks the earlier recording to answer with, if one is usable and was made
  with the same options. The file monitor and the meeting bots never
  replay, and neither does a join part or an upload with
  ``allow_duplicate=true``.

Size policy:

* :func:`resolve_size_policy` works out the per-type size limit, the
  request ceiling and whether chunking lifts the limit, before the upload
  is saved; :func:`enforce_size_policy` refuses an upload over them.
* :func:`recheck_size_after_probe` applies the regular limit once the probe
  shows that a video extension did not mean a video.

Probe:

* :func:`probe_upload` reads the upload's codecs with ffprobe, repairing a
  malformed .webm/.mkv header.
* :func:`has_video_after_failed_probe` takes a video extension as video
  when the probe did not finish, under _self.VIDEO_RETENTION or
  _self.VIDEO_PASSTHROUGH_ASR.

Conversion:

* :func:`decide_conversion` keeps a retained video or a join part as it is,
  leaves a readable file to the convert job, or asks for conversion now.
* :func:`convert_upload_in_request` converts the file before the request is
  answered and turns an FFmpeg failure into the error answer.
* :func:`check_extracted_audio_size` refuses a video whose extracted audio
  is over the regular limit.

Storage and database writes:

* :func:`select_tags_and_folder` reads the upload's tags and folder from the
  form and keeps those the owner may use.
* :func:`store_recording` reserves the owner's quota, creates the recording,
  stores the file and commits the recording with its tags and folder shares.
* :func:`_ingest_join_part` stores one part of a join instead of a
  recording of its own, answers pending while the group is incomplete
  or with the joined recording if it already exists, and creates that
  recording when the part completes the group.
* :func:`handle_unique_conflict` answers, from the caller's error handling,
  an upload whose rows hit a unique index (#476).
* :func:`build_ingestion_response` assembles the success answer.

Enqueue:

* :func:`enqueue_ingestion_jobs` queues the convert job of a deferred
  conversion or the transcribe job, then emits recording.created.

Assembly:

* :func:`ingest` runs the steps for one upload and answers it.
"""

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Any, NamedTuple, Optional

from flask_login import current_user
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

from src.database import db
from src.utils.error_text import describe_error
from src.models import (
    Folder, ProcessingJob, Recording, SystemSetting, Tag,
)
from src.models.recording_status import WAITING_STATUSES
from src.services.recording_create import announce_created, new_recording, fill_recording
from src.services.tag_apply import attach_tags, tag_use_error
from src.services.job_queue import CONVERT_WORKERS, job_queue
from src.services.transcription_defaults import resolve_transcription_params
from src.utils.audio_conversion import convert_if_needed, needs_conversion_for_upload
from src.utils.dates import MeetingDateError, parse_meeting_date, to_utc_naive
from src.utils.log_filters import loggable_error, loggable_locator, loggable_path
from src.utils.ffmpeg_utils import FFmpegError, FFmpegNotFoundError, FFmpegTimeoutError
from src.utils.ffprobe import (
    FFProbeError, creation_date_from_probe, file_probe_stat, get_codec_info, get_creation_date,
    get_duration, has_audio_stream, mp3_duration_is_estimated_from_probe, probe_rejected_input,
    probe_stat_matches, try_repair_malformed_webm,
)
from src.utils.filenames import shorten_filename
from src.utils.localization import api_error, format_number, translate
from src.utils.mime import stored_media_mime


# Extensions taken as video before (or without) a probe: the size limit
# before the upload is saved, and the fallback when the probe fails.
VIDEO_EXTENSIONS = frozenset({'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v', '.wmv', '.flv', '.ts', '.mts'})

# No probed duration to hand the chunking check: it measures the file itself.
_DURATION_NOT_PROBED = object()

# Set at startup by init_ingestion_helpers, which is called from
# src.api.recordings.init_recordings_helpers. While a value is None, the
# flags are read from src.config.app_config, the storage getter is imported
# from src.services.storage, and the logger and config are those of the
# current Flask app, each at call time. Without a chunking service, uploads
# are not split by the app.
chunking_service = None
USE_ASR_ENDPOINT = None
USE_NEW_TRANSCRIPTION_ARCHITECTURE = None
get_storage_service = None
app_logger = None
flask_config = None


def init_ingestion_helpers(**kwargs):
    """Set the services, flags and app objects used by the ingestion."""
    global chunking_service, USE_ASR_ENDPOINT, USE_NEW_TRANSCRIPTION_ARCHITECTURE, get_storage_service
    global app_logger, flask_config
    chunking_service = kwargs.get('chunking_service')
    USE_ASR_ENDPOINT = kwargs.get('use_asr_endpoint')
    USE_NEW_TRANSCRIPTION_ARCHITECTURE = kwargs.get('use_new_transcription_architecture')
    get_storage_service = kwargs.get('get_storage_service')
    app_logger = kwargs.get('app_logger')
    flask_config = kwargs.get('flask_config')


def _use_asr_endpoint():
    """USE_ASR_ENDPOINT as set at startup, or the value in app_config."""
    if USE_ASR_ENDPOINT is not None:
        return USE_ASR_ENDPOINT
    from src.config import app_config
    return app_config.USE_ASR_ENDPOINT


def _use_new_transcription_architecture():
    """USE_NEW_TRANSCRIPTION_ARCHITECTURE as set at startup, or the value in app_config."""
    if USE_NEW_TRANSCRIPTION_ARCHITECTURE is not None:
        return USE_NEW_TRANSCRIPTION_ARCHITECTURE
    from src.config import app_config
    return app_config.USE_NEW_TRANSCRIPTION_ARCHITECTURE


def _storage_service():
    """The storage service, from the getter set at startup or from the storage module."""
    if get_storage_service is not None:
        return get_storage_service()
    from src.services.storage import get_storage_service as storage_getter
    return storage_getter()


def _logger():
    """The app logger set at startup, or that of the current Flask app."""
    if app_logger is not None:
        return app_logger
    from flask import current_app
    return current_app.logger


def _flask_config():
    """The Flask config set at startup, or that of the current app."""
    if flask_config is not None:
        return flask_config
    from flask import current_app
    return current_app.config


def _discard_staging(path):
    """Remove an upload's staging copy when the upload fails.

    A file handed to storage has already left the staging directory, so
    after that point this finds nothing to remove.
    """
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as e:
        _logger().warning(f"Could not remove staging file {loggable_path(path)}: {loggable_error(e, path)}")


@dataclass
class IngestionOutcome:
    """The answer to one upload: an HTTP status, a JSON body and the kind of answer.

    ``ingest`` returns an outcome, and ``ingest_uploaded_recording`` in
    src/api/recordings.py converts the outcome to a ``(response, status)``
    tuple. ``kind`` is for example ``created``, ``error`` or
    ``join_pending``. An error has its ``code`` in the body. ``recording_id``
    is the ``id`` in the body, or None.
    """
    status: int
    body: dict
    kind: str = 'response'

    @property
    def recording_id(self):
        return self.body.get('id') if isinstance(self.body, dict) else None

    @classmethod
    def from_response(cls, value, *, kind='response'):
        """The outcome for a Flask response, a ``(response, status)`` tuple or an outcome.

        An outcome is returned as it is. The status and the JSON body of a
        response are kept. The body is empty when the value has no JSON.
        """
        if isinstance(value, cls):
            return value
        response, status = value, None
        if isinstance(value, tuple) and len(value) == 2:
            response, status = value
        if status is None:
            status = getattr(response, 'status_code', 200)
        if isinstance(response, dict):
            body = response
        elif hasattr(response, 'get_json'):
            body = response.get_json(silent=True) or {}
        else:
            body = {}
        return cls(status=int(status), body=body, kind=kind)


class DuplicateLookup(NamedTuple):
    """What :func:`lookup_duplicate` found for one upload."""
    file_hash: Optional[str]
    existing: Optional[Recording]
    duplicate_warning: Optional[dict]


def lookup_duplicate(*, owner, filepath, form, processing_source, original_filename,
                     reuse_duplicate, trim_start=None, trim_end=None, file_hash=None):
    """Hash the staged upload and look for an earlier recording of it.

    The match is the same bytes and the same kept span. ``trim_start`` and
    ``trim_end`` are the resolved span: None keeps the start or the real end,
    so a range that still covers the whole file matches an upload with no
    range. A different span is a different recording. With reuse_duplicate the
    match must also have the same source, filename, notes and meeting date
    (or, without a meeting date, be under a day old). duplicate_warning is set
    only when reuse_duplicate is off, for the uploads that store a new copy.
    ``file_hash`` is the hash of the file as
    received, when the caller took it before the probe could repair the file
    (#340); without it the staged file is hashed here. A failure to hash or
    query is logged and leaves the remaining fields None.
    """
    # Imported at call time so a patch of src.utils.file_hash reaches it.
    from src.utils.file_hash import compute_file_sha256

    duplicate_warning = None
    existing = None
    try:
        file_hash = file_hash or compute_file_sha256(filepath)
        duplicate_query = Recording.query.filter_by(
            user_id=owner.id,
            file_hash=file_hash,
            upload_trim_start=trim_start,
            upload_trim_end=trim_end,
        )
        if reuse_duplicate:
            duplicate_query = duplicate_query.filter_by(
                processing_source=processing_source,
                original_filename=original_filename,
                notes=form.get('notes'),
            )
            # Read as the upload below stores it (src/utils/dates.py).
            try:
                replay_meeting_date = parse_meeting_date(form.get('meeting_date'))
            except MeetingDateError:
                replay_meeting_date = None
            if replay_meeting_date is not None:
                duplicate_query = duplicate_query.filter_by(meeting_date=replay_meeting_date)
            else:
                duplicate_query = duplicate_query.filter(
                    Recording.created_at >= datetime.utcnow() - timedelta(days=1)
                )
        existing = duplicate_query.first()
    except Exception as e:
        _logger().warning(f"Could not compute file hash or check duplicates: {loggable_error(e)}")

    # A replay (reuse_duplicate, or replay_duplicate_uploads) is answered by
    # handle_duplicate_replay instead.
    if existing and not reuse_duplicate:
        duplicate_warning = {
            'existing_recording_id': existing.id,
            'existing_title': existing.title,
            'existing_created_at': existing.created_at.isoformat() if existing.created_at else None
        }
        _logger().info(
            f"Duplicate file detected for user {owner.id}: "
            f"hash={file_hash[:12]}... matches recording {existing.id}"
        )

    return DuplicateLookup(file_hash, existing, duplicate_warning)


def hash_received_file(filepath):
    """SHA-256 of the staged upload as received, or None when it cannot be read."""
    from src.utils.file_hash import compute_file_sha256
    try:
        return compute_file_sha256(filepath)
    except Exception as e:
        _logger().warning(f"Could not compute file hash: {loggable_error(e)}")
        return None


def upload_recorded_in_app(owner, form):
    """Whether this upload proves an in-app recording, using up its session.

    A recording made in the browser was checked against the storage quota
    when it started, so its upload is accepted whatever its size. Only a
    signed-in browser can say so, never an API token, and only with the
    recorder session opened at the start. This is the single decision,
    evaluated where the request's authentication is available: a job that
    ingests the file later cannot tell a session request from a token one
    (``current_api_token`` is None outside a request), so the request hands
    the answer down instead of recomputing it.

    While browser recording is disabled (disable_browser_recording), no
    upload is exempt. The session named is still used up, so that its
    chunks are not finalized later into a second copy of the recording.
    """
    from src.services.storage_quota import recorder_session_reserves
    from src.utils.token_auth import current_api_token
    form = form or {}
    reserved = (str(form.get('from_recorder', '')).lower() == 'true'
                and current_api_token() is None
                and recorder_session_reserves(owner, form.get('recording_session_id'), use=True))
    return bool(reserved) and not _self.DISABLE_BROWSER_RECORDING


# The upload fields that change what the transcription or the summary
# produce. An upload that names one of them with another value than the
# earlier recording was made with is a new recording, never a replay.
RESULT_OPTIONS = ('language', 'min_speakers', 'max_speakers', 'hotwords', 'initial_prompt',
                  'transcription_model')
# The upload fields that only describe or file the recording. They do not
# prevent a replay. A replay stores none of them and names them in `ignored`.
ORGANIZING_FIELDS = ('title', 'notes', 'meeting_date', 'participants', 'external_refs')


def read_prompt_variables(form):
    """The upload's prompt variables: a sanitized dict, or None.

    Sent as a JSON string so several values fit in one form field. The
    sanitizer enforces identifier-shaped keys and the size limits per value
    and in total, so an arbitrary JSON blob cannot bloat the column.
    """
    from src.utils.prompt_variables import sanitize_variable_values
    raw = form.get('prompt_variables')
    if not raw:
        return None
    try:
        return sanitize_variable_values(json.loads(raw))
    except (TypeError, ValueError):
        _logger().warning(
            f"Could not parse prompt_variables form field as JSON ({len(raw)} characters)"
        )
        return None


def replayable_recording(recording, storage):
    """Whether a duplicate upload may be answered with this earlier recording.

    The one definition of a usable recording for replay_duplicate_uploads:
    the person who uploads the file again must find a recording that is in
    the main list and has, or will have, its audio and its transcript.

    * Not FAILED. A failed recording has no transcript, and uploading the
      file again is the usual way to try once more.
    * Not archived. An archived recording is hidden from the main list.
    * The audio was not removed (``audio_deleted_at``, set by retention or by
      the user) and the stored file still exists.

    A recording that still waits or is being processed is usable: the upload
    is answered with it, and it completes as it would have. A deleted
    recording has no row, so it never matches. A STITCHING placeholder has
    no file hash, so it never matches either.
    """
    if recording.status == 'FAILED' or recording.is_archived:
        return False
    if recording.audio_deleted_at is not None or not recording.audio_path:
        return False
    try:
        return bool(storage.exists(recording.audio_path))
    except Exception as e:
        _logger().warning(
            f"Could not check the stored file of recording {recording.id}: {loggable_error(e)}")
        return False


def _named(form, name):
    """The value an upload gives a field, or None when it leaves it out or empty."""
    value = form.get(name)
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _same_option(name, named, stored):
    if name in ('min_speakers', 'max_speakers'):
        try:
            return stored is not None and int(named) == int(stored)
        except (TypeError, ValueError):
            return False
    return stored is not None and named.casefold() == str(stored).strip().casefold()


def result_options_differ(form, recording, *, effective_audio_only):
    """Whether the upload names an option the earlier recording was not made with.

    Only an option the upload names counts: a field left out or empty asks
    for nothing in particular, and the earlier recording answers it. A named
    option is compared with the parameters of the recording's transcription
    job. Without that job (completed jobs are removed after some days) the
    language, the hotwords and the prompt are read from the recording, and
    any other named option counts as different, because it can no longer be
    shown to be the same. ``keep_audio_only`` and ``prompt_variables`` are
    compared with the recording's own columns.
    """
    named = {name: _named(form, name) for name in RESULT_OPTIONS}
    named = {name: value for name, value in named.items() if value is not None}
    if named.get('transcription_model'):
        from src.services.transcription_defaults import resolve_transcription_model
        named['transcription_model'] = resolve_transcription_model(named['transcription_model'])
        if named['transcription_model'] is None:
            # Not a model a user may pick: the upload would run on the default.
            del named['transcription_model']
    if named:
        job = (ProcessingJob.query
               .filter(ProcessingJob.recording_id == recording.id,
                       ProcessingJob.job_type.in_(('transcribe', 'convert')))
               .order_by(ProcessingJob.id.desc()).first())
        stored = None
        if job is not None:
            try:
                stored = json.loads(job.params) if job.params else {}
            except (TypeError, ValueError):
                stored = None
            if stored is not None and job.job_type == 'convert':
                stored = stored.get('transcribe') or {}
        if stored is None:
            stored = {
                'language': recording.transcription_requested_language,
                'hotwords': recording.resolved_hotwords,
                'initial_prompt': recording.resolved_initial_prompt,
            }
        for name, value in named.items():
            if not _same_option(name, value, stored.get(name)):
                return True
    if _named(form, 'keep_audio_only') is not None \
            and bool(effective_audio_only) != bool(recording.keep_audio_only):
        return True
    if _named(form, 'prompt_variables') is not None \
            and (read_prompt_variables(form) or None) != (recording.prompt_variables or None):
        return True
    return False


def find_replayable_duplicate(*, owner, file_hash, trim_start, trim_end, form, storage,
                              effective_audio_only):
    """The earlier recording a duplicate upload is answered with, or None.

    The newest recording of the same owner with the same bytes and the same
    kept span that is usable (:func:`replayable_recording`) and was made
    with the options this upload names (:func:`result_options_differ`).
    Another user's recording of the same file never matches.
    """
    if not file_hash:
        return None
    candidates = (Recording.query
                  .filter_by(user_id=owner.id, file_hash=file_hash,
                             upload_trim_start=trim_start, upload_trim_end=trim_end)
                  .order_by(Recording.id.desc()).all())
    for candidate in candidates:
        if not replayable_recording(candidate, storage):
            continue
        if result_options_differ(form, candidate, effective_audio_only=effective_audio_only):
            continue
        return candidate
    return None


def unapplied_on_replay(form):
    """What a replayed upload asked for and the replay did not store.

    A replay returns the earlier recording as it is. The tags, the folder and
    the describing fields of the second upload are not applied to it: adding
    a group's tag or folder shares the recording, and an upload of a file is
    no request to share an older recording. They are named here, so that the
    answer does not claim them.
    """
    tag_ids = []
    index = 0
    while form.get(f'tag_ids[{index}]'):
        tag_ids.append(form.get(f'tag_ids[{index}]'))
        index += 1
    if not tag_ids and form.get('tag_id'):
        tag_ids.append(form.get('tag_id'))
    as_id = lambda raw: int(raw) if str(raw).isdigit() else raw  # noqa: E731
    folder_id = form.get('folder_id')
    return {
        'tag_ids': [as_id(raw) for raw in tag_ids],
        'folder_id': as_id(folder_id) if folder_id else None,
        'fields': [name for name in ORGANIZING_FIELDS if _named(form, name) is not None],
    }


def handle_duplicate_replay(existing, *, owner, filepath, file_hash, success_status,
                            duplicate_form=None):
    """Answer an upload with the recording an earlier upload of the file created.

    Removes this upload's staging copy and queues the transcription again if
    the recording is still waiting without a job. Returns the response.

    A retry of the voice-recorder endpoint is marked ``idempotent_replay``.
    With ``duplicate_form`` (the form of an upload answered under
    replay_duplicate_uploads) the answer has ``duplicate_replay`` and
    ``duplicate_of`` instead, and ``ignored`` names what the upload asked
    for and the replay did not store. ``idempotent_replay`` keeps its one
    meaning: the idempotency key or the client's upload id matched.
    """
    # The existing recording already owns the durable media object, so
    # the retry's staging copy is never needed for job recovery. Remove
    # it before enqueueing to avoid leaking one full file each time a
    # temporarily unavailable queue makes ASR retry the delivery.
    _discard_staging(filepath)

    # A pending conversion queues the transcription when it is done.
    existing_job = ProcessingJob.query.filter(
        ProcessingJob.recording_id == existing.id,
        ProcessingJob.job_type.in_(('transcribe', 'convert')),
    ).first()
    if existing.status in WAITING_STATUSES and existing_job is None:
        # Resolve from the existing recording (tags/folder aware), not
        # just the owner: equivalent for ASR-sourced recordings today,
        # but robust if another caller ever reuses this recovery path.
        recovery_params = resolve_transcription_params(existing)
        job_queue.enqueue(
            user_id=owner.id,
            recording_id=existing.id,
            job_type='transcribe',
            params=recovery_params,
            is_new_upload=True,
        )
    _logger().info(
        f"{'Duplicate' if duplicate_form is not None else 'Idempotent'} upload replay for user {owner.id}: "
        f"hash={file_hash[:12]}... matches recording {existing.id}"
    )
    response_data = existing.to_dict(viewer_user=owner)
    if duplicate_form is not None:
        response_data['duplicate_replay'] = True
        response_data['duplicate_of'] = existing.id
        response_data['ignored'] = unapplied_on_replay(duplicate_form)
    else:
        response_data['idempotent_replay'] = True
    kind = 'duplicate_replay' if duplicate_form is not None else 'idempotent_replay'
    return IngestionOutcome(status=success_status, body=response_data, kind=kind)


class SizePolicy(NamedTuple):
    """The size limits :func:`resolve_size_policy` set for one upload."""
    keep_audio_only_flag: bool
    effective_audio_only: bool
    is_likely_video_by_ext: bool
    original_file_size: int
    regular_limit_mb: int
    audio_only_limit_mb: int
    effective_limit_mb: int
    effective_limit_bytes: int
    max_content_length: Optional[int]
    connector_specs: Optional[Any]
    should_enforce_size_limit: bool


def resolve_size_policy(*, file, form, original_filename, enforce_upload_limits):
    """Work out the size limits for an upload before it is saved.

    Reads the upload's size from file (leaving it at the start), the
    keep_audio_only form field, the per-type limits and the request ceiling,
    and whether chunking lifts the per-type limit. Raises nothing itself:
    :func:`enforce_size_policy` refuses an upload over the limits.
    """
    # Per-upload override for VIDEO_RETENTION. When True, the
    # processing pipeline extracts audio and discards the video stream
    # regardless of the server's VIDEO_RETENTION env var. Also signals
    # that this upload is allowed to exceed max_file_size_mb because
    # only the extracted audio needs to fit that limit. Sent by the
    # frontend either explicitly (toggle) or implicitly when
    # VIDEO_RETENTION is off and the queued file is video.
    keep_audio_only_flag = form.get('keep_audio_only', 'false').lower() == 'true'
    effective_audio_only = keep_audio_only_flag or not _self.VIDEO_RETENTION

    # Detect "this looks like a video" by extension up front so the
    # size-gate can pick the right limit before reading any bytes.
    # ffprobe runs later and is authoritative for the keep-video
    # decision; the extension list here is a pre-save heuristic.
    _ext_lower = os.path.splitext(original_filename)[1].lower()
    is_likely_video_by_ext = _ext_lower in VIDEO_EXTENSIONS

    # Get original file size
    file.seek(0, os.SEEK_END)
    original_file_size = file.tell()
    file.seek(0)

    # Resolve effective size limit. Video files (by extension) get
    # the larger video cap regardless of whether the user opted
    # into "Keep audio only". Audio files use the regular cap.
    # This is the option-B model: admins set a single per-file-type
    # upload cap and don't have to think about how the keep-audio
    # toggle interacts with size validation. The post-extraction
    # guard further down still enforces that the *stored* artifact
    # fits the regular limit when only audio is kept.
    regular_limit_mb = int(SystemSetting.get_setting('max_file_size_mb', 250))
    audio_only_limit_mb = int(
        SystemSetting.get_setting('max_audio_only_video_size_mb', regular_limit_mb * 4)
    )
    if is_likely_video_by_ext:
        effective_limit_mb = audio_only_limit_mb
    else:
        effective_limit_mb = regular_limit_mb
    effective_limit_bytes = effective_limit_mb * 1024 * 1024

    # Check size limit before saving - only enforce if chunking is disabled or connector handles it
    max_content_length = _flask_config().get('MAX_CONTENT_LENGTH')

    # Get connector specifications for chunking decisions
    connector_specs = None
    if _use_new_transcription_architecture():
        try:
            from src.services import asr_config
            connector = asr_config.default_connector()
            if connector:
                connector_specs = connector.specifications
        except Exception as e:
            _logger().warning(f"Could not get connector specs for upload: {e}")

    # Chunking (app-level, or inside the connector) lifts the per-type
    # policy cap; the WSGI ceiling always applies (#533, enforce_size_policy).
    should_enforce_size_limit = enforce_upload_limits
    if chunking_service:
        from src.audio_chunking import get_effective_chunking_config
        chunking_config = get_effective_chunking_config(connector_specs)
        if chunking_config.enabled or chunking_config.source == 'connector_internal':
            should_enforce_size_limit = False
            if chunking_config.source == 'connector_internal':
                _logger().info(f"Connector handles chunking internally - skipping {original_file_size/1024/1024:.1f}MB size limit check")
            elif chunking_config.mode == 'size':
                _logger().info(f"Size-based chunking enabled ({chunking_config.limit_value}MB, source={chunking_config.source}) - skipping {original_file_size/1024/1024:.1f}MB size limit check")
            else:
                _logger().info(f"Duration-based chunking enabled ({chunking_config.limit_value}s, source={chunking_config.source}) - skipping {original_file_size/1024/1024:.1f}MB size limit check")

    return SizePolicy(
        keep_audio_only_flag=keep_audio_only_flag,
        effective_audio_only=effective_audio_only,
        is_likely_video_by_ext=is_likely_video_by_ext,
        original_file_size=original_file_size,
        regular_limit_mb=regular_limit_mb,
        audio_only_limit_mb=audio_only_limit_mb,
        effective_limit_mb=effective_limit_mb,
        effective_limit_bytes=effective_limit_bytes,
        max_content_length=max_content_length,
        connector_specs=connector_specs,
        should_enforce_size_limit=should_enforce_size_limit,
    )


def enforce_size_policy(policy, *, enforce_upload_limits):
    """Refuse, before it is saved, an upload over the request ceiling or the per-type limit.

    Raises RequestEntityTooLarge. The caller binds the policy's limits
    first, since its handler reports them.
    """
    # Two ceilings to consider. The Werkzeug `max_content_length` is
    # the WSGI hard cap; Werkzeug enforces it as well, and it is checked
    # here on every upload whatever the chunking setting (#533). The
    # smaller `effective_limit_bytes` is the per-request policy cap
    # (which differs between regular and audio-only-video uploads), and
    # chunking lifts it.
    if (enforce_upload_limits and policy.max_content_length
            and policy.original_file_size > policy.max_content_length):
        raise RequestEntityTooLarge()
    if policy.should_enforce_size_limit and policy.original_file_size > policy.effective_limit_bytes:
        raise RequestEntityTooLarge()


class SizeRecheck(NamedTuple):
    """The limits after :func:`recheck_size_after_probe`, and whether the upload is over them."""
    is_likely_video_by_ext: bool
    effective_limit_mb: int
    too_large: bool


def recheck_size_after_probe(*, codec_info, has_video, original_filename, is_likely_video_by_ext,
                             effective_limit_mb, regular_limit_mb, should_enforce_size_limit,
                             original_file_size):
    """Apply the regular limit once the probe shows a video extension did not mean video.

    An upload the probe found to be audio-only, or could not read, gets the
    regular limit. too_large is True where the upload is over it; the caller
    then binds the returned limits and raises RequestEntityTooLarge.
    """
    # The extension is only a pre-probe size hint. Once ffprobe proves the
    # upload is audio-only, do not let a video-looking filename grant the
    # larger video upload ceiling.
    if codec_info is not None and is_likely_video_by_ext and not has_video:
        is_likely_video_by_ext = False
        if should_enforce_size_limit and original_file_size > regular_limit_mb * 1024 * 1024:
            effective_limit_mb = regular_limit_mb
            return SizeRecheck(is_likely_video_by_ext, effective_limit_mb, True)

    # A file the probe could not read, with a video extension, under
    # VIDEO_RETENTION or VIDEO_PASSTHROUGH_ASR (see has_video_after_failed_probe).
    if codec_info is None and (_self.VIDEO_RETENTION or _self.VIDEO_PASSTHROUGH_ASR) and not has_video:
        file_ext = os.path.splitext(original_filename)[1].lower()
        if file_ext in VIDEO_EXTENSIONS:
            # A failed probe cannot justify the larger video ceiling: an
            # arbitrary blob or audio file can also carry a video-looking
            # extension. Require positive video detection for oversized
            # uploads; smaller files can continue through conversion.
            if should_enforce_size_limit and original_file_size > regular_limit_mb * 1024 * 1024:
                effective_limit_mb = regular_limit_mb
                is_likely_video_by_ext = False
                return SizeRecheck(is_likely_video_by_ext, effective_limit_mb, True)
    return SizeRecheck(is_likely_video_by_ext, effective_limit_mb, False)


class UploadProbe(NamedTuple):
    """What :func:`probe_upload` found in the staged upload."""
    codec_info: Optional[dict]
    probe_error: Optional[Exception]
    has_video: bool


def probe_upload(*, filepath, original_filename):
    """Probe the staged upload's codecs with ffprobe.

    A probe that fails leaves codec_info None and the FFProbeError in
    probe_error; a .webm, .weba, .mkv or .mka whose header is not at the front is
    trimmed to it and probed again (#340).
    """
    # Probe once and use shared conversion utility
    # Scale timeout based on file size — large files (especially MP4 with moov at end) need more time
    file_size_mb = os.path.getsize(filepath) / (1024 * 1024)
    probe_timeout = max(10, min(60, int(file_size_mb / 10)))  # 10s min, scales ~1s per 10MB, 60s max
    codec_info = None
    probe_error = None
    try:
        codec_info = get_codec_info(filepath, timeout=probe_timeout)
        _logger().info(
            f"Detected codec for {loggable_path(filepath)}: "
            f"audio_codec={codec_info.get('audio_codec')}, "
            f"has_video={codec_info.get('has_video', False)}"
        )
    except FFProbeError as e:
        _logger().warning(f"Failed to probe {loggable_path(filepath)} (timeout={probe_timeout}s): {loggable_error(e, filepath)}. Will attempt conversion.")
        codec_info = None
        probe_error = e
        # #340: a browser MediaRecorder can produce a .webm whose EBML header
        # isn't at the front (chunk-order artifact, seen on crash-recovered
        # recordings). If so, trim to the real header and re-probe before we
        # fall through to a conversion that would just fail again.
        if os.path.splitext(original_filename)[1].lower() in ('.webm', '.weba', '.mkv', '.mka'):
            repaired_info = try_repair_malformed_webm(filepath, timeout=probe_timeout)
            if repaired_info is not None:
                codec_info = repaired_info
                probe_error = None
                _logger().info(f"Recovered malformed WebM header for {loggable_path(filepath)}; probe succeeded after trim")

    # Video retention/passthrough: skip conversion for videos, processing pipeline handles extraction
    has_video = codec_info.get('has_video', False) if codec_info else False

    return UploadProbe(codec_info, probe_error, has_video)


class UploadTrimError(Exception):
    """A trim range the upload cannot apply. ``code`` is the API error code."""

    def __init__(self, code):
        self.code = code


_WHOLE_SECONDS = re.compile(r"-?\d+\Z")
# int() refuses a digit string longer than this (sys.get_int_max_str_digits,
# 4300 by default) with ValueError. A trim field that long is not a duration.
# Refusing it here keeps the upload on invalid_trim_range instead of a 500.
_MAX_TRIM_DIGITS = 4300


def _whole_seconds_field(form, name):
    """The form field as a whole number of seconds, or None when it is absent.

    An empty string is absent. Anything else that is not a whole number
    raises UploadTrimError. A digit string longer than ``_MAX_TRIM_DIGITS``
    is the same refusal: converting it would raise ValueError.
    """
    raw = form.get(name) if form is not None else None
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    if _WHOLE_SECONDS.fullmatch(text) is None:
        raise UploadTrimError("invalid_trim_range")
    digits = text[1:] if text.startswith("-") else text
    if len(digits) > _MAX_TRIM_DIGITS:
        raise UploadTrimError("invalid_trim_range")
    try:
        return int(text)
    except ValueError:
        raise UploadTrimError("invalid_trim_range") from None


def check_upload_trim_fields(form):
    """Refuse what can be told of a range before the file has arrived.

    A sliced upload names its range when its session is created, so a range
    that no file could accept (not whole seconds, a negative start, an end
    not after the start, or less than MIN_KEPT_SECONDS) is refused before a
    slice is sent. What depends on the file's length is checked by
    resolve_upload_trim at finalize. Raises UploadTrimError.
    """
    from src.services.recording_trim import MIN_KEPT_SECONDS

    start = _whole_seconds_field(form, "trim_start")
    end = _whole_seconds_field(form, "trim_end")
    if start is not None and start < 0:
        raise UploadTrimError("invalid_trim_range")
    if end is not None and end <= (start or 0):
        raise UploadTrimError("invalid_trim_range")
    if end is not None and end - (start or 0) < MIN_KEPT_SECONDS:
        raise UploadTrimError("trim_too_short")


def resolve_upload_trim(form, filepath, codec_info):
    """The convert-job trim for this upload, or None when the whole file is kept.

    ``trim_start`` alone keeps from that second through the real end.
    ``trim_end`` alone keeps from the start through that second. An end at or
    beyond the probed duration keeps through the real end. A range that still
    covers the whole file returns None, so nothing is cut and no extra encode
    is added. Raises UploadTrimError when a present field is not a whole
    number of seconds, the start is negative or past the end, the span is
    empty (invalid_trim_range), the span is shorter than a trim in the
    transcript editor may keep (trim_too_short, MIN_KEPT_SECONDS), or the
    fields are present and the duration cannot be read.
    """
    from src.services.recording_trim import MIN_KEPT_SECONDS

    start = _whole_seconds_field(form, "trim_start")
    end = _whole_seconds_field(form, "trim_end")
    if start is None and end is None:
        return None
    duration = None
    if codec_info is not None:
        try:
            duration = get_duration(filepath, timeout=30, codec_info=codec_info)
        except Exception:
            duration = None
    if not duration or duration <= 0:
        raise UploadTrimError("audio_decode_failed")
    if start is not None and start < 0:
        raise UploadTrimError("invalid_trim_range")
    if start is not None and start >= duration:
        raise UploadTrimError("invalid_trim_range")
    if end is not None and end >= duration:
        end = None
    if end is not None and end <= (0 if start is None else start):
        raise UploadTrimError("invalid_trim_range")
    if (duration if end is None else end) - (start or 0) < MIN_KEPT_SECONDS:
        raise UploadTrimError("trim_too_short")
    params = {}
    if start:
        params["trim_start"] = start
    if end is not None:
        params["trim_end"] = end
    return params or None


def kept_duration(full_seconds, start, end):
    """Length of a span that has not been cut yet.

    The upload is answered while a deferred cut still has the whole file.
    Reporting that whole length makes the player show it, then jump to the
    span once the convert job finishes.
    """
    if not full_seconds or full_seconds <= 0:
        return full_seconds
    begin = float(start or 0)
    stop = float(full_seconds) if end is None else min(float(end), float(full_seconds))
    span = stop - begin
    if span <= 0:
        return float(full_seconds)
    return span


def has_video_after_failed_probe(*, codec_info, probe_error, has_video, original_filename):
    """Take a video extension as video when the probe did not finish.

    Only under _self.VIDEO_RETENTION or _self.VIDEO_PASSTHROUGH_ASR. A probe that read the
    file and rejected it is not overruled. Returns has_video.
    """
    # Fallback: if probe failed but VIDEO_RETENTION or VIDEO_PASSTHROUGH_ASR is on, check file extension
    # to avoid silently discarding video from files we couldn't probe
    if codec_info is None and (_self.VIDEO_RETENTION or _self.VIDEO_PASSTHROUGH_ASR) and not has_video:
        file_ext = os.path.splitext(original_filename)[1].lower()
        if file_ext in VIDEO_EXTENSIONS:
            if probe_error is not None and probe_rejected_input(probe_error):
                # ffprobe read the file and could not make sense of it.
                # Only a probe that did not finish is trusted to the
                # extension: this file goes through conversion, which
                # refuses it with audio_decode_failed, as without these
                # settings (#482).
                _logger().info(
                    f"ffprobe could not read '{file_ext}' upload; converting it as audio"
                )
            else:
                has_video = True
                _logger().info(
                    f"Probe failed but file extension '{file_ext}' indicates video — "
                    f"treating as video for {system_settings.setting('video_passthrough_asr' if _self.VIDEO_PASSTHROUGH_ASR else 'video_retention').env}"
                )
    return has_video


class ConversionDecision(NamedTuple):
    """How :func:`decide_conversion` treats one upload's media."""
    keep_video_for_this_upload: bool
    skip_conversion_for_join: bool
    chunking_will_handle_large_audio: bool
    extracted_audio_limit_mb: Optional[int]
    can_defer_conversion: bool
    conversion_deferred: bool
    convert_in_request: bool


def decide_conversion(*, codec_info, has_video, keep_audio_only_flag, join, original_filename,
                      should_enforce_size_limit, enforce_upload_limits, effective_audio_only,
                      is_likely_video_by_ext, regular_limit_mb, original_file_size, log_path=None):
    """Decide whether the upload is kept as it is, converted later or converted now.

    A retained or passed-through video and an audio part of a join are kept;
    a readable file with audio is left to the convert job (#543). Anything
    else has convert_in_request set: :func:`convert_upload_in_request`.
    log_path is the staged file: the log names the upload by it (#620).
    """
    # Per-upload `keep_audio_only` overrides VIDEO_RETENTION for this
    # request. VIDEO_PASSTHROUGH_ASR is an admin escape hatch that
    # sends video directly to the ASR endpoint — left untouched here.
    # A video without an audio track has nothing to transcribe: it goes
    # through conversion, which refuses it, as without these settings.
    keep_video_for_this_upload = (
        ((_self.VIDEO_RETENTION and not keep_audio_only_flag) or _self.VIDEO_PASSTHROUGH_ASR)
        and has_video
        and (codec_info is None or has_audio_stream(codec_info))
    )
    # An audio file uploaded to be joined is decoded and re-encoded by the
    # merge job anyway, so converting it here would only delay the upload
    # response (minutes for a long recording). Video parts still have their
    # audio extracted, which is a fast stream copy and keeps a large video
    # from being stored whole until the join.
    skip_conversion_for_join = bool(join) and codec_info is not None and not has_video
    chunking_will_handle_large_audio = (
        chunking_service is not None and not should_enforce_size_limit
    )
    # Only the extracted audio of a video has to fit the regular limit.
    extracted_audio_limit_mb = (
        regular_limit_mb
        if (enforce_upload_limits and effective_audio_only and is_likely_video_by_ext
            and not chunking_will_handle_large_audio)
        else None
    )
    # A file ffprobe could read, with an audio track, is converted after
    # the upload is answered, by the convert job (#543). The request still
    # refuses at once what it can: a file ffprobe could not read goes
    # through the conversion here, which refuses it with
    # audio_decode_failed, and so does a video without audio. So does a
    # video that only passes the size limit once its audio is extracted,
    # and parts of a join, which the merge job converts. Without convert
    # workers (CONVERT_QUEUE_WORKERS=0) every file is converted here.
    can_defer_conversion = (
        CONVERT_WORKERS > 0
        and not join
        and codec_info is not None
        and has_audio_stream(codec_info)
        and not (extracted_audio_limit_mb and original_file_size > extracted_audio_limit_mb * 1024 * 1024)
    )
    conversion_deferred = False
    convert_in_request = False
    if keep_video_for_this_upload:
        _logger().info(f"Video {'passthrough' if _self.VIDEO_PASSTHROUGH_ASR else 'retention'}: keeping original video, skipping conversion")
    elif skip_conversion_for_join:
        _logger().info(f"Join part {loggable_path(log_path or original_filename)}: skipping conversion, the merge re-encodes it")
    elif can_defer_conversion:
        conversion_deferred = True
        _logger().info(f"Upload {loggable_path(log_path or original_filename)}: converting after the upload is answered")
    else:
        convert_in_request = True
    return ConversionDecision(
        keep_video_for_this_upload=keep_video_for_this_upload,
        skip_conversion_for_join=skip_conversion_for_join,
        chunking_will_handle_large_audio=chunking_will_handle_large_audio,
        extracted_audio_limit_mb=extracted_audio_limit_mb,
        can_defer_conversion=can_defer_conversion,
        conversion_deferred=conversion_deferred,
        convert_in_request=convert_in_request,
    )


class ConvertedUpload(NamedTuple):
    """The file :func:`convert_upload_in_request` left, or the error answer."""
    filepath: Optional[str]
    error_response: Optional[IngestionOutcome]


def convert_upload_in_request(filepath, *, original_filename, codec_info,
                              needs_chunking_for_processing, connector_specs,
                              keep_start=None, keep_end=None):
    """Convert the staged upload before the request is answered.

    Returns the path of the file left (the same path when nothing needed
    converting). When FFmpeg is missing, times out or
    cannot decode the file, the staging copy is removed and error_response
    holds the answer (500, 500 or 400) for the caller to return.
    """
    # The active connector decides, not the deprecated USE_ASR_ENDPOINT flag (#754).
    from src.services.transcription.registry import asr_endpoint_in_use

    # Use shared conversion utility - handles ALL conversion needs (codec conversion + compression)
    try:
        result = convert_if_needed(
            filepath,
            original_filename=original_filename,
            codec_info=codec_info,
            needs_chunking=needs_chunking_for_processing,
            is_asr_endpoint=asr_endpoint_in_use(),
            delete_original=True,
            connector_specs=connector_specs,  # Pass connector specs for codec restrictions
            keep_start=keep_start,
            keep_end=keep_end,
        )
        filepath = result.output_path

        # Log what happened
        if result.was_converted:
            _logger().info(f"File converted: {result.original_codec} -> {result.final_codec}")
        if result.was_compressed:
            _logger().info(f"File compressed: {result.size_change_label}")

    except FFmpegNotFoundError as e:
        _logger().error(f"FFmpeg not found: {e}")
        _discard_staging(filepath)
        return ConvertedUpload(None, IngestionOutcome(status=500, body=api_error('audio_converter_missing'), kind='error'))
    except FFmpegTimeoutError as e:
        # A timeout is the server's limit, not proof the file is bad.
        _logger().error(f"FFmpeg conversion timed out for {loggable_path(filepath)}: {loggable_error(e, filepath)}")
        _discard_staging(filepath)
        return ConvertedUpload(None, IngestionOutcome(status=500, body={'error': translate('server.apiError.audio_conversion_timeout'),
                                               'code': 'audio_conversion_timeout'}, kind='error'))
    except FFmpegError as e:
        # The probe is allowed to fail, so a payload that is not audio
        # at all is first refused here, as the client's error.
        _logger().error(f"FFmpeg conversion failed for {loggable_path(filepath)}: {loggable_error(e, filepath)}")
        _discard_staging(filepath)
        return ConvertedUpload(None, IngestionOutcome(status=400, body=api_error('audio_decode_failed'), kind='error'))

    return ConvertedUpload(filepath, None)


def check_extracted_audio_size(*, filepath, final_file_size, extracted_audio_limit_mb,
                               conversion_deferred, regular_limit_mb):
    """Refuse a video whose extracted audio is over the regular limit.

    Removes the staging copy and returns the 413 answer, or None when the
    file fits (or the convert job checks it later).
    """
    # Post-extraction size guard. When the upload exceeded the regular
    # max_file_size_mb under the "audio-only video" exception, the
    # stored file (after audio extraction) must still fit the regular
    # limit. If it does not, the user picked a video whose audio track
    # alone is enormous AND chunking is off; reject the upload,
    # clean up, and let the user know. When chunking is on the
    # large extracted audio is fine — the chunking pipeline will
    # split it for the ASR call. extracted_audio_limit_mb is None when
    # the upload limits are not enforced (watched files); a deferred
    # conversion is checked by the convert job, after the extraction.
    if (
        extracted_audio_limit_mb
        and not conversion_deferred
        and final_file_size > extracted_audio_limit_mb * 1024 * 1024
    ):
        _discard_staging(filepath)
        _logger().warning(
            f"Audio-only extraction left {final_file_size/1024/1024:.1f}MB of audio, "
            f"which exceeds regular limit {regular_limit_mb}MB and chunking is off. "
            f"Rejecting upload."
        )
        return IngestionOutcome(status=413, body={
            **api_error('extracted_audio_too_large',
                        size=format_number(final_file_size / 1024 / 1024),
                        limit=format_number(regular_limit_mb)),
            'max_size_mb': float(regular_limit_mb),
            'extracted_audio_mb': round(final_file_size / 1024 / 1024, 1),
            'audio_only_mode': True,
            'chunking_enabled': False,
        }, kind='error')
    return None


class TagFolderSelection(NamedTuple):
    """The tags and folder :func:`select_tags_and_folder` accepted for one upload."""
    selected_tags: list
    selected_folder: Optional[Folder]


def select_tags_and_folder(*, form, owner):
    """Read the upload's tags and folder from the form, keeping those owner may use.

    A tag or folder is accepted when it is owner's own or a group's of which
    owner is a member. tag_ids[0], tag_ids[1], ... are read in order up to
    the first missing index, and a repeated id is kept once, at its first
    place (#601); tag_id is read only when none was accepted.
    """
    # Get selected tags if provided (multiple tags support)
    selected_tags = []
    seen_tag_ids = set()
    tag_index = 0
    while True:
        tag_id_key = f'tag_ids[{tag_index}]'
        tag_id = form.get(tag_id_key)
        if not tag_id:
            break

        # Check if tag belongs to user OR is a group tag where user is a member
        tag = Tag.query.filter_by(id=tag_id).first()
        if tag and tag.id not in seen_tag_ids:
            # The owner's personal tag or a tag of the owner's group
            # (src/services/tag_apply.py)
            if not tag_use_error(owner.id, tag):
                selected_tags.append(tag)
                seen_tag_ids.add(tag.id)
        tag_index += 1

    # For backward compatibility with single tag uploads
    if not selected_tags:
        single_tag_id = form.get('tag_id')
        if single_tag_id:
            # Check if tag belongs to user OR is a group tag where user is a member
            tag = Tag.query.filter_by(id=single_tag_id).first()
            if tag and not tag_use_error(owner.id, tag):
                selected_tags.append(tag)

    # Get folder_id if provided
    selected_folder = None
    folder_id = form.get('folder_id')
    if folder_id:
        folder = Folder.query.filter_by(id=folder_id).first()
        # The rule of every move into a folder, for the owner's own recording
        from src.services.folder_assign import placement_error
        if folder and not placement_error(owner.id, folder, owner, 'folder_access_denied'):
            selected_folder = folder
    return TagFolderSelection(selected_tags, selected_folder)


def _stored_file_name(original_filename, filepath):
    """The name the storage key is built from: the upload's name with the
    extension of the file actually stored.

    A conversion in the request (WebM to MP3, audio extracted from a video)
    changes the file but not original_filename; the key kept the old
    extension, and every transcription converted the MP3 again (#587). The
    convert job already stores the converted extension. A staged path
    without an extension (secure_filename can drop it) keeps the upload's.
    """
    stored_ext = os.path.splitext(filepath or '')[1]
    name = original_filename or 'recording'
    stem, ext = os.path.splitext(name)
    if stored_ext and stored_ext.lower() != ext.lower():
        return (stem or 'recording') + stored_ext
    return name


class StoredRecording(NamedTuple):
    """The recording :func:`store_recording` committed, or the quota refusal."""
    recording: Optional[Recording]
    error_response: Optional[IngestionOutcome]


def store_recording(*, owner, storage, filepath, now, recorded_in_app, original_filename,
                    user_title, final_file_size, meeting_date, mime_type, audio_duration_seconds,
                    notes, selected_folder, selected_tags, processing_source, file_hash,
                    prompt_variables, effective_audio_only, prepare,
                    upload_trim_start=None, upload_trim_end=None, existing_recording=None):
    """Create the recording, store the staged file and commit both.

    Unless the upload was recorded in this browser, the owner's quota is
    reserved first; a refusal rolls back, removes the staging copy and is
    returned in error_response. The recording is flushed, then prepare runs,
    then the file moves to storage (the staging copy is gone after that) and
    the tags and folder shares are added before the one commit. An
    IntegrityError from the commit propagates to the caller's handler
    (:func:`handle_unique_conflict`).

    ``existing_recording`` fills a placeholder row instead of creating one.
    A deferred ingest (a sliced upload answered before its file is read)
    needs a recording id in the response, so it creates the row up front and
    this step fills it in with exactly the fields a single-shot upload would
    have written. Duplicate detection, the quota reservation, tags, folder
    shares and the commit are the same either way.
    """
    from src.services.storage_quota import StorageQuotaExceeded

    # The early check in ingest ran before the conversion, which another
    # upload can overlap. Count again, with the quota held until the
    # commit below, the bytes that will be stored (#509).
    if not recorded_in_app:
        from src.services.storage_quota import reserve_room
        try:
            reserve_room(owner, final_file_size)
        except StorageQuotaExceeded as quota_error:
            db.session.rollback()
            _logger().info(f"Upload refused for user {owner.id}: {quota_error}")
            _discard_staging(filepath)
            return StoredRecording(None, IngestionOutcome(
                status=507, body=quota_error.to_dict(), kind='storage_quota_exceeded'))

    # PENDING until enqueue_ingestion_jobs queues its first job.
    fields = dict(
        status='PENDING',
        original_filename=original_filename,
        title=user_title,
        file_size=final_file_size,
        meeting_date=meeting_date,
        mime_type=mime_type,
        audio_duration_seconds=audio_duration_seconds,
        notes=notes,
        file_hash=file_hash,
        upload_trim_start=upload_trim_start,
        upload_trim_end=upload_trim_end,
        prompt_variables=prompt_variables,
        # Per-upload override: record the effective audio-only flag so
        # the processing task knows whether to drop the video stream
        # regardless of the server's VIDEO_RETENTION setting. True when
        # the user explicitly toggled it or when VIDEO_RETENTION is off.
        keep_audio_only=effective_audio_only,
    )
    if existing_recording is None:
        recording = new_recording(owner.id, source=processing_source, **fields)
    else:
        # A deferred sliced upload fills the placeholder its request created
        # with new_recording; the title rule is the factory's.
        recording = existing_recording
        fill_recording(recording, **{k: v for k, v in fields.items() if k != 'status'})
    if selected_folder:
        # The folder and its shares (#515)
        from src.services.folder_assign import assign_folder
        assign_folder(recording, selected_folder)
    db.session.flush()  # Assign recording.id without committing transaction yet
    if prepare is not None:
        prepare(recording)

    storage_key = storage.build_recording_key(_stored_file_name(original_filename, filepath),
                                              recording.id, now=now)
    stored_object = storage.upload_local_file(
        filepath,
        storage_key,
        content_type=mime_type,
        delete_source=True,
    )
    # Intentionally do not reuse `filepath` after upload: with delete_source=True
    # the staging file may already be gone (notably on S3 backend). Workers should
    # always read from recording.audio_path via the storage facade.
    recording.audio_path = stored_object.locator
    # The one line that has the staging label, the id and the stored label (#620).
    _logger().info(f"Stored upload {loggable_path(filepath)} of recording {recording.id} "
                            f"as {loggable_locator(stored_object.locator)}")

    try:
        # Add tags to recording if selected (preserve order). The recording
        # is not completed yet: a group tag shares it when processing
        # completes (src/tasks/processing.py).
        attach_tags(recording, selected_tags, by_owner=True)

        db.session.commit()
    except Exception:
        # The caller rolls the recording back, so the stored file would
        # belong to no row (#601). It is removed while this transaction
        # still holds the id, before a later upload can receive it.
        try:
            storage.delete(stored_object.locator)
        except Exception as cleanup_error:
            _logger().warning(
                f"Could not remove stored file {loggable_locator(stored_object.locator)} of a failed upload: "
                f"{loggable_error(cleanup_error, stored_object.locator)}")
        raise

    if selected_tags:
        # Tags are named by id at INFO, by name at DEBUG.
        tag_ids = ', '.join(str(tag.id) for tag in selected_tags)
        _logger().info(f"Added {len(selected_tags)} tags to recording {recording.id}: tag ids {tag_ids}")
        _logger().debug(f"Tags added to recording {recording.id}: {', '.join(tag.name for tag in selected_tags)}")

    _logger().info(f"Initial recording record created with ID: {recording.id}")
    return StoredRecording(recording, None)


def handle_unique_conflict(error, *, filepath, on_conflict):
    """Answer an upload whose rows hit a unique index (#476).

    Called from the caller's ``except IntegrityError`` block: rolls back,
    removes the staging copy, then returns on_conflict()'s response, or the
    500 unexpected_error_upload answer when there is none.
    """
    # Another upload committed the same unique key first (#476): keep
    # nothing of this one and let the caller answer with that recording.
    db.session.rollback()
    _discard_staging(filepath)
    replay = on_conflict() if on_conflict is not None else None
    if replay is not None:
        _logger().info("Upload lost a race on a unique key; answering with the earlier recording")
        return IngestionOutcome.from_response(replay, kind='idempotent_replay')
    _logger().error(f"Error during file upload: {loggable_error(error)}", exc_info=True)
    return IngestionOutcome(status=500, body=api_error('unexpected_error_upload'), kind='error')


def build_ingestion_response(recording, *, owner, duplicate_warning, reuse_duplicate,
                             success_status):
    """The success answer for a stored recording: its dict, the duplicate warning, the replay flag."""
    response_data = recording.to_dict(viewer_user=owner)
    if duplicate_warning:
        response_data['duplicate_warning'] = duplicate_warning
    if reuse_duplicate:
        response_data['idempotent_replay'] = False
    return IngestionOutcome(status=success_status, body=response_data, kind='created')


def _probe_job_params(codec_info, duration, mp3_duration_is_estimated, probe_stat):
    """Upload-probe facts a job's params can carry, JSON-safe or absent.

    Only facts that exist are included: a job that finds none (a row queued
    before these keys existed, or an upload whose probe failed) probes the
    file itself, exactly as jobs always have. The codec mapping is copied to
    a plain dict: attributes of the probe result object (its raw payload and
    warning log) do not survive JSON serialization, so the MP3-duration fact
    travels as its own key.
    """
    if codec_info is None or probe_stat is None:
        return {}
    params = {
        'codec_info': dict(codec_info),
        'probe_size': probe_stat[0],
        'probe_mtime_ns': probe_stat[1],
    }
    if duration is not None:
        params['duration'] = duration
    if mp3_duration_is_estimated is not None:
        params['mp3_duration_is_estimated'] = bool(mp3_duration_is_estimated)
    return params


def enqueue_ingestion_jobs(recording, *, owner, resolved_params, conversion_deferred,
                           extracted_audio_limit_mb, trim_params=None, retain_video=False,
                           codec_info=None, duration=None, mp3_duration_is_estimated=None,
                           probe_stat=None):
    """Queue the committed recording's first job and emit its recording.created event.

    A deferred conversion queues the convert job, which carries the
    transcribe params and extracted_audio_limit_mb and queues the
    transcription itself; otherwise the transcribe job is queued. A real cut
    adds trim_start and/or trim_end; a kept video with a real cut sets
    retain_video, and that job cuts the stored video to the kept span instead
    of extracting audio. Returns nothing.
    """
    # --- Queue transcription job ---
    # Params were already resolved (incl. admin model validation) in ingest.
    job_params = resolved_params

    # enqueue() works in a session of its own. The recording was committed,
    # but reading it again opened a new transaction that would hold one
    # pool connection for the rest of the request while enqueue() takes a
    # second; with many uploads in one process the pool ran out (D564).
    # Ending that read-only transaction here gives the connection back. The
    # loaded objects are kept as they are, so the response reports what it
    # did before and reading them does not open a transaction again.
    recording_id, owner_id = recording.id, owner.id
    from src.database import db
    session = db.session()
    expire_on_commit = session.expire_on_commit
    session.expire_on_commit = False
    try:
        session.commit()
    finally:
        session.expire_on_commit = expire_on_commit

    if conversion_deferred:
        # The convert job queues the transcription with these params.
        # trim_params is set only for a real cut. The job encodes that
        # span; the whole file carries no trim.
        convert_params = {'transcribe': job_params, 'extracted_audio_limit_mb': extracted_audio_limit_mb}
        if trim_params:
            convert_params.update(trim_params)
        if retain_video:
            convert_params['retain_video'] = True
        convert_params.update(_probe_job_params(
            codec_info, duration, mp3_duration_is_estimated, probe_stat))
        job_queue.enqueue(
            user_id=owner_id,
            recording_id=recording_id,
            job_type='convert',
            params=convert_params,
            is_new_upload=True
        )
        _logger().info(f"Conversion job queued for recording ID: {recording_id}")
    else:
        from src.utils.log_filters import loggable_params
        _logger().info(f"Queueing transcription for recording {recording_id} with params: {loggable_params(job_params)}")
        _logger().debug(f"Transcription params in full for recording {recording_id}: {job_params}")
        # A copy: job_params aliases the caller's resolved params.
        transcribe_params = dict(job_params)
        transcribe_params.update(_probe_job_params(
            codec_info, duration, mp3_duration_is_estimated, probe_stat))
        job_queue.enqueue(
            user_id=owner_id,
            recording_id=recording_id,
            job_type='transcribe',
            params=transcribe_params,
            is_new_upload=True
        )
        _logger().info(f"Transcription job queued for recording ID: {recording_id}")

    # Webhook event (#275). Fan-out happens off-request via the
    # dispatcher; this call only enqueues a delivery row per matching
    # subscription, so it is cheap and safe inside the request path.
    announce_created(recording)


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
        kind = 'join_replay' if recording is not None else 'join_pending'
        return IngestionOutcome(status=success_status, body=response_data, kind=kind)

    recording = create_joined_recording(
        owner, parts, title=title, notes=notes, folder=folder, tags=tags,
        prompt_variables=prompt_variables, transcribe_params=transcribe_params,
        source=processing_source)
    _logger().info(f"Joined {count} uploaded files into recording {recording.id}")
    from src.services.recording_create import announce_created
    announce_created(recording)
    response_data = recording.to_dict(viewer_user=owner)
    response_data['joined_parts'] = count
    if duplicate_warning:
        response_data['duplicate_warning'] = duplicate_warning
    return IngestionOutcome(status=success_status, body=response_data, kind='join_complete')


def ingest(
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
    """Run an upload through every step above; ``ingest_uploaded_recording`` is its facade.

    Takes the facade's arguments and returns its answer (see its docstring).
    ``replay_duplicates=False`` stores the file whatever replay_duplicate_uploads
    says: a file dropped in the watch folder has no way to ask for a copy,
    and the audio of a meeting bot fills the recording the bot already has.
    ``existing_recording`` fills that placeholder row instead of creating
    one, and ``recorded_in_app`` carries the quota exemption decided by the
    request that answered before the ingest. The outer error handling stays
    here, around every step: a RequestEntityTooLarge is answered with the
    limit that fired, an IntegrityError by :func:`handle_unique_conflict`,
    and any other error with the 500 unexpected_error_upload answer, each
    after removing the staging copy in ``filepath``.
    """
    filepath = None
    client_upload_id = upload_claim = None
    try:
        from src.services.recording_source import coerce_source
        file = coerce_source(uploaded_file=uploaded_file, source=source)
        if file is None:
            return IngestionOutcome(status=400, body=api_error('no_file_provided'), kind='error')
        if not original_filename:
            original_filename = file.filename
        if not original_filename:
            return IngestionOutcome(status=400, body=api_error('no_file_selected'), kind='error')

        # Joining several files into one recording (upload dialog). A retry
        # of a part whose group was already joined gets that recording.
        from src.services.upload_join import parse_join_fields, joined_recording, JoinError
        try:
            join = parse_join_fields(form)
        except JoinError as e:
            return IngestionOutcome(status=400, body={'error': str(e)}, kind='error')
        if join:
            already = joined_recording(owner.id, join[0])
            if already is not None:
                response_data = already.to_dict(viewer_user=owner)
                response_data['idempotent_replay'] = True
                return IngestionOutcome(status=success_status, body=response_data, kind='idempotent_replay')
            if existing_recording is not None:
                # A join part has no recording of its own until the group is
                # complete, so it cannot fill a placeholder created up front.
                # The sliced-upload endpoint keeps join parts on its
                # synchronous path for this reason.
                raise ValueError('a join part cannot fill an existing recording')

        # A retry of an upload whose answer was lost gets the recording the
        # first request stored (#626): nothing is staged, stored or queued.
        # A retry sent while the first request still works on the file
        # waits a moment for that recording; only one request holds the
        # claim and stores the upload.
        from src.services.upload_cancel import claim_upload, client_upload_id_from
        client_upload_id = None if join else client_upload_id_from(form)
        if client_upload_id:
            outcome, value = claim_upload(owner.id, client_upload_id)
            if outcome == 'replay':
                _logger().info(f"Upload replay for user {owner.id}: recording {value.id}")
                response_data = value.to_dict(viewer_user=owner)
                response_data['idempotent_replay'] = True
                return IngestionOutcome(status=success_status, body=response_data, kind='idempotent_replay')
            if outcome == 'canceled':
                return IngestionOutcome(status=409, body=api_error('upload_canceled'), kind='error')
            if outcome == 'in_progress':
                _logger().info(f"Upload of user {owner.id} is still stored by another request")
                return IngestionOutcome(status=409, body=api_error('upload_in_progress'), kind='error')
            upload_claim = (owner.id, value)

        safe_filename = shorten_filename(secure_filename(original_filename))
        storage = _storage_service()
        staging_dir = storage.get_staging_dir()
        filepath = os.path.join(
            staging_dir,
            f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex}_{safe_filename}",
        )

        size_policy = resolve_size_policy(
            file=file,
            form=form,
            original_filename=original_filename,
            enforce_upload_limits=enforce_upload_limits,
        )
        keep_audio_only_flag = size_policy.keep_audio_only_flag
        effective_audio_only = size_policy.effective_audio_only
        is_likely_video_by_ext = size_policy.is_likely_video_by_ext
        original_file_size = size_policy.original_file_size
        regular_limit_mb = size_policy.regular_limit_mb
        effective_limit_mb = size_policy.effective_limit_mb
        connector_specs = size_policy.connector_specs
        should_enforce_size_limit = size_policy.should_enforce_size_limit
        enforce_size_policy(size_policy, enforce_upload_limits=enforce_upload_limits)

        # Storage quota (#413). A recording made in this browser was checked
        # when it started and is not refused at the end, so it is never lost.
        # Only a signed-in browser can say so, never an API token, and only
        # with the recorder session opened at the start, which this upload
        # uses up. Without one the upload gets the normal check. A
        # deferred ingest receives the answer the request already worked out,
        # because outside that request the token check and the session use
        # cannot be repeated as they were.
        if recorded_in_app is None:
            recorded_in_app = upload_recorded_in_app(owner, form)
        if not recorded_in_app:
            from src.services.storage_quota import check_room, StorageQuotaExceeded
            try:
                check_room(owner, original_file_size)
            except StorageQuotaExceeded as quota_error:
                _logger().info(f"Upload refused for user {owner.id}: {quota_error}")
                return IngestionOutcome(
                    status=507, body=quota_error.to_dict(), kind='storage_quota_exceeded')

        # Stage the bytes and compute their SHA-256 in the same pass, before
        # any conversion/compression or probe repair can change them. Lossy
        # re-encoding (e.g. FLAC to MP3) produces different bytes each run, so
        # hashing after conversion would miss duplicates (#340).
        save_and_hash = getattr(file, 'save_and_hash', None)
        if callable(save_and_hash):
            received_hash = save_and_hash(filepath)
        else:
            file.save(filepath)
            received_hash = hash_received_file(filepath)
        _logger().info(f"File saved to {loggable_path(filepath)} for user {owner.id}")
        _logger().debug(f"File saved to {filepath} (original filename {original_filename!r})")

        # The browser aborted this upload and said so (POST /upload/cancel)
        # while the body was still arriving: nothing is probed or converted.
        from src.services.upload_cancel import is_canceled, register_recording
        if client_upload_id and is_canceled(owner.id, client_upload_id):
            _logger().info(f"Upload of user {owner.id} was canceled; the file is discarded")
            _discard_staging(filepath)
            return IngestionOutcome(status=409, body=api_error('upload_canceled'), kind='error')

        # An empty part has nothing to decode: refuse it before the probe and
        # the conversion (#482). The size before a probe repair is also what
        # the chunking check sees: a repaired WebM is smaller than the upload.
        staged_file_size = os.path.getsize(filepath)
        if staged_file_size == 0:
            _logger().info(f"Upload refused for user {owner.id}: the file is empty")
            _discard_staging(filepath)
            return IngestionOutcome(status=400, body=api_error('empty_file'), kind='error')

        # The upload was hashed as it was staged, before the probe below can
        # repair a malformed WebM in place (#340). The duplicate lookup itself
        # waits for the kept span, which needs the probe.

        upload_probe = probe_upload(filepath=filepath, original_filename=original_filename)
        codec_info = upload_probe.codec_info
        probed_filepath = filepath
        probe_error = upload_probe.probe_error
        has_video = upload_probe.has_video
        # Fingerprint of the probed file. A job handed the probe facts below
        # re-checks it against the file it opens before reusing them, so a
        # file replaced or rewritten since this probe is probed again there.
        probe_stat = file_probe_stat(filepath) if codec_info is not None else None

        # --- Convert files only when chunking is needed ---

        # Check if chunking will be needed for this file (uses connector-aware
        # logic). The probe above already read the duration; only when it could
        # not give one (an unfixed or duration-less container, or a failed
        # probe) does the check measure the file itself. A repaired WebM was
        # unreadable to it before, so its duration stays unknown.
        known_chunk_duration = _DURATION_NOT_PROBED
        if codec_info is not None:
            if getattr(codec_info, 'repaired', False):
                known_chunk_duration = None
            elif codec_info.get('duration') is not None:
                known_chunk_duration = codec_info.get('duration')
        chunking_kwargs = {'file_size': staged_file_size}
        if known_chunk_duration is not _DURATION_NOT_PROBED:
            chunking_kwargs['known_duration'] = known_chunk_duration
        needs_chunking_for_processing = bool(
            chunking_service and
            chunking_service.needs_chunking(
                filepath, _use_asr_endpoint(), connector_specs, **chunking_kwargs)
        )

        size_recheck = recheck_size_after_probe(
            codec_info=codec_info,
            has_video=has_video,
            original_filename=original_filename,
            is_likely_video_by_ext=is_likely_video_by_ext,
            effective_limit_mb=effective_limit_mb,
            regular_limit_mb=regular_limit_mb,
            should_enforce_size_limit=should_enforce_size_limit,
            original_file_size=original_file_size,
        )
        is_likely_video_by_ext = size_recheck.is_likely_video_by_ext
        effective_limit_mb = size_recheck.effective_limit_mb
        if size_recheck.too_large:
            raise RequestEntityTooLarge()

        has_video = has_video_after_failed_probe(
            codec_info=codec_info,
            probe_error=probe_error,
            has_video=has_video,
            original_filename=original_filename,
        )
        # Resolve the range for every upload, including a join part. The part
        # is still cut only in the merge encode, not by this request's convert.
        try:
            trim_params = resolve_upload_trim(form, filepath, codec_info)
        except UploadTrimError as trim_error:
            _discard_staging(filepath)
            filepath = None
            return IngestionOutcome(status=400, body=api_error(trim_error.code), kind='error')
        # The kept span is the resolved one: a different span is a different
        # recording, and a range that still covers the whole file matches an
        # upload that named no range.
        duplicate = lookup_duplicate(
            owner=owner,
            filepath=filepath,
            form=form,
            processing_source=processing_source,
            original_filename=original_filename,
            reuse_duplicate=reuse_duplicate,
            trim_start=(trim_params or {}).get('trim_start'),
            trim_end=(trim_params or {}).get('trim_end'),
            file_hash=received_hash,
        )
        file_hash = duplicate.file_hash
        duplicate_warning = duplicate.duplicate_warning

        if duplicate.existing and reuse_duplicate:
            return IngestionOutcome.from_response(handle_duplicate_replay(
                duplicate.existing,
                owner=owner,
                filepath=filepath,
                file_hash=file_hash,
                success_status=success_status,
            ))
        # With replay_duplicate_uploads on, an upload of a file the owner
        # already has is answered with that recording. Off (the default) it
        # is stored again with duplicate_warning, and allow_duplicate is
        # accepted and changes nothing.
        allow_duplicate = str(form.get('allow_duplicate') or '').strip().lower() == 'true'
        if (duplicate.existing and replay_duplicates and not join and not allow_duplicate
                and _self.REPLAY_DUPLICATE_UPLOADS):
            replayed = find_replayable_duplicate(
                owner=owner,
                file_hash=file_hash,
                trim_start=(trim_params or {}).get('trim_start'),
                trim_end=(trim_params or {}).get('trim_end'),
                form=form,
                storage=storage,
                effective_audio_only=effective_audio_only,
            )
            if replayed is not None:
                # An API upload with an idempotency key keeps its keyed replay
                # answer (200) when the earlier recording of the same bytes
                # holds this key.
                if on_conflict is not None:
                    # The earlier recording may have been loaded while its
                    # upload was still in flight (status PENDING, job not yet
                    # queued). Expire it so the keyed replay, like the
                    # post-conflict rollback replay, answers with its
                    # current state.
                    db.session.expire(replayed)
                    keyed_replay = on_conflict()
                    if keyed_replay is not None:
                        _discard_staging(filepath)
                        return IngestionOutcome.from_response(keyed_replay, kind='idempotent_replay')
                return IngestionOutcome.from_response(handle_duplicate_replay(
                    replayed,
                    owner=owner,
                    filepath=filepath,
                    file_hash=file_hash,
                    success_status=success_status,
                    duplicate_form=form,
                ))
        conversion = decide_conversion(
            codec_info=codec_info,
            has_video=has_video,
            keep_audio_only_flag=keep_audio_only_flag,
            join=join,
            original_filename=original_filename,
            should_enforce_size_limit=should_enforce_size_limit,
            enforce_upload_limits=enforce_upload_limits,
            effective_audio_only=effective_audio_only,
            is_likely_video_by_ext=is_likely_video_by_ext,
            regular_limit_mb=regular_limit_mb,
            original_file_size=original_file_size,
            log_path=filepath,
        )
        keep_video_for_this_upload = conversion.keep_video_for_this_upload
        extracted_audio_limit_mb = conversion.extracted_audio_limit_mb
        conversion_deferred = conversion.conversion_deferred
        # A retained video stays a video. A real cut keeps that shorter file
        # for playback and for transcription. With convert workers the cut
        # runs after this response, the same way an audio cut does. With
        # none, it runs here so the file is not left whole.
        # The same holds for a video passed through to the ASR service
        # (VIDEO_PASSTHROUGH_ASR): it is cut as a video, so the service hears
        # only the kept span.
        retain_video = bool(keep_video_for_this_upload and trim_params and not join)
        if retain_video and CONVERT_WORKERS <= 0:
            from src.services.recording_trim import TrimError, cut_upload_span
            try:
                cut_path = cut_upload_span(
                    filepath,
                    trim_params.get('trim_start'),
                    trim_params.get('trim_end'),
                )
            except FFmpegNotFoundError as e:
                _logger().error(f"FFmpeg not found: {e}")
                _discard_staging(filepath)
                filepath = None
                return IngestionOutcome(status=500, body=api_error('audio_converter_missing'), kind='error')
            except FFmpegTimeoutError as e:
                _logger().error(
                    f"FFmpeg conversion timed out for {loggable_path(filepath)}: {loggable_error(e, filepath)}")
                _discard_staging(filepath)
                filepath = None
                return IngestionOutcome(status=500, body={'error': translate('server.apiError.audio_conversion_timeout'),
                                'code': 'audio_conversion_timeout'}, kind='error')
            except (FFmpegError, TrimError) as e:
                _logger().error(
                    f"FFmpeg conversion failed for {loggable_path(filepath)}: {loggable_error(e, filepath)}")
                _discard_staging(filepath)
                filepath = None
                return IngestionOutcome(status=400, body=api_error('audio_decode_failed'), kind='error')
            if cut_path != filepath:
                try:
                    os.remove(filepath)
                except OSError:
                    pass
                filepath = cut_path
        elif retain_video:
            conversion_deferred = True
        if conversion.convert_in_request:
            converted = convert_upload_in_request(
                filepath,
                original_filename=original_filename,
                codec_info=codec_info,
                needs_chunking_for_processing=needs_chunking_for_processing,
                connector_specs=connector_specs,
                # A join part is cut in the merge encode, not before it.
                keep_start=None if join else (trim_params or {}).get('trim_start'),
                keep_end=None if join else (trim_params or {}).get('trim_end'),
            )
            if converted.error_response is not None:
                return IngestionOutcome.from_response(converted.error_response)
            filepath = converted.filepath

        # A deferred conversion that would leave the stored bytes unchanged
        # goes straight to transcription. A retained video cut keeps its job.
        if conversion_deferred and not retain_video:
            from src.services.transcription.registry import asr_endpoint_in_use
            from src.services.upload_conversion import conversion_settings
            # The probe that describes the file also answered the MP3 header
            # warning; reuse it instead of probing the same file again for it.
            mp3_estimated = (mp3_duration_is_estimated_from_probe(codec_info)
                             if filepath == probed_filepath else None)
            gate = dict(
                codec_info=codec_info,
                is_asr_endpoint=asr_endpoint_in_use(),
                keep_start=(trim_params or {}).get('trim_start'),
                keep_end=(trim_params or {}).get('trim_end'),
                # The staging name can lack the extension the stored file
                # keeps (secure_filename drops a name without ASCII letters),
                # and the convert job reads the stored one.
                stored_extension=os.path.splitext(_stored_file_name(original_filename, filepath))[1],
                mp3_estimated=mp3_estimated,
            )
            needs_convert_job = needs_conversion_for_upload(
                filepath, needs_chunking=needs_chunking_for_processing,
                connector_specs=connector_specs, **gate)
            if not needs_convert_job:
                # This request read the default model's connector; the
                # convert job reads the environment's. The job is skipped
                # only when it would leave the file unchanged under both.
                job_specs, job_chunking = conversion_settings(filepath)
                if job_specs != connector_specs or job_chunking != needs_chunking_for_processing:
                    needs_convert_job = needs_conversion_for_upload(
                        filepath, needs_chunking=job_chunking, connector_specs=job_specs, **gate)
            if not needs_convert_job:
                _logger().info(
                    f"Upload {loggable_path(filepath)} needs no conversion; queueing transcription directly")
                conversion_deferred = False

        # Get final file size (of original or converted file)
        final_file_size = os.path.getsize(filepath)

        extracted_audio_response = check_extracted_audio_size(
            filepath=filepath,
            final_file_size=final_file_size,
            extracted_audio_limit_mb=extracted_audio_limit_mb,
            conversion_deferred=conversion_deferred,
            regular_limit_mb=regular_limit_mb,
        )
        if extracted_audio_response is not None:
            return IngestionOutcome.from_response(extracted_audio_response)

        # (file_hash and duplicate_warning already computed above, before conversion)

        # The MIME type of the final file comes from its contents, through
        # the probe-driven resolver the processing task and the stitch use
        # (#759). The extension is the uploader's choice: an MP3 named .flac
        # is audio/mpeg, an audio-only MP4 audio/mp4, and an audio file named
        # .html is not text/html (#438). The extension counts only when the
        # probe fails. A retained video stays a video. The upload probe
        # describes the file only while no cut or conversion replaced it.
        mime_probe = codec_info if filepath == probed_filepath else None
        mime_type = stored_media_mime(filepath, codec_info=mime_probe,
                                      has_video=True if keep_video_for_this_upload else None)

        _logger().info(f"Final MIME type: {mime_type} for file {loggable_path(filepath)}")

        # Cache media duration while the upload is still available locally.
        # This avoids later S3 materialization just to serialize API responses.
        audio_duration_seconds = None
        try:
            # Reuse the upload probe while the file is still the probed one.
            duration_codec_info = codec_info if filepath == probed_filepath else None
            detected_duration = get_duration(filepath, timeout=30, codec_info=duration_codec_info)
            if detected_duration is not None and detected_duration > 0:
                audio_duration_seconds = float(detected_duration)
        except Exception as e:
            _logger().warning(f"Could not determine duration for upload {loggable_path(filepath)}: {loggable_error(e, filepath)}")
        probed_duration = audio_duration_seconds
        # A deferred cut still has the whole file here. Store the span the
        # player will have, so a video does not show its full length and
        # then jump when the convert job replaces the file. A cut that
        # already ran in this request is probed above and left as it is.
        if conversion_deferred and trim_params and audio_duration_seconds:
            audio_duration_seconds = kept_duration(
                audio_duration_seconds,
                trim_params.get('trim_start'),
                trim_params.get('trim_end'),
            )

        # Get notes from the form
        notes = form.get('notes')

        # Get optional user-provided title and meeting_date
        user_title = form.get('title')
        user_meeting_date = form.get('meeting_date')

        # Get file's lastModified timestamp from client (milliseconds since epoch)
        file_last_modified = form.get('file_last_modified')
        # Client timezone offset (JS getTimezoneOffset(): minutes to add to
        # local time to reach UTC). Used to convert filename wall-clock dates
        # to the naive-UTC storage convention.
        client_tz_offset = form.get('client_tz_offset')
        # The browser's IANA zone (#412): saved for an uploader in 'auto' mode so
        # the title of this very recording already uses it. Only for the
        # uploader's own recordings, never for an owner uploaded on behalf of.
        client_timezone = form.get('client_timezone')
        # A deferred ingest runs in a job, without the request that carried
        # this form, so there is no current user to compare against.
        from flask import has_request_context
        if (client_timezone and has_request_context()
                and current_user.is_authenticated and owner.id == current_user.id):
            from src.utils.timezones import record_browser_timezone
            if record_browser_timezone(owner, client_timezone):
                db.session.commit()

        selection = select_tags_and_folder(form=form, owner=owner)
        selected_tags = selection.selected_tags
        selected_folder = selection.selected_folder

        # Get ASR advanced options if provided
        language = form.get('language', '')
        min_speakers = form.get('min_speakers') or None
        max_speakers = form.get('max_speakers') or None
        hotwords = form.get('hotwords', '').strip() or None
        initial_prompt = form.get('initial_prompt', '').strip() or None
        transcription_model = form.get('transcription_model', '').strip() or None

        # Per-recording prompt-template variables (read_prompt_variables).
        prompt_variables = read_prompt_variables(form)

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

        # Resolve the full transcribe param set through the shared chain used by
        # every ingestion path: per-request form value > tag > folder > env >
        # account default (see resolve_transcription_params). Folder defaults
        # fill any gaps a tag left open (rather than being ignored when a tag is
        # present), and an empty language falls through the chain rather than
        # forcing auto-detect. The resolver also applies the admin-curated model
        # validation/default, so no separate _resolve_transcription_model call is
        # needed below.
        resolved_params = resolve_transcription_params(
            overrides={
                'language': language,
                'min_speakers': min_speakers,
                'max_speakers': max_speakers,
                'hotwords': hotwords,
                'initial_prompt': initial_prompt,
                'transcription_model': transcription_model,
            },
            tags=selected_tags,
            folder=selected_folder,
            owner=owner,
        )

        # Create initial database entry
        now = datetime.utcnow()

        # Determine meeting_date: prefer user-provided, then client lastModified, then file metadata, then current time
        meeting_date = None

        # First try the user-provided meeting_date, read as on every path
        # (src/utils/dates.py). The API v1 upload refuses a value that is
        # not a date before this point; here it falls through to the
        # file's dates.
        try:
            meeting_date = parse_meeting_date(user_meeting_date)
            if meeting_date:
                _logger().info(f"Using user-provided meeting_date: {meeting_date}")
        except MeetingDateError as e:
            _logger().warning(f"Could not parse user meeting_date '{user_meeting_date}': {e}")

        # Then try parsing a date from the filename when the user opted in
        # (#342). The pattern is explicit user intent, so it outranks the
        # automatic sources (lastModified / embedded metadata) below.
        if not meeting_date and owner.parse_filename_dates and original_filename:
            from src.utils.filename_dates import parse_filename_date
            tz_offset = None
            if client_tz_offset is not None:
                try:
                    tz_offset = int(client_tz_offset)
                except (TypeError, ValueError):
                    tz_offset = None
            meeting_date = parse_filename_date(
                original_filename,
                pattern_key=owner.filename_date_pattern or 'auto',
                custom_regex=owner.filename_date_regex,
                tz_offset_minutes=tz_offset,
                tz_name=form.get('client_timezone'),
            )
            if meeting_date:
                _logger().info(f"Using filename-parsed meeting_date: {meeting_date}")

        # Then try client-provided file lastModified (most reliable for uploads)
        if not meeting_date and file_last_modified:
            try:
                # JavaScript lastModified is in milliseconds since epoch; convert
                # to naive UTC (the storage convention) rather than server-local
                # so the viewer's browser renders the file's original local time
                # regardless of the server's timezone
                timestamp_ms = int(file_last_modified)
                meeting_date = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
                _logger().info(f"Using client file lastModified: {meeting_date}")
            except (ValueError, TypeError, OSError) as e:
                _logger().warning(f"Could not parse file_last_modified '{file_last_modified}': {e}")

        # Fall back to file metadata (creation_time, date tags, etc.)
        if not meeting_date:
            raw_probe = getattr(codec_info, 'probe_data', None)
            if filepath == probed_filepath and isinstance(raw_probe, dict):
                meeting_date = to_utc_naive(creation_date_from_probe(
                    raw_probe, filename=filepath, use_file_mtime=False))
            else:
                meeting_date = to_utc_naive(get_creation_date(filepath, use_file_mtime=False))
            if meeting_date:
                _logger().info(f"Using file metadata creation date: {meeting_date}")

        # Final fallback to current time
        if not meeting_date:
            meeting_date = now
            _logger().debug("No file date available, using current time")

        if join:
            return IngestionOutcome.from_response(_ingest_join_part(
                owner, join, filepath, storage, now,
                original_filename=original_filename, file_size=final_file_size,
                mime_type=mime_type, duration=audio_duration_seconds, meeting_date=meeting_date,
                title=user_title, notes=notes, folder=selected_folder, tags=selected_tags,
                prompt_variables=prompt_variables, transcribe_params=resolved_params,
                processing_source=processing_source,
                duplicate_warning=duplicate_warning, success_status=success_status,
                trim_start=(trim_params or {}).get('trim_start'),
                trim_end=(trim_params or {}).get('trim_end'),
            ))

        # The file about to be stored is still the probed one only when
        # nothing in this request replaced or rewrote it (a conversion, a
        # cut, an in-place remux). Only then do its probe facts travel to
        # the first job.
        stored_is_probed = (
            codec_info is not None and filepath == probed_filepath
            and probe_stat_matches(probe_stat, filepath))

        stored = store_recording(
            owner=owner,
            storage=storage,
            filepath=filepath,
            now=now,
            recorded_in_app=recorded_in_app,
            original_filename=original_filename,
            user_title=user_title,
            final_file_size=final_file_size,
            meeting_date=meeting_date,
            mime_type=mime_type,
            audio_duration_seconds=audio_duration_seconds,
            notes=notes,
            selected_folder=selected_folder,
            selected_tags=selected_tags,
            processing_source=processing_source,
            file_hash=file_hash,
            prompt_variables=prompt_variables,
            effective_audio_only=effective_audio_only,
            prepare=prepare,
            upload_trim_start=(trim_params or {}).get('trim_start'),
            upload_trim_end=(trim_params or {}).get('trim_end'),
            existing_recording=existing_recording,
        )
        if stored.error_response is not None:
            return IngestionOutcome.from_response(stored.error_response)
        recording = stored.recording
        # A trimmed recording has other times than its live text.
        if not trim_params:
            from src.services.live_transcript import attach
            try:
                if attach(recording, form.get('live_text_id'), form.get('live_text_ms')):
                    db.session.commit()
            except Exception as live_error:
                # The recording is stored and is transcribed in full.
                db.session.rollback()
                _logger().warning(f"Live text not used for recording {recording.id}: {describe_error(live_error)}")

        # A cancel that arrived while the file was converted and stored: the
        # recording goes before a job is queued or a webhook is sent.
        if client_upload_id and register_recording(owner.id, client_upload_id, recording):
            from src.services.upload_cancel import discard_unannounced_recording
            discard_unannounced_recording(recording, storage)
            return IngestionOutcome(status=409, body=api_error('upload_canceled'), kind='error')

        enqueue_ingestion_jobs(
            recording,
            owner=owner,
            resolved_params=resolved_params,
            conversion_deferred=conversion_deferred,
            extracted_audio_limit_mb=extracted_audio_limit_mb,
            trim_params=trim_params,
            retain_video=retain_video and conversion_deferred,
            codec_info=codec_info if stored_is_probed else None,
            duration=probed_duration if stored_is_probed else None,
            mp3_duration_is_estimated=(
                mp3_duration_is_estimated_from_probe(codec_info) if stored_is_probed else None),
            probe_stat=probe_stat if stored_is_probed else None,
        )

        return IngestionOutcome.from_response(build_ingestion_response(
            recording,
            owner=owner,
            duplicate_warning=duplicate_warning,
            reuse_duplicate=reuse_duplicate,
            success_status=success_status,
        ))

    except RequestEntityTooLarge:
        _discard_staging(filepath)
        # Report the effective limit that fired (regular vs audio-only)
        # so the frontend can show the right message. effective_limit_mb
        # is set at the top of the function before the size check.
        try:
            limit_mb = float(effective_limit_mb)
        except (NameError, TypeError, ValueError):
            limit_mb = float(_flask_config()['MAX_CONTENT_LENGTH']) / (1024 * 1024)
        audio_only_mode = False
        try:
            audio_only_mode = bool(effective_audio_only) and bool(is_likely_video_by_ext)
        except NameError:
            pass
        _logger().warning(
            f"Upload failed: File too large (>{limit_mb}MB, audio_only={audio_only_mode})"
        )
        return IngestionOutcome(status=413, body={
            **api_error('file_too_large_max', maxSize=format_number(limit_mb)),
            'max_size_mb': limit_mb,
            'effective_limit_mb': limit_mb,
            'audio_only_mode': audio_only_mode,
        }, kind='error')
    except IntegrityError as e:
        return IngestionOutcome.from_response(
            handle_unique_conflict(e, filepath=filepath, on_conflict=on_conflict))
    except Exception as e:
        db.session.rollback()
        _discard_staging(filepath)
        _logger().error(f"Error during file upload: {loggable_error(e, filepath)}", exc_info=True)
        return IngestionOutcome(status=500, body=api_error('unexpected_error_upload'), kind='error')
    finally:
        # register_recording let the claim go with the recording; a request
        # that ended without one (refused, failed or a duplicate reused)
        # lets it go here, so a retry of this upload may go ahead at once.
        if upload_claim is not None:
            from src.services.upload_cancel import release_claim
            release_claim(upload_claim[0], client_upload_id, upload_claim[1])


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils import system_settings
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'VIDEO_RETENTION', 'VIDEO_PASSTHROUGH_ASR',
                                       'DISABLE_BROWSER_RECORDING', 'REPLAY_DUPLICATE_UPLOADS')
