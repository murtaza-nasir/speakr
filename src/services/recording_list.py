"""Page-scoped lookups for the recording lists (D#483).

Serializing a page one row at a time cost several queries per row: the two
share counts, the duplicate copies, the viewer's inbox/star/archive state,
tag visibility, and the tag and folder recording counts. RecordingListBatch
reads each of them once for the page. Recording.to_list_dict and
Recording.to_dict take it as ``batch``; without one they keep their per-row
queries, which single-row callers still use, so both paths must give the
same payload. tag_dicts and folder_dicts do the same for the tag and folder
lists.
"""

from sqlalchemy import case, func
from sqlalchemy.orm import defer, joinedload, selectinload, with_expression

from src.services.recording_access import is_owner, shares_of
from src.database import db
from src.models import (
    Folder, GroupMembership, InternalShare, Recording, RecordingAttachment, RecordingTag, Share,
    SharedRecordingState, Tag, User,
)
from src.models.recording import copy_span_fields, resolved_span
from src.utils import system_settings

# Long columns the list payload never reads. Nothing on the list path may
# touch them: a deferred column read later costs one query per row.
_LIST_DEFERRED = (
    Recording.transcription, Recording.summary, Recording.transcription_translation,
    Recording.error_message, Recording.speaker_embeddings, Recording.speaker_label_map,
    Recording.prompt_variables, Recording.resolved_hotwords, Recording.resolved_initial_prompt,
    Recording.summary_prompt_used, Recording.summary_prompt_source_name,
)

# Heavy columns not read by GET /api/v1/recordings or /api/v1/recordings/changes.
# error_message stays loaded because failed rows include it in the API v1 payload.
_API_V1_LIST_DEFERRED = (
    Recording.transcription, Recording.summary, Recording.transcription_translation,
    Recording.notes, Recording.speaker_embeddings, Recording.speaker_label_map,
    Recording.prompt_variables, Recording.resolved_hotwords, Recording.resolved_initial_prompt,
    Recording.summary_prompt_used, Recording.summary_prompt_source_name,
)


def tag_load_options():
    """Loader options for a Tag query whose rows go through Tag.to_dict."""
    return [joinedload(Tag.group), joinedload(Tag.naming_template), joinedload(Tag.export_template)]


def folder_load_options():
    """Loader options for a Folder query whose rows go through Folder.to_dict."""
    return [joinedload(Folder.group), joinedload(Folder.naming_template), joinedload(Folder.export_template)]


def _tags_and_folder_options():
    return [
        selectinload(Recording.tag_associations).joinedload(RecordingTag.tag).options(*tag_load_options()),
        selectinload(Recording.folder).options(*folder_load_options()),
    ]


# The ASCII whitespace str.strip() removes; has_notes is false for a note of
# only these characters on both the list and the single-row path.
_NOTES_BLANK = " \t\n\r\v\f"


def _has_notes_expr():
    """1 when the notes hold anything besides whitespace, else 0; None on other dialects."""
    dialect = db.engine.dialect.name
    if dialect == 'sqlite':
        stripped = func.trim(Recording.notes, _NOTES_BLANK)
    elif dialect == 'postgresql':
        stripped = func.btrim(Recording.notes, _NOTES_BLANK)
    else:
        return None
    return case((func.length(stripped) > 0, 1), else_=0)


def deferred_long_columns():
    """Loader options that leave the long text columns until they are read."""
    return [defer(column) for column in _LIST_DEFERRED]


def list_load_options():
    """Loader options for a page query whose rows go through to_list_dict.

    has_notes comes from the query, so the notes text stays in the database
    (#508). Where the dialect has no trim with a character set, notes load as
    before and to_list_dict strips them in Python.
    """
    options = [*_tags_and_folder_options(), *deferred_long_columns()]
    has_notes = _has_notes_expr()
    if has_notes is not None:
        options += [defer(Recording.notes), with_expression(Recording.list_has_notes, has_notes)]
    return options


def _non_empty_expr(column):
    """1 when a text column is non-null and non-empty, else 0."""
    return case((column.isnot(None) & (column != ''), 1), else_=0)


