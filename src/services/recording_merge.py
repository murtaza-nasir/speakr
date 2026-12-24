"""
Merge multiple recordings into a single new recording.

Use case (issue #323): a call drops or a meeting freezes, leaving the user with
two (or more) separate recordings of what was really one session. Merging
concatenates the source audio, in the order the user chooses, into one new
recording that is then run through the standard processing pipeline
(transcription + diarization + summarization). The result is a single coherent
transcript and summary instead of several partial ones.

Design notes:
- We merge at the AUDIO level and re-process, rather than stitching transcripts.
  Re-transcribing costs time/API, but it is the only way to get continuous
  speaker diarization and one unified summary. Transcript-level stitching cannot
  reconcile speaker identities across independently-diarized files.
- Two phases, mirroring the recording-session ``stitch`` flow:
    1. ``create_merge_recording`` runs IN the request. It validates cheaply
       (ownership, audio present, stable status, count), creates a placeholder
       recording in PROCESSING, and enqueues a ``merge`` job. It does NO ffmpeg,
       so the request returns immediately even for hours-long sources.
    2. ``run_merge_job`` runs in a background worker. It does the heavy ffmpeg
       concat, uploads the result via the storage facade, sets ``audio_path``,
       optionally deletes the originals, then enqueues the ``transcribe`` job.
  This keeps a long re-encode off the request path (a synchronous concat would
  exceed reverse-proxy timeouts on multi-hour meetings).
- The concat uses ffmpeg's concat FILTER (not the demuxer), decoding and
  re-encoding each input. Every input is first normalized to a common sample
  rate / channel layout via ``aformat`` so the filter accepts heterogeneous
  sources (different codecs, sample rates, mono vs stereo). Only the first audio
  stream of each input is used, so video streams are ignored and the merged
  output is audio-only (which is what the transcription pipeline consumes).
"""

import os
from contextlib import ExitStack
from datetime import datetime

from flask import current_app

from src.services.recording_access import MERGE, can, may_delete_recordings
from src.database import db
from src.services.recording_deletion import delete_recording_completely
from src.models import Recording
from src.models.recording_status import TRANSCRIPTION_ENDED_STATUSES
from src.services.tag_apply import attach_tags, tag_apply_error
from src.services.job_queue import job_queue
from src.services.storage.service import get_storage_service
from src.utils.files import safe_unlink
from src.utils.ffmpeg_utils import _run_ffmpeg_command, FFmpegError
from src.utils.media_input import MEDIA_INPUT

# Normalization target for the concat filter. 44.1 kHz stereo is a safe,
# widely-supported baseline; the ASR downsamples as needed downstream.
_TARGET_SAMPLE_RATE = '44100'
_TARGET_CHANNEL_LAYOUT = 'stereo'
_MERGED_BITRATE = '192k'
# The re-encoded merged audio runs at _MERGED_BITRATE, so its size is bounded
# by the total duration at that bit rate (plus container overhead), however
# low-bitrate the sources were.
_MERGED_BYTES_PER_SECOND = 192_000 // 8
_MERGED_OVERHEAD_BYTES = 64 * 1024

# Statuses whose audio file is guaranteed stable (not being written/converted by
# the pipeline). A source mid-transcription may have its audio_path swapped when
# video is extracted to audio, so PENDING/PROCESSING sources are rejected.
_STABLE_STATUSES = TRANSCRIPTION_ENDED_STATUSES

# Distinguishes "caller did not choose a notes source" (default to the first
# source, for API back-compat) from "explicitly keep no notes" (None).
_UNSET = object()

# Upper bound on the sources of one merge, matching MAX_JOIN_PARTS for joined
# uploads: an unbounded list would build an unbounded concat filter and query.
MAX_MERGE_SOURCES = 20


class MergeError(Exception):
    """Raised when a merge cannot be performed. The message is user-safe."""


class MergeScopeError(MergeError):
    """The merged recording would be shared, and the API token of the request
    lacks the share scope. response is the 403 answer."""

    def __init__(self, response):
        super().__init__("This token does not have the 'share' scope")
        self.response = response


