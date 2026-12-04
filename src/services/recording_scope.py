"""How the recordings of a list look to the caller: their own flags, the
share details and the folder they may see (mailr spec G4).

Which recordings a list covers (own, shared or all) is decided by
src/services/recording_access.py (listed_condition, kept here under its
older name scope_condition).
"""

import os

from sqlalchemy import and_, case, func

# Who sees which recordings is decided by src/services/recording_access.py;
# the list helpers below and these names stay importable from here.
from src.services.recording_access import (  # noqa: F401
    SCOPES, get_accessible_recording_ids, is_owner, scope_condition, shares_of, sharing_enabled)


def _show_usernames():
    from src.models import SystemSetting
    return bool(SystemSetting.get_setting('show_usernames_in_ui', os.environ.get('SHOW_USERNAMES_IN_UI', 'false').lower() == 'true'))


def personal_flag(user_id, column_name, default):
    """The caller's value of is_inbox / is_highlighted / is_archived: the
    recording's own for the owner, SharedRecordingState for a recipient.
    Use with an outer join on SharedRecordingState for this user."""
    from src.models import Recording, SharedRecordingState
    return case((Recording.user_id == user_id, func.coalesce(getattr(Recording, column_name), default)),
                else_=func.coalesce(getattr(SharedRecordingState, column_name), default))


def join_personal_state(query, user_id):
    from src.models import Recording, SharedRecordingState
    return query.outerjoin(SharedRecordingState, and_(SharedRecordingState.recording_id == Recording.id,
                                                      SharedRecordingState.user_id == user_id))


def share_details(recordings, user):
    """{recording id: dict of is_shared, owner, share, flags, tags} for the
    recordings of one page that are shared with user."""
    from src.models import SharedRecordingState, User
    shared_ids = [r.id for r in recordings if not is_owner(r, user)]
    if not shared_ids:
        return {}
    shares = shares_of(user, shared_ids)
    states = {s.recording_id: s for s in SharedRecordingState.query.filter(
        SharedRecordingState.recording_id.in_(shared_ids), SharedRecordingState.user_id == user.id)}
    owners = {u.id: u for u in User.query.filter(User.id.in_({r.user_id for r in recordings if r.id in shares}))}
    # Group memberships once for the page, not one query per group tag (D#483)
    from src.services.recording_list import group_ids_of
    member_group_ids = group_ids_of(user, [r for r in recordings if r.id in shares])
    show = _show_usernames()
    details = {}
    for r in recordings:
        share = shares.get(r.id)
        if share is None:
            continue
        owner = owners.get(r.user_id)
        state = states.get(r.id)
        details[r.id] = {
            'is_shared': True,
            'owner': {'id': r.user_id,
                      'username': owner.username if (owner and show) else None,
                      'name': owner.name if (owner and show) else None},
            'share': {'id': share.id, 'can_edit': bool(share.can_edit), 'can_reshare': bool(share.can_reshare),
                      'source': share.source_type or 'manual',
                      'shared_at': share.created_at.strftime('%Y-%m-%dT%H:%M:%S.%fZ') if share.created_at else None},
            'is_inbox': bool(state.is_inbox) if state and state.is_inbox is not None else True,
            'is_highlighted': bool(state.is_highlighted) if state else False,
            'is_archived': bool(state.is_archived) if state and state.is_archived is not None else False,
            'tags': [{'id': t.id, 'name': t.name, 'color': t.color}
                     for t in r.get_visible_tags(user, member_group_ids)],
        }
        folder = visible_folder(r, user.id, share)
        details[r.id]['folder'] = folder
        details[r.id]['folder_id'] = folder['id'] if folder else None
    return details


def visible_folder(recording, viewer_id, share=None):
    """The recording's folder as {'id', 'name'} for this viewer, or None (#516).

    The owner sees the current folder. Anyone else sees it only while it is
    the group folder that shared the recording with them, the rule the web
    app applies (Recording._serialize_tags_and_folder).
    """
    from src.services.folder_assign import folders_enabled
    folder = recording.folder
    # While folders are off, no one sees the folder; folder_id stays stored
    if folder is None or not folders_enabled():
        return None
    if not is_owner(recording, viewer_id) and (
            share is None or not share.source_folder_id or share.source_folder_id != recording.folder_id):
        return None
    return {'id': folder.id, 'name': folder.name}


OWN_ITEM = {'is_shared': False, 'owner': None, 'share': None}
