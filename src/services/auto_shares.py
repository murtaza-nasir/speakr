"""Shares that a group tag or a group folder created, kept in step with their reason.

A group tag or group folder shares a recording with the group's members
(source_type 'group_tag' or 'group_folder'). Such a share is valid only while
its reason holds: the recipient is a member of a group that has a tag on the
recording, or of the group whose folder holds the recording, and the share
settings of that tag or folder include the recipient (auto-share on apply:
every member; share with group leads only: the group's admins). When the
reason goes away (the member leaves, the recording leaves the folder, the
tag is removed or deleted, the group is deleted, the share settings narrow),
the share goes with it (#570, #582). A share the owner created by hand
('manual') is never touched here.

Whom a tag or folder shares a recording with is decided when it is put on, or
the recording is put in: the share settings of that moment are stored with it
(RecordingTag.share_level, Recording.folder_share_level). Settings that are
turned on later share the recordings of the person who turns them on, and
recordings tagged or placed from then on, but no earlier recording of someone
else. Settings that are turned off end the shares of all; turned on again,
they give each recording what it had. share_level_on is the one reader. The
recording's owner agrees to the current settings by taking the tag off and
putting it on again. A tag that is on the recording, or a folder the recording
is in, changes no share when it is named again.

The recording's owner may take a share of the group away from a member, or only
its editing (limit_member). That stays while the tag or folder does. The owner
who takes it off and puts it on again, or puts on another of the group, gives
the members what the group gives (lift_limits), and so does a share the owner
makes by hand.

A change of a tag's or folder's group or share settings goes through
sync_source_shares, from the web routes and from API v1 alike.

The recipient's SharedRecordingState is kept, as a manual revoke keeps it,
so personal notes survive; a later share reuses the row (#571).
"""

from src.services.recording_access import MOVE, SHARE_GROUP, can, is_owner, scope_refusal
from src.database import db

AUTO_SOURCES = ('group_tag', 'group_folder')

# Whom share settings include (share_level)
NOBODY, LEADS, EVERYONE = 0, 1, 2


def _level(everyone, leads):
    return EVERYONE if everyone else LEADS if leads else NOBODY


def share_level(source):
    """Whom the current share settings of a tag or folder include: NOBODY,
    LEADS (the group's admins) or EVERYONE; None for a personal one."""
    if not source.group_id:
        return None
    return _level(source.auto_share_on_apply, source.share_with_group_lead)


def _effective(source, stored):
    current = share_level(source)
    return NOBODY if current is None else current if stored is None else min(current, stored)


def share_level_on(recording, source):
    """Whom source, a tag or folder, shares recording with: what its settings
    include now, and no more than they included when it was put on the
    recording, or the recording was put in it. A tag not on the recording and
    a folder the recording is not in count by their settings."""
    from src.models import RecordingTag, Tag
    if isinstance(source, Tag):
        row = db.session.get(RecordingTag, (recording.id, source.id)) if recording.id is not None else None
        stored = row.share_level if row is not None else None
    else:
        stored = recording.folder_share_level if recording.folder_id == source.id else None
    return _effective(source, stored)


def members_at(group_id, level):
    """The memberships of a group that a share level includes."""
    from src.models import GroupMembership
    if not group_id or not level:
        return []
    members = GroupMembership.query.filter_by(group_id=group_id)
    return (members if level == EVERYONE else members.filter_by(role='admin')).all()


# What the owner left a member of the group shares (SharedRecordingState.group_share_limit)
REVOKED, VIEW_ONLY = 0, 1


def member_limits(recording_id):
    """{user id: limit} of the members whose group shares of a recording its owner limited."""
    from src.models import SharedRecordingState
    return dict(db.session.query(SharedRecordingState.user_id, SharedRecordingState.group_share_limit).filter(
        SharedRecordingState.recording_id == recording_id, SharedRecordingState.group_share_limit.isnot(None)))


