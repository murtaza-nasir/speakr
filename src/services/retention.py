"""
Recording retention and auto-deletion services.
"""

from datetime import datetime, timedelta
from flask import current_app

from src.database import db
from src.models import Recording
from src.models.recording_status import SETTLED_STATUSES
from src.services.recording_list import deferred_long_columns
from src.services.storage import get_storage_service
from src.utils.localization import api_error
from src.utils.log_filters import loggable_locator




def _applied_by_owner(recording, association):
    """Whether the recording's owner put this tag on it; None when unknown.

    A personal tag is private to the user who made it, and anyone who can
    view a recording may attach their own (#589), so it is the owner's only
    when the owner made it. A group tag from before applied_by_owner was
    recorded is unknown when someone else may have put it on
    (src/init_db.py, _settle_group_tag_origin).
    """
    tag = association.tag
    if tag is None or recording.user_id is None:
        return False
    if tag.group_id is None and tag.user_id != recording.user_id:
        return False
    if association.applied_by_owner is not None:
        return bool(association.applied_by_owner)
    return True if tag.group_id is None else None


def retention_tags(recording):
    """The recording's tags whose retention period applies to it: those its
    owner put on it. A tag that someone else put on never has its recording
    deleted, nor changes how long it is kept."""
    return [assoc.tag for assoc in recording.tag_associations if _applied_by_owner(recording, assoc)]


def _tags_of_unknown_origin(recording):
    """The recording's group tags of which nobody can tell who put them on.
    A deletion cannot be undone, so they may keep a recording for longer and
    never have it deleted earlier."""
    return [assoc.tag for assoc in recording.tag_associations if _applied_by_owner(recording, assoc) is None
            and assoc.tag is not None]


def protecting_tags(recording):
    """The recording's tags that protect it from deletion, if their settings
    say so: retention_tags, and the group tags nobody can tell the origin of,
    since a deletion cannot be undone."""
    return [assoc.tag for assoc in recording.tag_associations
            if _applied_by_owner(recording, assoc) is not False]


def _protects(source):
    """Whether the settings of a tag or folder protect from deletion: the
    flag, or retention_days == -1."""
    return source is not None and bool(source.protect_from_deletion or source.retention_days == -1)


def tag_decides_retention(recording, tag):
    """Whether taking tag off recording could change how long it is kept."""
    if _protects(tag):
        return tag in protecting_tags(recording)
    days = tag.retention_days or 0
    if days > 0 and tag in _tags_of_unknown_origin(recording):
        return 0 < _self.GLOBAL_RETENTION_DAYS < days
    return bool(days) and tag in retention_tags(recording)


def folder_change_decides_retention(old, new):
    """Whether a move from folder old to folder new (None: no folder) starts
    or ends the deletion protection a folder gives."""
    return _protects(old) != _protects(new)


def retention_state(source):
    """(protected, days) of a tag or folder, taken before a change of its settings.

    The period of a folder is stored but not applied, so it is left out."""
    from src.models import Tag
    protected = bool(source.protect_from_deletion or source.retention_days == -1)
    days = source.retention_days if isinstance(source, Tag) and (source.retention_days or 0) > 0 else None
    return protected, days


def retention_scope_refusal(source, previous_state=(False, None)):
    """The 403 for an API token without the delete scope when a tag or folder
    now lets recordings be deleted that it did not before, else None.

    That is a retention period that is new or shorter, or the end of
    protection. Without previous_state, source is new. The caller rolls back.
    """
    was_protected, old_days = previous_state
    protected, days = retention_state(source)
    if protected:
        return None
    shorter = days is not None and (old_days is None or days < old_days)
    # Without a period of its own, the global one applies
    ended = days is None and old_days is not None and 0 < _self.GLOBAL_RETENTION_DAYS < old_days
    if not (was_protected or shorter or ended):
        return None
    from src.services.recording_access import KEEPING, scope_refusal
    return scope_refusal(KEEPING)


def is_recording_exempt_from_deletion(recording):
    """
    Check if a recording is exempt from auto-deletion.

    Args:
        recording: Recording object to check

    Returns:
        Boolean indicating if the recording should be kept
    """
    # Manual exemption flag
    if recording.deletion_exempt:
        return True

    # A folder that protects its recordings, also while folders are off: a
    # deletion cannot be undone (folder_assign.protecting_folder). The folder's
    # retention_days other than -1 is stored but not applied.
    from src.services.folder_assign import protecting_folder
    folder = protecting_folder(recording)
    if _protects(folder):
        return True

    # Check if any of the recording's tags protect it from deletion
    return any(_protects(tag) for tag in protecting_tags(recording))