def _union_participants(recordings):
    """Union the comma-separated participants of all sources, de-duplicated
    case-insensitively and order-preserving. Participants are additive across a
    merge, so none should be lost. Returns a comma-separated string or None."""
    from src.utils.speaker_labels import is_generic_speaker_label
    seen = set()
    out = []
    for rec in recordings:
        if not rec.participants:
            continue
        for name in (p.strip() for p in rec.participants.split(',')):
            key = name.lower()
            if name and key not in seen and not is_generic_speaker_label(name):
                seen.add(key)
                out.append(name)
    from src.utils.speaker_labels import join_participants
    return join_participants(out) or None


def _build_concat_filter(num_inputs: int) -> str:
    """Build an ffmpeg -filter_complex string that normalizes then concatenates
    the first audio stream of each input."""
    normalize = []
    labels = []
    for i in range(num_inputs):
        normalize.append(
            f"[{i}:a:0]aformat=sample_rates={_TARGET_SAMPLE_RATE}:"
            f"channel_layouts={_TARGET_CHANNEL_LAYOUT}[a{i}]"
        )
        labels.append(f"[a{i}]")
    return (
        ";".join(normalize)
        + ";"
        + "".join(labels)
        + f"concat=n={num_inputs}:v=0:a=1[out]"
    )


def _concat_audio(input_paths: list, output_path: str, spans=None) -> None:
    """Concatenate local audio files into output_path (AAC/.m4a).

    ``spans`` is an optional list of ``(start, end)`` whole seconds, one per
    input. A missing end keeps through the real end of that input. Video
    inputs contribute only their audio, which this encode already takes.
    """
    cmd = ['ffmpeg', '-y']
    for index, path in enumerate(input_paths):
        start = end = None
        if spans and index < len(spans) and spans[index]:
            start, end = spans[index]
        if start:
            cmd += ['-ss', str(int(start))]
        if end is not None:
            cmd += ['-to', str(int(end))]
        cmd += [*MEDIA_INPUT, '-i', path]
    cmd += [
        '-filter_complex', _build_concat_filter(len(input_paths)),
        '-map', '[out]',
        '-c:a', 'aac',
        '-b:a', _MERGED_BITRATE,
        # Put the moov atom first. Without this, MP4 output cannot be decoded
        # from a non-seekable pipe — the WhisperX ASR webservice pipes uploads
        # to ffmpeg stdin and silently decodes 0 samples, which surfaces as a
        # pyannote "(channel, time) torch Tensor" 500 (#372).
        '-movflags', '+faststart',
        output_path,
    ]
    _run_ffmpeg_command(cmd, f"merge concat of {len(input_paths)} recordings")


def _validate_sources(user, recording_ids, storage, require_settled=True, settled_exempt_ids=None):
    """Validate the requested sources and return them in caller order.

    ``require_settled`` gates the settled-status check
    (``TRANSCRIPTION_ENDED_STATUSES``): a source mid-processing could still
    have its audio_path mutated by video->audio extraction, so
    user-initiated merges keep it on. Trusted internal callers that just
    produced the audio themselves may pass ``require_settled=False`` to skip
    it for every source, or ``settled_exempt_ids`` to skip it only for the
    listed recordings (the recording-session stitch exempts only its
    just-produced clip; pre-existing sources are still validated). The
    ownership and audio-existence checks always apply.

    Raises MergeError on any problem. Returns the list of Recording rows.
    """
    exempt_ids = set(settled_exempt_ids or ())
    if not recording_ids or len(recording_ids) < 2:
        raise MergeError("Select at least two recordings to merge.")
    if len(recording_ids) > MAX_MERGE_SOURCES:
        raise MergeError(f"Select at most {MAX_MERGE_SOURCES} recordings to merge.")

    # Preserve caller order while rejecting duplicates.
    seen = set()
    ordered_ids = []
    for rid in recording_ids:
        if rid in seen:
            raise MergeError("A recording cannot be merged with itself.")
        seen.add(rid)
        ordered_ids.append(rid)

    recordings = []
    for rid in ordered_ids:
        rec = db.session.get(Recording, rid)
        # Only the owner of each source may merge it.
        if not rec or not can(user, rec, MERGE):
            raise MergeError("One or more recordings were not found.")
        if require_settled and rec.id not in exempt_ids and rec.status not in _STABLE_STATUSES:
            raise MergeError(
                f"\"{rec.title or 'A recording'}\" is still processing. "
                "Wait for it to finish before merging."
            )
        if not rec.audio_path or not storage.exists(rec.audio_path):
            raise MergeError(
                f"Audio for \"{rec.title or 'a recording'}\" is unavailable "
                "(it may have been auto-deleted)."
            )
        recordings.append(rec)
    return recordings