def limit_member(recording_id, user_id, limit):
    """Store what the recording's owner leaves user_id of the shares that group
    tags and folders give (None: all of it); no commit."""
    from src.models import SharedRecordingState
    state = SharedRecordingState.query.filter_by(recording_id=recording_id, user_id=user_id).first()
    if state is None:
        if limit is None:
            return
        state = SharedRecordingState(recording_id=recording_id, user_id=user_id,
                                     is_inbox=True, is_highlighted=False)
        db.session.add(state)
    state.group_share_limit = limit
    if limit == REVOKED:
        from src.services.ambrose_chats import delete_for_recording_recipient
        delete_for_recording_recipient(recording_id, user_id, reason='share_revoked')


def revoked_members(recording_id):
    """The ids of the users who get no group share of a recording: its owner took it away."""
    return {uid for uid, limit in member_limits(recording_id).items() if limit == REVOKED}


def note_revoked(recording, share):
    """The recording's owner ends share: no tag or folder that is on the
    recording gives it to that person again; no commit."""
    if share.source_type in AUTO_SOURCES or _reasons(recording, share.shared_with_user_id):
        limit_member(recording.id, share.shared_with_user_id, REVOKED)


def strictest_limits(recordings):
    """{user id: limit} the owner set on any of the recordings, the strictest
    for each person: for a recording made from them. A share without editing
    that the owner made by hand counts as VIEW_ONLY for a person whom a tag or
    folder of the recordings includes, since no group share adds to it."""
    from src.models import InternalShare
    limits = {}
    for recording in recordings:
        for share in InternalShare.query.filter_by(recording_id=recording.id):
            uid = share.shared_with_user_id
            if share.source_type not in AUTO_SOURCES and not share.can_edit and is_owner(recording, share.owner_id) \
                    and any(_reasons(source, uid) for source in recordings):
                limits.setdefault(uid, VIEW_ONLY)
        for uid, limit in member_limits(recording.id).items():
            limits[uid] = min(limit, limits.get(uid, limit))
    return limits


def lift_limits(recording, source):
    """The recording's owner puts source, a group tag or folder, on it: the
    members of the group get what it gives, whatever the owner had taken away
    before; no commit. Returns their ids."""
    lifted = limited_members(recording, source)
    for uid in lifted:
        limit_member(recording.id, uid, None)
    return lifted


def limited_members(recording, source):
    """The ids of the members of source's group whose group shares the
    recording's owner limited."""
    from src.models import GroupMembership
    if not source.group_id or recording.id is None:
        return set()
    limits = member_limits(recording.id)
    return {uid for (uid,) in db.session.query(GroupMembership.user_id).filter_by(group_id=source.group_id)
            if uid in limits}


def share_flags(recording_id):
    """{user id: (can_edit, can_reshare)} of the shares of a recording."""
    from src.models import InternalShare
    return {uid: (bool(edit), bool(reshare)) for uid, edit, reshare in db.session.query(
        InternalShare.shared_with_user_id, InternalShare.can_edit, InternalShare.can_reshare)
        .filter(InternalShare.recording_id == recording_id)}


def ensure_recipient_state(recording_id, user_id):
    """The recipient's SharedRecordingState for a new share, reused if it exists.

    A revoked share leaves the row behind (it holds personal notes), and the
    table allows one row per recording and user, so inserting a second one
    made the commit fail (#571). A reused row returns to the inbox, as a new
    manual share does.
    """
    from src.models import SharedRecordingState
    state = SharedRecordingState.query.filter_by(recording_id=recording_id, user_id=user_id).first()
    if state is None:
        state = SharedRecordingState(recording_id=recording_id, user_id=user_id,
                                     is_inbox=True, is_highlighted=False)
        db.session.add(state)
    else:
        state.is_inbox = True
    return state


def _includes(level, role):
    """Whether a share level includes a member with this role."""
    return level == EVERYONE or (level == LEADS and role == 'admin')


def _reasons(recording, user_id):
    """[(source_type, source id, is_admin)] that still justify an auto-share."""
    from src.models import Folder, GroupMembership, RecordingTag, Tag
    reasons = []
    rows = db.session.query(Tag, GroupMembership.role, RecordingTag.share_level).join(
        RecordingTag, RecordingTag.tag_id == Tag.id
    ).join(
        GroupMembership, GroupMembership.group_id == Tag.group_id
    ).filter(
        RecordingTag.recording_id == recording.id,
        GroupMembership.user_id == user_id,
        Tag.group_id.isnot(None),
    ).order_by(Tag.id).all()
    reasons.extend(('group_tag', tag.id, role == 'admin') for tag, role, stored in rows
                   if _includes(_effective(tag, stored), role))
    if recording.folder_id:
        folder = db.session.get(Folder, recording.folder_id)
        if folder is not None and folder.group_id:
            membership = GroupMembership.query.filter_by(group_id=folder.group_id, user_id=user_id).first()
            if membership is not None and _includes(share_level_on(recording, folder), membership.role):
                reasons.append(('group_folder', folder.id, membership.role == 'admin'))
    return reasons