def get_retention_days_for_recording(recording):
    """
    Get the effective retention period for a recording.
    Multi-tier system: tag retention (shortest) → global retention

    Tags with retention_days set override the global retention policy.
    If multiple tags have retention_days, the SHORTEST period is used (most conservative).
    Note: retention_days == -1 indicates infinite retention (protected), which is handled separately.

    Args:
        recording: Recording object

    Returns:
        Integer days for retention period, or None if no retention applies
    """
    # Collect all tag-level retention periods
    # Skip -1 (infinite retention/protected) as that's handled in is_recording_exempt_from_deletion
    tag_retention_periods = []
    for tag in retention_tags(recording):
        if tag.retention_days and tag.retention_days > 0:
            tag_retention_periods.append(tag.retention_days)

    # If any tags have retention periods, use the shortest one (most conservative)
    if tag_retention_periods:
        return min(tag_retention_periods)

    # Fall back to global retention, or the longer period of a tag of unknown origin
    if _self.GLOBAL_RETENTION_DAYS > 0:
        unknown = [tag.retention_days for tag in _tags_of_unknown_origin(recording) if (tag.retention_days or 0) > 0]
        return max(_self.GLOBAL_RETENTION_DAYS, min(unknown, default=0))

    return None



def keeping_state(recording):
    """(kept, days): whether the recording is exempt from auto-deletion, and
    the retention period that applies to it (None: none)."""
    return is_recording_exempt_from_deletion(recording), get_retention_days_for_recording(recording)


def is_kept_less(recording, before):
    """Whether the recording is now deleted earlier than its keeping_state
    before said: it is no longer exempt, or its period is new or shorter."""
    was_kept, old_days = before
    db.session.flush()
    db.session.expire(recording)
    kept, days = keeping_state(recording)
    if kept:
        return False
    return was_kept or (days is not None and (old_days is None or days < old_days))


def keep_as_before(states):
    """Exempt each recording that is now kept less than its state in states
    ({recording: keeping_state}) says; no commit.

    For a tag or folder that goes for a reason the recording's owner did not
    choose, such as the deletion of a group or an account: a deletion cannot
    be undone, and the owner may turn the exemption off.
    """
    for recording, before in states.items():
        if is_kept_less(recording, before):
            recording.deletion_exempt = True
    db.session.flush()


def source_recordings(tags, folders):
    """The recordings that carry one of the tags or sit in one of the folders."""
    recordings = {rt.recording for tag in tags for rt in tag.recording_associations if rt.recording is not None}
    recordings.update(recording for folder in folders for recording in folder.recordings)
    return recordings


def states_of_others(source, user):
    """{recording: keeping_state} of the recordings of others than user that
    carry the tag, or sit in the folder, source.

    Taken before user changes or deletes source, and given to keep_as_before
    after it: the owners of these recordings did not make the change, so none
    of them is deleted earlier because of it. User's own recordings follow
    the change.
    """
    from src.models import Tag
    from src.services.recording_access import KEEPING, can
    held = source_recordings([source], []) if isinstance(source, Tag) else source_recordings([], [source])
    return {recording: keeping_state(recording) for recording in held if not can(user, recording, KEEPING)}


class DeleteScopeWatch:
    """Whether a request of an API token without the delete scope makes a
    recording be deleted earlier, by a tag or a folder.

    note(recording) before its tags or folder change; refusal() after the
    changes and before the commit gives the 403, or None. The caller rolls
    back on a refusal. Sessions and tokens with the scope always pass.
    """

    def __init__(self):
        from src.services.recording_access import KEEPING, scope_refusal
        self._answer = scope_refusal(KEEPING)
        self._states = {}

    def note(self, recording):
        if self._answer is not None and recording not in self._states:
            self._states[recording] = keeping_state(recording)

    def refusal(self):
        if any(is_kept_less(recording, before) for recording, before in self._states.items()):
            return self._answer
        return None


def _in_batches(query, recording_ids, size=100):
    """The recordings of query with these ids, read `size` at a time."""
    for start in range(0, len(recording_ids), size):
        yield from query.filter(Recording.id.in_(recording_ids[start:start + size])).all()