def _counted_source_bytes(recordings):
    """Bytes the sources' audio counts against the quota today: none for a
    source whose audio was already removed."""
    return sum(rec.file_size or 0 for rec in recordings if rec.audio_deleted_at is None)


def merged_audio_estimate(recordings):
    """Upper-bound estimate of the merged audio size.

    The merge re-encodes at 192 kbps, so with every duration known the bound
    is the total duration at that bit rate (plus container overhead); the
    sources' own sizes also bound it from below as a fallback when a duration
    is missing.
    """
    estimate = _counted_source_bytes(recordings)
    durations = []
    for rec in recordings:
        try:
            durations.append(float(rec.audio_duration_seconds))
        except (TypeError, ValueError):
            durations = None
            break
    if durations:
        bound = int(sum(durations) * _MERGED_BYTES_PER_SECOND * 1.02) + _MERGED_OVERHEAD_BYTES
        estimate = max(estimate, bound)
    return estimate


def merge_quota_net_bytes(recordings, delete_originals=False, remove_original_audio=False):
    """Bytes a merge adds to the owner's storage quota.

    Keeping the sources adds the whole merged file. Deleting the sources (or
    removing their audio) frees their counted audio, so only the growth of
    the estimate over the freed bytes needs room.
    """
    estimate = merged_audio_estimate(recordings)
    if delete_originals or remove_original_audio:
        return max(estimate - _counted_source_bytes(recordings), 0)
    return estimate


def _check_merged_room(recording, sources, merged_size, delete_originals, remove_original_audio):
    """Refuse a merged file that would take its owner over the storage quota.

    Checked on the exact size, on the net growth over the source audio the
    merge is about to free, before anything is stored: on refusal the sources
    keep their audio and no merged file is stored. Upload-join parts have no
    source recordings here; their parts were quota-checked as uploads.
    """
    if not sources:
        return
    freed = _counted_source_bytes(sources) if (delete_originals or remove_original_audio) else 0
    # Any size this row already counts (a retry) needs no new room.
    net = merged_size - freed - (recording.file_size or 0)
    if net <= 0:
        return
    from src.models import User
    user = db.session.get(User, recording.user_id)
    if user is None:
        return
    from src.services.storage_quota import StorageQuotaExceeded, check_room
    try:
        check_room(user, net)
    except StorageQuotaExceeded as quota_error:
        raise MergeError(
            "The merged recording would exceed your storage quota. "
            "Free up space or remove some recordings, then merge again."
        ) from quota_error