def api_v1_list_load_options():
    """Loader options for GET /api/v1/recordings and /api/v1/recordings/changes.

    Uses selectinload for folder and tags (avoiding Cartesian row multiplication
    from joinedload on 1-to-many tag associations), defers all large TEXT/JSON
    columns, and computes has_transcription / has_summary / has_translation in SQL.
    """
    return [
        selectinload(Recording.folder),
        selectinload(Recording.tag_associations).joinedload(RecordingTag.tag),
        *(defer(column) for column in _API_V1_LIST_DEFERRED),
        with_expression(Recording.list_has_transcription, _non_empty_expr(Recording.transcription)),
        with_expression(Recording.list_has_summary, _non_empty_expr(Recording.summary)),
        with_expression(Recording.list_has_translation, _non_empty_expr(Recording.transcription_translation)),
    ]


def full_load_options():
    """Loader options for a list query whose rows go through to_dict."""
    return [*_tags_and_folder_options(), selectinload(Recording.events)]


def tag_dicts(tags):
    """Tag.to_dict for each tag, with the recording counts read in one query."""
    counts = _counts(RecordingTag.tag_id, sorted({t.id for t in tags}))
    return [tag.to_dict(recording_count=counts.get(tag.id, 0)) for tag in tags]


def folder_dicts(folders):
    """Folder.to_dict for each folder, with the direct and recursive counts
    (#585) from one counting query."""
    from src.services.folder_tree import recursive_recording_counts
    counts = _counts(Recording.folder_id, sorted({f.id for f in folders}))
    totals = recursive_recording_counts(folders, counts)
    return [folder.to_dict(recording_count=counts.get(folder.id, 0),
                           total_recording_count=totals[folder.id]) for folder in folders]


def group_ids_of(viewer, recordings):
    """The viewer's groups among those of the recordings' group tags, in one query."""
    group_ids = sorted({t.group_id for r in recordings for t in r.tags if t.group_id})
    if not group_ids:
        return set()
    return {gid for (gid,) in db.session.query(GroupMembership.group_id).filter(
        GroupMembership.user_id == viewer.id, GroupMembership.group_id.in_(group_ids))}


def _counts(column, ids):
    if not ids:
        return {}
    rows = db.session.query(column, func.count()).filter(column.in_(ids)).group_by(column)
    return {key: count for key, count in rows}