def process_auto_deletion():
    """
    Process auto-deletion of recordings based on retention policies.
    This can be called by a scheduled job or admin endpoint.

    Supports per-recording retention via tag-level retention_days overrides.
    Tags with retention_days set take precedence over global retention.

    Returns:
        Dictionary with deletion statistics
    """
    if not _self.ENABLE_AUTO_DELETION:
        return api_error('auto_deletion_disabled')

    # Check if any retention policy exists (global or tag-level)
    has_global_retention = _self.GLOBAL_RETENTION_DAYS > 0
    # We'll check for tag-level retention on a per-recording basis

    if not has_global_retention:
        # Still check recordings in case they have tag-level retention
        current_app.logger.info("No global retention configured, checking for tag-level retention policies")

    stats = {
        'checked': 0,
        'deleted_audio_only': 0,
        'deleted_full': 0,
        'exempted': 0,
        'skipped_no_retention': 0,
        'errors': 0
    }

    try:
        # Get settled recordings to check (COMPLETED and FAILED — never QUEUED
        # or PROCESSING, so an in-flight backlog can't be swept mid-work)
        # In audio_only mode: Skip recordings where audio was already deleted
        # In full_recording mode: Include all (to catch audio-only deletions for full cleanup)
        settled = Recording.query.filter(Recording.status.in_(SETTLED_STATUSES))
        if _self.DELETION_MODE == 'audio_only':
            settled = settled.filter(Recording.audio_deleted_at.is_(None))  # Skip already-deleted audio

        recording_ids = [rid for (rid,) in settled.with_entities(Recording.id).order_by(Recording.id)]
        stats['checked'] = len(recording_ids)
        current_time = datetime.utcnow()

        for recording in _in_batches(settled.options(*deferred_long_columns()), recording_ids):
            try:
                # Check if exempt from deletion entirely
                if is_recording_exempt_from_deletion(recording):
                    stats['exempted'] += 1
                    continue

                # Get the effective retention period for this specific recording
                retention_days = get_retention_days_for_recording(recording)

                if not retention_days:
                    # No retention policy applies to this recording
                    stats['skipped_no_retention'] += 1
                    continue

                # Calculate the cutoff date for this specific recording
                cutoff_date = current_time - timedelta(days=retention_days)

                # Check if recording is past its retention period
                if recording.created_at >= cutoff_date:
                    # Recording is still within retention period
                    continue

                # Recording is past retention period - process deletion

                # Determine deletion mode
                if _self.DELETION_MODE == 'audio_only':
                    # Delete only the audio file, keep transcription
                    current_app.logger.info(f"Recording {recording.id} is past retention ({retention_days} days), removing audio")
                    if remove_recording_audio(recording, reason='retention'):
                        stats['deleted_audio_only'] += 1

                else:  # full_recording mode
                    # Check if this is completing a previous audio_only deletion
                    if recording.audio_deleted_at:
                        current_app.logger.info(f"Recording {recording.id} has deleted audio (mode changed), completing full deletion")
                    else:
                        current_app.logger.info(f"Recording {recording.id} is past retention ({retention_days} days), deleting fully")

                    from src.services.recording_deletion import delete_recording_completely
                    deleted_id = recording.id
                    delete_recording_completely(recording, storage=get_storage_service(), strict_media=True,
                                                reason='retention')
                    stats['deleted_full'] += 1
                    current_app.logger.info(f"Auto-deleted full recording ID: {deleted_id}")

            except Exception as e:
                stats['errors'] += 1
                current_app.logger.error(f"Error auto-deleting recording {recording.id}: {e}")
                db.session.rollback()

        # After processing recording deletions, clean up orphaned speaker profiles
        try:
            from src.services.speaker_cleanup import cleanup_orphaned_speakers
            speaker_stats = cleanup_orphaned_speakers()
            stats['speakers_deleted'] = speaker_stats['speakers_deleted']
            stats['embeddings_cleaned'] = speaker_stats['embeddings_removed']
            stats['speakers_evaluated'] = speaker_stats['speakers_evaluated']
            current_app.logger.info(
                f"Speaker cleanup completed: {speaker_stats['speakers_deleted']} speakers deleted, "
                f"{speaker_stats['embeddings_removed']} embedding references removed"
            )
        except Exception as e:
            current_app.logger.error(f"Error during speaker cleanup: {e}", exc_info=True)
            stats['speaker_cleanup_error'] = str(e)

        current_app.logger.info(f"Auto-deletion completed: {stats}")
        return stats

    except Exception as e:
        current_app.logger.error(f"Error during auto-deletion process: {e}", exc_info=True)
        return {'error': str(e)}

# --- API client setup for OpenRouter ---
# Use environment variables from .env


def remove_recording_audio(recording, reason='user'):
    """Delete a recording's media file and keep everything else.

    The transcript, summary, notes, tags and shares stay; the recording shows
    as "Audio removed" and can no longer be played or reprocessed. Used by
    audio-only retention and by the manual "Delete audio" action.

    Returns True when a stored file was deleted, False when there was none
    (the recording is marked either way). Commits.
    """
    storage = get_storage_service()
    deleted = False
    if recording.audio_path and storage.exists(recording.audio_path):
        storage.delete(recording.audio_path, missing_ok=True)
        current_app.logger.info(f"Removed audio file for recording {recording.id}: {loggable_locator(recording.audio_path)}")
        deleted = True
    from src.services.waveform_peaks import remove_peaks
    remove_peaks(current_app.config.get('UPLOAD_FOLDER') or '', recording.id)
    if not recording.audio_deleted_at:
        recording.audio_deleted_at = datetime.utcnow()
    from src.services import audit
    audit.record_in_tx('recording.audio.deleted', recording=recording, details={'reason': reason})
    db.session.commit()
    return deleted


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_AUTO_DELETION',
    'GLOBAL_RETENTION_DAYS',
    'DELETION_MODE',
)