def create_merge_recording(user, recording_ids, title=None, delete_originals=False,
                           require_settled=True, notes_source_id=_UNSET, remove_original_audio=False,
                           settled_exempt_ids=None):
    """Validate sources and create a placeholder recording queued for merging.

    Runs in the request (or, from the stitch worker for the
    merge-from-recording flow, with ``settled_exempt_ids`` holding only the
    just-produced clip). Does NO ffmpeg — the heavy concat happens later in
    ``run_merge_job``. Returns the new (QUEUED) Recording.

    Raises:
        MergeError: on validation failure.
    """
    # A merge that deletes its sources or removes their audio may only be
    # queued by a user who may delete recordings. Enforced here as well as at
    # the route, so the trusted stitch path cannot bypass it either.
    if (delete_originals or remove_original_audio) and not may_delete_recordings(user):
        raise MergeError("You do not have permission to delete recordings.")
    storage = get_storage_service()
    recordings = _validate_sources(user, recording_ids, storage, require_settled=require_settled,
                                   settled_exempt_ids=settled_exempt_ids)
    ordered_ids = [r.id for r in recordings]
    if delete_originals:
        _check_file_limit(ordered_ids)

    first = recordings[0]
    # A typed title is kept. A blank title gets the upload placeholder, so the
    # title step names the merged recording like an upload (AI title or naming
    # template); without an LLM its fallback is the "<first title> (merged)"
    # filename, the name merges had before (#412).
    from src.services.recording_create import announce_created, new_recording
    user_title = (title or '').strip()
    merged_name = user_title or f"{first.title or 'Recording'} (merged)"

    now = datetime.utcnow()

    # The "reference" source (chosen via notes_source_id) donates both its notes
    # AND its per-recording prompt variables to the merged recording, so the same
    # summarization context carries into the merged recording's pipeline:
    #   - notes_source_id unset  -> the first source (API back-compat default)
    #   - notes_source_id is None -> no reference (keep no notes / prompt vars)
    #   - notes_source_id == <id> -> that source (its notes + prompt vars)
    if notes_source_id is _UNSET:
        reference = first
    elif notes_source_id is None:
        reference = None
    else:
        reference = next((r for r in recordings if r.id == notes_source_id), first)

    merged_notes = reference.notes if reference else None

    # Prompt variables travel with the unioned tags — their names usually come
    # from tag prompts — so union them across ALL sources (kept regardless of the
    # notes choice). On a key collision the reference source wins, e.g. two
    # recordings on the same default prompt with the same variable set to
    # different values keep the reference recording's value.
    merged_prompt_variables = {}
    for rec in recordings:
        if rec.prompt_variables:
            merged_prompt_variables.update(rec.prompt_variables)
    if reference and reference.prompt_variables:
        merged_prompt_variables.update(reference.prompt_variables)
    merged_prompt_variables = merged_prompt_variables or None

    # Participants are additive across a merge — union them so none are lost.
    merged_participants = _union_participants(recordings)

    # Folder: a recording lives in exactly one folder; keep the first source's.
    # meeting_date: earliest source date so the merged session sorts where the
    # conversation began.
    meeting_dates = [r.meeting_date for r in recordings if r.meeting_date]
    merged_meeting_date = min(meeting_dates) if meeting_dates else now
    # The first source's folder is kept while the owner may still put a
    # recording there (a group folder of a group they left is not). Read
    # before the new row is added, so no query flushes it without its folder.
    from src.services.auto_shares import share_level_on, strictest_limits
    from src.services.folder_assign import assign_folder, effective_folder, folder_assign_error
    first_folder = effective_folder(first)
    if first_folder is not None and folder_assign_error(first, first_folder, user, 'folder_access_denied'):
        first_folder = None
    first_level = share_level_on(first, first_folder) if first_folder is not None else None
    # A person whose access the owner revoked or lowered on one of the sources
    # gets no more on the merged recording
    limits = strictest_limits(recordings)

    # A merge applies the folder and the tags anew, so a token without the
    # share scope may no more share a recording this way than by a tag or a
    # move. Refused before anything is written.
    from flask import has_request_context
    if has_request_context():
        from src.services.folder_assign import folder_share_refusal
        from src.services.tag_apply import share_scope_refusal, tag_use_error
        # A tag the user may not use stays behind (below)
        refusal = folder_share_refusal(first_folder, user.id) or share_scope_refusal(
            [tag for rec in recordings for tag in rec.tags if not tag_use_error(user.id, tag)], owner_id=user.id)
        if refusal is not None:
            raise MergeScopeError(refusal)

    recording = new_recording(
        user.id,
        source='merge',
        original_filename=f"{merged_name}.m4a",
        title=user_title,
        # 'QUEUED' matches what job_queue.enqueue() sets for a transcription-side
        # job; set it here too so the row is consistent even before enqueue.
        status='QUEUED',
        meeting_date=merged_meeting_date,
        mime_type='audio/mp4',
        notes=merged_notes,
        participants=merged_participants,
        prompt_variables=merged_prompt_variables,
        keep_audio_only=True,  # the merge produces audio only (_concat_audio)
    )
    # The folder and its shares (#515)
    assign_folder(recording, first_folder, level=first_level, limits=limits)

    # Tags are additive too: union across all sources so none are lost. The first
    # source's tags come first (in order) so the transcription-param resolver
    # still keys off the first source's primary tag; other sources' tags follow.
    # Only the tags the merging user may put on the merged recording are
    # copied (src/services/tag_apply.py): another user's personal tag on a
    # source, or a tag of a group the user has left, stays behind.
    # attach_tags keeps each once, in this order. Merging does not make a tag
    # that someone else put on a source the owner's: applied_by_owner is
    # copied, True when the owner put the tag on any of the sources. Nor does
    # it share with more people than the tag did on one of the sources.
    applied = {}
    for rec in recordings:
        for association in sorted(rec.tag_associations, key=lambda a: a.order):
            if not tag_apply_error(user, recording, association.tag):
                applied.setdefault(association.tag, []).append(
                    (association.applied_by_owner, share_level_on(rec, association.tag)))
    for tag, given in applied.items():
        origins, levels = zip(*given)
        attach_tags(recording, [tag], by_owner=True if True in origins else None if None in origins else False,
                    level=max(levels))

    from src.services import audit
    # A merge started from a recording is created by the stitch worker, with
    # no request: the actor is the user who started it, never "system".
    actor = {} if has_request_context() else {'actor_kind': 'session', 'actor_user_id': user.id}
    audit.record_in_tx('recording.merged', recording=recording,
                       details={'count': len(ordered_ids)}, **actor)
    db.session.commit()
    announce_created(recording)

    try:
        job_queue.enqueue(
            user_id=user.id,
            recording_id=recording.id,
            job_type='merge',
            params={
                'source_ids': ordered_ids,
                'delete_originals': bool(delete_originals),
                # Keep the sources but remove their audio once the merged file
                # is stored: frees the space, keeps transcripts and notes (#413).
                'remove_original_audio': bool(remove_original_audio) and not delete_originals,
            },
            is_new_upload=True,
        )
    except Exception as e:
        current_app.logger.error(f"Merge enqueue failed for recording {recording.id}: {e}")
        from src.services.recording_outcome import mark_failed
        mark_failed(recording, f"Processing failed: {e}")
        db.session.commit()
        raise MergeError("Could not queue the merge for processing.")

    return recording