class RecordingListBatch:
    """The lookups for one page of recordings seen by one viewer.

    share_map is {recording_id: InternalShare} of the viewer's shares for the
    page, when the caller has already read it. duplicates=False skips the
    duplicate lookup for a caller that passes its own duplicate_info_map.
    share_counts=False skips the outgoing share counts for a caller that
    overwrites them (the detail of a recording the viewer does not own).
    """

    def __init__(self, recordings, viewer, share_map=None, duplicates=True, share_counts=True):
        self.viewer = viewer
        ids = [r.id for r in recordings]
        foreign = [r for r in recordings if not is_owner(r, viewer)]
        foreign_ids = [r.id for r in foreign]

        if share_map is None:
            share_map = shares_of(viewer, foreign_ids)
        self.share_map = share_map

        self.shared_with_counts = _counts(InternalShare.recording_id, ids) if share_counts else {}
        self.public_share_counts = _counts(Share.recording_id, ids) if share_counts else {}
        # Files per recording, for the merge dialog (Recording.to_list_dict).
        self.attachment_counts = (_counts(RecordingAttachment.recording_id, ids)
                                  if system_settings.get('enable_attachments') else {})
        # Read on demand by has_saved_chats: only the list route marks rows.
        self._recording_ids = ids
        self._saved_chat_ids = None

        self.states = {}
        if foreign_ids:
            self.states = {s.recording_id: s for s in SharedRecordingState.query.filter(
                SharedRecordingState.recording_id.in_(foreign_ids),
                SharedRecordingState.user_id == viewer.id)}
        owner_ids = sorted({r.user_id for r in foreign if r.user_id is not None})
        self.owners = {u.id: u for u in User.query.filter(User.id.in_(owner_ids))} if owner_ids else {}

        # The owner's copies are shown to the owner only (Recording._for_viewer)
        owned = [r for r in recordings if is_owner(r, viewer)]
        self._duplicates = self._load_duplicates(owned) if duplicates else {}

        member_group_ids = group_ids_of(viewer, recordings)
        self._visible = {r.id: r.get_visible_tags(viewer, member_group_ids) for r in recordings}
        # What the page shows: on the viewer's own recordings, also the group
        # tags of groups the viewer is not in (Recording.get_display_tags)
        self._display = {r.id: r.get_display_tags(viewer, member_group_ids) for r in recordings}

        self.tag_counts = _counts(RecordingTag.tag_id,
                                  sorted({t.id for tags in self._visible.values() for t in tags}))
        self.folder_counts = _counts(Recording.folder_id,
                                     sorted({r.folder_id for r in recordings if r.folder_id is not None}))

    def _load_duplicates(self, recordings):
        # Scoped to each row's owner, as Recording.get_duplicate_info is.
        pairs = {(r.user_id, r.file_hash) for r in recordings if r.file_hash and r.user_id is not None}
        if not pairs:
            return {}
        rows = db.session.query(Recording.id, Recording.title, Recording.created_at, Recording.user_id,
                                Recording.file_hash, Recording.upload_trim_start, Recording.upload_trim_end,
                                Recording.audio_duration_seconds).filter(
            Recording.user_id.in_(sorted({u for u, _ in pairs})),
            Recording.file_hash.in_(sorted({h for _, h in pairs})),
        ).order_by(Recording.created_at, Recording.id)
        copies = {}
        for rid, title, created_at, user_id, file_hash, start, end, duration in rows:
            if (user_id, file_hash) in pairs:
                copies.setdefault((user_id, file_hash), []).append((rid, title, created_at, start, end, duration))
        return copies

    def has_saved_chats(self, recording):
        if self._saved_chat_ids is None:
            from src.services.ambrose_chats import recording_ids_with_chats
            self._saved_chat_ids = recording_ids_with_chats(self.viewer, self._recording_ids)
        return recording.id in self._saved_chat_ids

    def duplicate_info(self, recording):
        """Recording.get_duplicate_info for a row of the page."""
        if not recording.file_hash:
            return None
        dupes = self._duplicates.get((recording.user_id, recording.file_hash), [])
        if len(dupes) <= 1:
            return None
        own_span = resolved_span(recording.upload_trim_start, recording.upload_trim_end)
        return {
            'total_copies': len(dupes),
            'copies': [
                {
                    'id': rid,
                    'title': title or f'#{rid}',
                    'created_at': created_at.isoformat() if created_at else None,
                    'is_self': rid == recording.id,
                    **copy_span_fields(start, end, duration),
                    'is_same_span': rid == recording.id or resolved_span(start, end) == own_span,
                }
                for rid, title, created_at, start, end, duration in dupes
            ],
        }

    def visible_tags(self, recording):
        return self._visible[recording.id]

    def display_tags(self, recording):
        return self._display[recording.id]

    def tag_dict(self, tag):
        return tag.to_dict(recording_count=self.tag_counts.get(tag.id, 0))

    def folder_dict(self, folder):
        return folder.to_dict(recording_count=self.folder_counts.get(folder.id, 0))

    def user_status(self, recording):
        """get_user_recording_status for the viewer: (is_inbox, is_highlighted)."""
        if is_owner(recording, self.viewer):
            return (recording.is_inbox, recording.is_highlighted)
        state = self.states.get(recording.id)
        return (state.is_inbox, state.is_highlighted) if state else (True, False)

    def user_notes(self, recording):
        """Recording.get_user_notes for the viewer."""
        if is_owner(recording, self.viewer):
            return recording.notes
        state = self.states.get(recording.id)
        return state.personal_notes if state else None

    def user_archived(self, recording):
        """get_user_archived for the viewer."""
        if is_owner(recording, self.viewer):
            return bool(recording.is_archived)
        state = self.states.get(recording.id)
        return bool(state and state.is_archived)