def drop_stale_auto_shares(recording_ids=None, user_ids=None):
    """Remove the auto-shares whose reason is gone; no commit. Returns the count removed.

    Call after the change that may remove a reason (flushes first). Limit the
    check with recording_ids and/or user_ids; pass at least one. A share that
    still has a reason keeps it, with its source moved to a reason that holds
    (the share-reason label) and edit access as the reasons give it: a group
    admin edits, a member reads, the same rule that created it.
    """
    from src.models import InternalShare, Recording
    if recording_ids is None and user_ids is None:
        raise ValueError('drop_stale_auto_shares needs recording_ids or user_ids')
    db.session.flush()
    query = InternalShare.query.filter(InternalShare.source_type.in_(AUTO_SOURCES))
    if recording_ids is not None:
        recording_ids = [rid for rid in set(recording_ids) if rid is not None]
        if not recording_ids:
            return 0
        query = query.filter(InternalShare.recording_id.in_(recording_ids))
    if user_ids is not None:
        user_ids = [uid for uid in set(user_ids) if uid is not None]
        if not user_ids:
            return 0
        query = query.filter(InternalShare.shared_with_user_id.in_(user_ids))

    removed = 0
    limits = {}
    for share in query.all():
        recording = db.session.get(Recording, share.recording_id)
        reasons = _reasons(recording, share.shared_with_user_id) if recording is not None else []
        if not reasons:
            db.session.delete(share)  # ORM delete: writes the access_revoked tombstone
            removed += 1
            continue
        current = ('group_tag', share.source_tag_id) if share.source_type == 'group_tag' \
            else ('group_folder', share.source_folder_id)
        if current not in {(kind, source_id) for kind, source_id, _ in reasons}:
            kind, source_id, _ = reasons[0]
            share.source_type = kind
            share.source_tag_id = source_id if kind == 'group_tag' else None
            share.source_folder_id = source_id if kind == 'group_folder' else None
        if share.recording_id not in limits:
            limits[share.recording_id] = member_limits(share.recording_id)
        can_edit = any(is_admin for _, _, is_admin in reasons) \
            and share.shared_with_user_id not in limits[share.recording_id]
        if bool(share.can_edit) != can_edit:
            share.can_edit = can_edit
    if removed:
        db.session.flush()
    return removed


def remove_unfounded_auto_shares(logger=None):
    """Delete every auto-share without a reason; commits. Returns the count.

    One-shot cleanup (migration 0007) of the shares left by member removal,
    folder unlinks, folder and tag deletion and group deletion before #570
    and #582. Only deletes: shares that still have a reason keep their source
    and edit access. Running it again finds nothing to delete.
    """
    from src.models import InternalShare, Recording
    removed = 0
    for share in InternalShare.query.filter(InternalShare.source_type.in_(AUTO_SOURCES)).all():
        recording = db.session.get(Recording, share.recording_id)
        if recording is None or not _reasons(recording, share.shared_with_user_id):
            db.session.delete(share)
            removed += 1
    db.session.commit()
    if removed and logger is not None:
        logger.info(f"Removed {removed} group tag or folder share(s) whose group, tag or folder no longer gives them")
    return removed


# --- A change of a tag's or folder's group or share settings ---------------

def sharing_state(source):
    """What decides whom a tag or folder shares with: (group id, auto-share, leads only).

    Taken before a change and passed to sync_source_shares. The group id is
    compared as text, so a group id sent as "3" matches 3.
    """
    group_id = source.group_id or None
    return (str(group_id) if group_id is not None else None,
            bool(source.auto_share_on_apply), bool(source.share_with_group_lead))