def run_merge_job(recording, params):
    """Perform the audio concat for a queued merge, then queue transcription.

    Runs on a background worker (see JobQueue._run_merge). On success the merged
    recording's audio_path/file_size are set and a ``transcribe`` job is queued.
    Raises MergeError on failure so the worker can flip the recording to FAILED.
    """
    source_ids = (params or {}).get('source_ids') or []
    part_ids = (params or {}).get('part_ids') or []
    delete_originals = bool((params or {}).get('delete_originals', False))
    remove_original_audio = bool((params or {}).get('remove_original_audio', False))

    if len(source_ids) < 2 and len(part_ids) < 2:
        raise MergeError("Merge job is missing its source recordings.")

    storage = get_storage_service()

    # Re-fetch and re-validate sources at run time (they may have changed since
    # the request was made). Files joined at upload arrive as UploadJoinParts
    # claimed for this recording, not as recordings.
    sources = []
    parts = []
    if part_ids:
        from src.models.upload_join import UploadJoinPart
        for pid in part_ids:
            part = db.session.get(UploadJoinPart, pid)
            if not part or part.user_id != recording.user_id or part.recording_id != recording.id:
                raise MergeError("An uploaded file to join is no longer available.")
            if not part.audio_path or not storage.exists(part.audio_path):
                raise MergeError("Audio for an uploaded file to join is unavailable.")
            parts.append(part)
    else:
        for rid in source_ids:
            rec = db.session.get(Recording, rid)
            if not rec or not can(recording.user_id, rec, MERGE):
                raise MergeError("A source recording is no longer available.")
            if not rec.audio_path or not storage.exists(rec.audio_path):
                raise MergeError("Audio for a source recording is unavailable.")
            sources.append(rec)
    locators = [p.audio_path for p in parts] or [r.audio_path for r in sources]

    now = datetime.utcnow()
    upload_folder = current_app.config['UPLOAD_FOLDER']
    os.makedirs(upload_folder, exist_ok=True)
    staging_path = os.path.join(
        upload_folder, f"merged_{now.strftime('%Y%m%d%H%M%S')}_{recording.id}.m4a"
    )

    try:
        with ExitStack() as stack:
            local_paths = []
            for locator in locators:
                materialized = stack.enter_context(storage.materialize(locator))
                local_paths.append(materialized.local_path)
            spans = [(p.trim_start, p.trim_end) for p in parts] if parts else None
            _concat_audio(local_paths, staging_path, spans)

        # Guard against a silent success that produced nothing usable. Capture
        # the size now, before upload — upload_local_file(delete_source=True)
        # removes the staging file, so getsize would fail afterwards.
        if not os.path.exists(staging_path):
            raise MergeError("The merged audio came out empty.")
        merged_size = os.path.getsize(staging_path)
        if merged_size == 0:
            raise MergeError("The merged audio came out empty.")
    except FFmpegError as e:
        current_app.logger.error(f"Merge ffmpeg failed for recording {recording.id}: {e}")
        safe_unlink(staging_path)
        raise MergeError("Failed to combine the audio files.")
    except MergeError:
        safe_unlink(staging_path)
        raise
    except Exception as e:
        current_app.logger.error(f"Merge concat failed for recording {recording.id}: {e}")
        safe_unlink(staging_path)
        raise MergeError("Failed to combine the audio files.")

    # Storage quota: the request-time estimate cannot see another merge queued
    # in the meantime, whose placeholder holds no bytes yet, so two concurrent
    # merges could both pass it. Recheck the exact size here, before storing,
    # on the net growth over the source audio the merge is about to free: the
    # merged file is stored before the sources are freed, and a merge that
    # deletes them (or removes their audio) must fit on that net growth just
    # like one that keeps them must fit the whole merged file.
    try:
        _check_merged_room(recording, sources, merged_size, delete_originals, remove_original_audio)
    except MergeError:
        safe_unlink(staging_path)
        raise

    from src.models import User
    from src.services.storage_quota import StorageQuotaExceeded, reserve_room

    # A merge that keeps its sources with their audio is checked once more
    # after the upload, under the quota lock (reserve_room below).
    quota_user = None
    new_bytes = 0
    if sources and not delete_originals and not remove_original_audio and recording.user_id:
        quota_user = db.session.get(User, recording.user_id)
        # Any size this row already counts (a retry) needs no new room.
        new_bytes = max(merged_size - (recording.file_size or 0), 0)

    stored_object = None
    try:
        storage_key = storage.build_recording_key(recording.original_filename, recording.id, now=now)
        stored_object = storage.upload_local_file(
            staging_path,
            storage_key,
            content_type='audio/mp4',
            delete_source=True,
        )
        if quota_user is not None and new_bytes:
            # Definitive recheck under the per-user quota lock, held until the
            # commit that stores file_size, so a concurrent merge that stored
            # its file meanwhile is counted. The upload ran outside the lock.
            reserve_room(quota_user, new_bytes)
        recording.audio_path = stored_object.locator
        recording.file_size = merged_size
        db.session.commit()
    except StorageQuotaExceeded as quota_error:
        db.session.rollback()
        if stored_object is not None:
            try:
                storage.delete(stored_object.locator, missing_ok=True)
            except Exception as cleanup_error:
                current_app.logger.warning(
                    f"Could not remove the merged file over quota for recording {recording.id}: "
                    f"{type(cleanup_error).__name__}")
        safe_unlink(staging_path)
        raise MergeError(
            "The merged recording would exceed your storage quota. "
            "Free up space or remove some recordings, then merge again."
        ) from quota_error
    except Exception as e:
        current_app.logger.error(f"Merge storage upload failed for recording {recording.id}: {e}")
        db.session.rollback()
        safe_unlink(staging_path)
        raise MergeError("Failed to store the merged recording.")

    # Delete originals only after the merged audio is safely stored.
    if parts:
        from src.services.upload_join import release_parts_media
        release_parts_media(parts, storage)
    if delete_originals:
        for rec in sources:
            try:
                _move_attachments(rec, recording)
                delete_recording_completely(rec, storage=storage, audit_reason='merged')
            except Exception as e:
                db.session.rollback()
                current_app.logger.warning(f"Failed to delete source recording {rec.id} after merge: {e}")
    elif remove_original_audio:
        # Same point as deletion: the merged audio is stored, so the sources'
        # audio lives on in it. A source whose removal fails keeps its audio.
        from src.services.retention import remove_recording_audio
        for rec in sources:
            if rec.audio_deleted_at:
                continue
            try:
                remove_recording_audio(rec)
            except Exception as e:
                db.session.rollback()
                current_app.logger.warning(f"Failed to remove the audio of source recording {rec.id} after merge: {e}")

    # Queue transcription with the SAME resolved params a normal upload gets, so
    # the merged file honors all of the owner's tag/folder/account preferences
    # (speaker-count hints, hotwords, initial prompt, transcription model) and
    # therefore diarization + auto speaker labelling behave identically (#323).
    # A join at upload carries the params its upload resolved, which include
    # the dialog's language, speaker count, hotwords and model.
    from src.services.transcription_defaults import resolve_transcription_params
    job_params = (params or {}).get('transcribe_params') or resolve_transcription_params(recording)
    job_queue.enqueue(
        user_id=recording.user_id,
        recording_id=recording.id,
        job_type='transcribe',
        params=job_params,
        is_new_upload=True,
    )


