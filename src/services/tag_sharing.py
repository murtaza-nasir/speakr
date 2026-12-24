"""Shares created by applying a group tag (one rule for every path).

A group tag with auto_share_on_apply shares the recording with every member
of the group; with share_with_group_lead, with the group's admins. Members
who are admins get edit access, others read access. Only completed
recordings are shared this way; recordings still processing get their
shares when processing completes (apply_team_tag_auto_shares). The settings
count as they were when the tag was put on (share_level_on in
src/services/auto_shares.py).

src/services/tag_apply.py (every path that puts a tag on a recording) and
the end of processing call these functions, so a tag shares the same way
wherever it is applied.
"""

from flask import current_app

from src.services.recording_access import GROUP_TAG, SHARE_GROUP, can, is_owner
from src.database import db


def _sharing_enabled(enabled):
    if enabled is not None:
        return bool(enabled)
    from src import app as app_module
    return bool(app_module.ENABLE_INTERNAL_SHARING)


def group_share_members(tag, sharing_enabled=None, recording=None):
    """The group memberships tag shares a recording with: by its settings, or
    with recording by what the tag gives that one (share_level_on).

    sharing_enabled: the caller's ENABLE_INTERNAL_SHARING (None reads src.app's).
    """
    from src.services.auto_shares import members_at, share_level, share_level_on
    if not tag.group_id or not _sharing_enabled(sharing_enabled):
        return []
    return members_at(tag.group_id, share_level(tag) if recording is None else share_level_on(recording, tag))


def share_targets(recording, tag, require_completed=True, sharing_enabled=None):
    """Group memberships that applying tag would share the recording with:
    without those who have a share, and those whose share the owner revoked.

    sharing_enabled: the caller's ENABLE_INTERNAL_SHARING (None reads src.app's).
    """
    if require_completed and recording.status != 'COMPLETED':
        return []
    targets = _without_share(recording, group_share_members(tag, sharing_enabled=sharing_enabled, recording=recording))
    if not targets:
        return []
    from src.services.auto_shares import revoked_members
    revoked = revoked_members(recording.id)
    return [m for m in targets if m.user_id not in revoked]


def gaining_members(recording, tag, *, by_owner, sharing_enabled=None):
    """The ids of the people who get more access to recording when tag, which it
    does not have, is put on it, now or when processing completes: a share,
    editing on a share the group gives, or, when the recording's owner puts it
    on, the end of a limit (lift_limits)."""
    from src.models import InternalShare
    from src.services.auto_shares import AUTO_SOURCES, limited_members, member_limits
    more = limited_members(recording, tag) if by_owner else set()
    members = group_share_members(tag, sharing_enabled=sharing_enabled)
    if not members:
        return more
    more |= {m.user_id for m in share_targets(recording, tag, require_completed=False,
                                              sharing_enabled=sharing_enabled)}
    admins = {m.user_id for m in members if m.role == 'admin'} - set(member_limits(recording.id))
    view_only = db.session.query(InternalShare.shared_with_user_id).filter(
        InternalShare.recording_id == recording.id, InternalShare.source_type.in_(AUTO_SOURCES),
        InternalShare.can_edit.isnot(True))
    return more | {uid for (uid,) in view_only if uid in admins}


def _without_share(recording, members):
    """The memberships whose user neither owns the recording nor has a share of it."""
    from src.models import InternalShare
    if not members:
        return []
    already = {uid for (uid,) in db.session.query(InternalShare.shared_with_user_id)
               .filter(InternalShare.recording_id == recording.id)}
    return [m for m in members if m.user_id != recording.user_id and m.user_id not in already]


def shared_with_group(recording, group_id, everyone=True):
    """Whether a group tag on the recording, or the group folder it is in,
    already shares it with group group_id: with every member, or, when
    everyone is False, at least with the group's admins."""
    from src.models import Folder, RecordingTag, Tag
    from src.services.auto_shares import EVERYONE, LEADS, share_level_on
    sources = Tag.query.join(RecordingTag, RecordingTag.tag_id == Tag.id).filter(
        RecordingTag.recording_id == recording.id, Tag.group_id == group_id).all()
    if recording.folder_id is not None:
        sources += Folder.query.filter(Folder.id == recording.folder_id, Folder.group_id == group_id).all()
    return any(share_level_on(recording, source) >= (EVERYONE if everyone else LEADS) for source in sources)


def group_reshare_error(recording, group_id, user, everyone=True):
    """'recording_share_denied' when bringing recording into group group_id
    needs re-share permission that user does not have, else None.

    A group tag or group folder shares the recording with people the owner
    did not choose, now or when the group or its settings change, so on
    another user's recording it needs SHARE_GROUP, as sharing by hand does. The
    one exception shares with nobody new: the group already has the
    recording (shared_with_group). everyone: whether the tag or folder
    shares with every member, not only with the group's admins.
    """
    if can(user, recording, SHARE_GROUP) or shared_with_group(recording, group_id, everyone):
        return None
    return 'recording_share_denied'


def group_tag_apply_error(recording, group_id, user, everyone=True):
    """Why user may not put a tag of group group_id on recording, as an error key, or None.

    The rule of the single-tag route: group_tag_manage_error, and re-share
    permission on another user's recording (group_reshare_error). A group
    tag shares the recording with the group and gives its admins edit
    access, so every path that puts one on a recording asks the same,
    including turning a tag already on it into a group tag (#578, #579).
    """
    return (group_tag_manage_error(recording, group_id, user)
            or group_reshare_error(recording, group_id, user, everyone))


def group_tag_manage_error(recording, group_id, user):
    """The part of the group-tag rule that holds for putting a tag on and
    taking it off: a member of the group, the recording's owner or an admin
    of the group, with edit access to the recording."""
    from src.models import GroupMembership
    membership = GroupMembership.query.filter_by(group_id=group_id, user_id=user.id).first()
    if not membership:
        return 'tag_access_denied'
    if not is_owner(recording, user) and membership.role != 'admin':
        return 'group_tag_apply_restricted'
    if not can(user, recording, GROUP_TAG):
        return 'group_tag_apply_denied'
    return None


def apply_tag_shares(recording, tag, require_completed=True, sharing_enabled=None):
    """Create the shares for one applied tag (no commit). Returns the count."""
    from src.models import InternalShare
    from src.services.auto_shares import ensure_recipient_state, member_limits
    limits = member_limits(recording.id)
    created = 0
    for membership in share_targets(recording, tag, require_completed=require_completed,
                                    sharing_enabled=sharing_enabled):
        db.session.add(InternalShare(
            recording_id=recording.id,
            owner_id=recording.user_id,
            shared_with_user_id=membership.user_id,
            can_edit=membership.role == 'admin' and membership.user_id not in limits,
            can_reshare=False,
            source_type='group_tag',
            source_tag_id=tag.id,
        ))
        ensure_recipient_state(recording.id, membership.user_id)
        created += 1
        current_app.logger.info(f"Auto-shared recording {recording.id} with user {membership.user_id} "
                                f"(role={membership.role}) via group tag {tag.id}")
    db.session.flush()
    return created