def regroup_name_error(tag, new_group_id, name):
    """'group_tag_name_exists_for_group' when another tag of group new_group_id
    has the name name, else None. A tag made personal cannot clash: the
    database keeps tag names unique per owner."""
    from src.models import Tag
    if not new_group_id:
        return None
    clash = Tag.query.filter(Tag.id != tag.id, Tag.name == name, Tag.group_id == new_group_id).first()
    return 'group_tag_name_exists_for_group' if clash is not None else None


def regroup_error(source, new_group_id, user):
    """Why user may not move a tag or folder into group new_group_id, as an error key, or None.

    Only an admin of the new group may make a tag or folder part of it. A tag
    already on recordings puts a group tag on each, so each must allow that
    by the rule for applying a group tag (#578, #579). A folder shares the
    recordings in it, so another user's recording in it needs the caller's
    edit access and re-share permission, as a move into a group folder does
    (#515). The check comes
    before the change: after it, the group tag or folder itself would grant
    edit access. Only the creator may make a tag or folder personal
    (new_group_id empty): it becomes the creator's own, so another admin
    could otherwise give the creator a tag with a name, prompts and a
    retention period that the creator did not choose. The tag or folder is
    then removed from the recordings of others (_leave_other_owners).
    """
    from src.models import GroupMembership, Tag
    is_tag = isinstance(source, Tag)
    if not new_group_id:
        if source.user_id == user.id:
            return None
        return 'tag_ungroup_creator_only' if is_tag else 'folder_ungroup_creator_only'
    membership = GroupMembership.query.filter_by(group_id=new_group_id, user_id=user.id).first()
    if membership is None or membership.role != 'admin':
        return 'tag_group_assign_admin_only' if is_tag else 'folder_group_assign_admin_only'
    if is_tag:
        from src.services.tag_sharing import group_tag_apply_error
        for association in source.recording_associations:
            error_key = group_tag_apply_error(association.recording, new_group_id, user)
            if error_key:
                return error_key
        return None
    from src.services.tag_sharing import group_reshare_error
    for recording in source.recordings:
        if not can(user, recording, MOVE):
            return 'recording_modify_denied'
        error_key = group_reshare_error(recording, new_group_id, user)
        if error_key:
            return error_key
    return None


def apply_folder_shares(recording, folder, sharing_enabled=None):
    """Create the shares for a recording in a group folder (no commit). Returns the count.

    The folder's settings decide (share_level_on): auto-share on apply shares
    with every member of the group, share with group leads only with its
    admins. Admins get edit access, other members read access. A folder shares a recording
    whatever its processing status. A user who already has a share of the
    recording gets no second one, and one whose share the owner revoked none.
    sharing_enabled: the caller's ENABLE_INTERNAL_SHARING (None reads src.app's).
    """
    from flask import current_app
    from src.models import InternalShare
    from src.services.tag_sharing import _sharing_enabled
    if folder is None or not folder.group_id or not _sharing_enabled(sharing_enabled):
        return 0
    members = members_at(folder.group_id, share_level_on(recording, folder))
    if not members:
        return 0
    already = {uid for (uid,) in db.session.query(InternalShare.shared_with_user_id)
               .filter(InternalShare.recording_id == recording.id)}
    limits = member_limits(recording.id)
    already |= revoked_members(recording.id)
    created = 0
    for membership in members:
        if membership.user_id == recording.user_id or membership.user_id in already:
            continue
        db.session.add(InternalShare(
            recording_id=recording.id,
            owner_id=recording.user_id,
            shared_with_user_id=membership.user_id,
            can_edit=membership.role == 'admin' and membership.user_id not in limits,
            can_reshare=False,
            source_type='group_folder',
            source_tag_id=None,
            source_folder_id=folder.id,  # share-reason folder, surfaced to the recipient (#314)
        ))
        ensure_recipient_state(recording.id, membership.user_id)
        already.add(membership.user_id)
        created += 1
        current_app.logger.info(f"Auto-shared recording {recording.id} with user {membership.user_id} "
                                f"via group folder {folder.id}")
    if created:
        db.session.flush()
    return created