def _check_file_limit(source_ids):
    """Refuse a merge whose merged recording would hold more files than one
    recording may have. Only a merge that deletes its sources moves their
    files (_move_attachments), so only that merge is checked, and before any
    recording or job is created."""
    from src.models import RecordingAttachment
    from src.utils import system_settings
    limit = system_settings.get('max_attachments_per_recording')
    total = RecordingAttachment.query.filter(RecordingAttachment.recording_id.in_(source_ids)).count()
    if limit and total > limit:
        over = total - limit
        raise MergeError(
            f"These recordings have {total} files in total. The limit is {limit} files per recording. "
            f"Remove {over} {'file' if over == 1 else 'files'}, then merge again."
        )


def _move_attachments(source, merged):
    """Give the files of a source that is about to be deleted to the merged
    recording. Only the row's recording changes: the stored object, its size
    and the owner stay, so the storage in use is the same before and after.
    Not committed here: the deletion that follows commits in
    delete_recording_completely, so the move and the deletion land together
    or are rolled back together by the caller on failure.

    Every file moves, whatever folder or group tags the source had: the
    merged recording holds the audio of every source, and its files with it
    (docs/user-guide/transcripts.md, "Removing files")."""
    from src.models import RecordingAttachment
    moved = (RecordingAttachment.query.filter_by(recording_id=source.id)
             .update({'recording_id': merged.id}, synchronize_session=False))
    if moved:
        # Both lists are read again: the deletion must not see the moved rows.
        db.session.expire(source, ['attachments'])
        db.session.expire(merged, ['attachments'])
    return moved