def _follow_change(source, recordings, previous_state, user):
    """Store what a change by user of the share settings means for the
    recordings that carry the tag, or sit in the folder, source; no commit.

    User's own recordings follow the change, and so does every recording when
    the group changed: regroup_error has asked for each of them, as for a tag
    newly put on. A recording of someone else keeps what it was given.
    """
    from src.models import RecordingTag, Tag
    regrouped = sharing_state(source)[0] != previous_state[0]
    before = _level(*previous_state[1:])
    for recording in recordings:
        row, column = ((db.session.get(RecordingTag, (recording.id, source.id)), 'share_level')
                       if isinstance(source, Tag) else (recording, 'folder_share_level'))
        if regrouped or is_owner(recording, user):
            setattr(row, column, share_level(source))
        elif getattr(row, column) is None:
            setattr(row, column, before)
    db.session.flush()


def sync_source_shares(source, previous_state, sharing_enabled=None, *, user):
    """Bring the shares of a tag or folder in line with its group and share settings.

    The one path for a change of a tag's or folder's group or share settings,
    used by the web routes and API v1. previous_state is sharing_state(source)
    taken before the change; an unchanged state changes nothing. Shares
    without a reason end: the previous group's, and those of members the
    narrower settings leave out. The recordings that carry the tag, or sit in
    the folder, are then shared as share_level_on says, so settings that user
    turned on share user's own recordings and none of someone else: a tag shares
    completed recordings only (the others at the end of processing), a
    folder every recording in it. A subfolder has its own group and share
    settings, so only the folder's own recordings count. Manual shares, and
    shares another group tag or folder still gives, stay.
    sharing_enabled: the caller's ENABLE_INTERNAL_SHARING (None reads
    src.app's). No commit. Returns (removed, created).
    """
    from src.models import Recording, RecordingTag, Tag
    if sharing_state(source) == previous_state:
        return 0, 0
    if source.group_id is None:
        _leave_other_owners(source)
    if isinstance(source, Tag):
        from src.services.tag_sharing import apply_tag_shares
        # Read anew: a recording may just have lost the tag
        recordings = Recording.query.join(RecordingTag, RecordingTag.recording_id == Recording.id).filter(
            RecordingTag.tag_id == source.id).all()
        apply = apply_tag_shares
    else:
        recordings = Recording.query.filter(Recording.folder_id == source.id).all()
        apply = apply_folder_shares
    _follow_change(source, recordings, previous_state, user)
    removed = drop_stale_auto_shares(recording_ids=[r.id for r in recordings])
    created = 0
    for recording in recordings:
        created += apply(recording, source, sharing_enabled=sharing_enabled)
    return removed, created


def _leave_other_owners(source):
    """Take a group tag or folder that became personal off the recordings of
    others than its owner, who could neither see nor remove it; no commit. A
    recording that it protected, or kept for longer, is exempt from now on."""
    from src.models import Recording, Tag
    from src.services.folder_assign import assign_folder
    from src.services.retention import keep_as_before, retention_state
    from src.services.tag_apply import detach_tags
    protects, days = retention_state(source)
    is_tag = isinstance(source, Tag)
    # (recording, whether source counted for how long it is kept): only a tag
    # the owner put on, or may have, did (retention.py)
    held = [(association.recording, association.applied_by_owner is not False)
            for association in source.recording_associations] if is_tag \
        else [(recording, True) for recording in Recording.query.filter_by(folder_id=source.id)]
    states = {}
    for recording, counted in held:
        if recording is None or is_owner(recording, source.user_id):
            continue
        if counted and (protects or days):
            states[recording] = (protects, days)
        if is_tag:
            detach_tags(recording, [source])
        else:
            assign_folder(recording, None)
    keep_as_before(states)


def share_settings_scope_refusal(source, previous_state):
    """The 403 for an API token without the share scope when a tag or folder
    now shares more than previous_state (sharing_state before the change), else None.

    The scope_refusal beside it counts the shares created at that moment. A recording
    that is still processing gets its shares when it completes, so the
    settings themselves need the scope. The caller rolls back on a refusal.
    """
    old_group, old_all, old_leads = previous_state
    group, everyone, leads = sharing_state(source)
    if group is None or not (everyone or leads):
        return None
    if group == old_group and everyone <= old_all and leads <= (old_leads or old_all):
        return None
    return scope_refusal(SHARE_GROUP)
