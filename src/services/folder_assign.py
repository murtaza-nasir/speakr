"""Putting a recording in a folder: who may, and the one write that does it.

Every path that puts a recording in a folder or takes it out asks
folder_assign_error (or placement_error, for a recording not yet created)
and writes the folder with assign_folder: the web move, the web bulk move,
the v1 PATCH and batch PATCH, uploads, joined uploads, a live-session
finalize and a merge. assign_folder sets folder_id, shares the recording as
a group folder's settings say and ends the shares the previous folder gave
(#515, #582), so no path can place a recording without its shares.
tests/test_folder_assign_paths.py drives every path through the same cases;
tests/test_folder_assign_owner.py fails when a module outside this one
writes Recording.folder_id.

Another user's recording: a group folder shares the recording, so putting it
there needs re-share permission as well (group_reshare_error in
src/services/tag_sharing.py), and it comes out only of a group folder that
the caller administers. Only the owner starts or ends the deletion
protection a folder gives (folder_assign_error, also with folder None).

Moving a recording into a group folder can share it. A scoped API token
without the share scope may not do that (mailr spec section 8), as it may
not share by tagging: scope_refusal(SHARE_GROUP) in recording_access.py answers
for it, and folder_share_refusal before a recording exists.

The admin setting enable_folders turns the feature on and off for everyone.
folders_enabled is the one reader of it. While folders are off, a request
that puts a recording into a folder gets folders_disabled_refusal (403
folders_disabled); every placement rule below answers 'folders_disabled',
so an upload, a joined upload and a merge put the new recording in no
folder and still succeed. Taking a recording out of its folder stays
allowed while folders are off, on every path, and ends the shares the
folder gave (assign_folder(recording, None)).

A folder's settings (summary prompt, title instructions, naming and export
templates, transcription defaults) apply to the recordings in it only
while folders are on. effective_folder is the one reader of a recording's
folder for its settings: while folders are off it answers None, and the
stored folder_id brings the settings back when the admin turns folders on
again. tests/test_folder_assign_owner.py fails on a read of a recording's
folder outside this module, except the reads it lists with their reasons.
One setting holds while folders are off: protection from auto-deletion
(protecting_folder), since a deletion cannot be undone.
"""

from flask import current_app, jsonify

from src.database import db


def folders_enabled():
    """Whether the admin has turned the Folders feature on (SystemSetting 'enable_folders')."""
    from src.models import SystemSetting
    value = SystemSetting.get_setting('enable_folders', False)
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes')
    return bool(value)


def effective_folder(recording):
    """The folder whose settings apply to recording, or None.

    The recording's folder while folders are on; None while they are off, so
    the folder's prompts, templates and transcription defaults stop applying
    to the recordings in it. folder_id stays stored, and the settings apply
    again when folders are turned back on.
    """
    if not folders_enabled():
        return None
    return _stored_folder(recording)


def protecting_folder(recording):
    """The folder whose deletion protection holds for recording, or None.

    The one exception to effective_folder: the recording's stored folder,
    also while folders are off. Deleting a recording cannot be undone, so a
    folder that protects its recordings from auto-deletion keeps protecting
    them when the admin turns folders off (src/services/retention.py).
    """
    return _stored_folder(recording)


def _stored_folder(recording):
    if recording is None or recording.folder_id is None:
        return None
    from src.models import Folder
    folder = recording.folder
    if folder is None or folder.id != recording.folder_id:
        # The relationship is not loaded yet after a new folder_id was set
        folder = db.session.get(Folder, recording.folder_id)
    return folder


def folders_disabled_refusal():
    """The 403 for a request that uses folders while they are off, else None."""
    if folders_enabled():
        return None
    from src.utils.localization import api_error
    return jsonify(api_error('folders_disabled')), 403


def folder_use_error(folder, user, denied_key):
    """denied_key when user may not use folder at all, else None.

    A personal folder is its owner's; a group folder is every member's.
    While folders are off, no one may use a folder: 'folders_disabled'.
    """
    from src.models import GroupMembership
    if not folders_enabled():
        return 'folders_disabled'
    if folder.group_id:
        membership = GroupMembership.query.filter_by(group_id=folder.group_id, user_id=user.id).first()
        return None if membership is not None else denied_key
    return None if folder.user_id == user.id else denied_key


def placement_error(owner_id, folder, user, denied_key):
    """Why user may not put a recording of owner_id into folder, as an error key, or None.

    The group-tag rule applies (#515): your own recordings go into your own
    folders and your groups' folders; another user's recording goes only into
    a group folder, and only from an admin of that group. Without it, an
    editor of a shared recording could share it with a whole group by moving
    it. Edit access to the recording is checked by each path.
    denied_key is the path's error for a folder the user cannot use at all.
    """
    from src.models import GroupMembership
    error_key = folder_use_error(folder, user, denied_key)
    if error_key or owner_id == user.id:
        return error_key
    if folder.group_id:
        membership = GroupMembership.query.filter_by(group_id=folder.group_id, user_id=user.id).first()
        if membership.role == 'admin':
            return None
    return 'folder_assign_restricted'


def folder_assign_error(recording, folder, user, denied_key):
    """Why user may not put recording into folder (None: take it out of its folder), as an error key, or None.

    The owner: placement_error; the owner takes a recording out of any
    folder. Anyone else puts it only where placement_error and
    group_reshare_error allow, takes it only out of a group folder they
    administer, and never changes its deletion protection. Edit access to
    the recording is checked by each path.
    """
    from src.models import GroupMembership
    from src.services.recording_access import KEEPING, SHARE_GROUP, UNSHARE_GROUP, can
    from src.services.retention import folder_change_decides_retention
    from src.services.tag_sharing import group_reshare_error
    if folder is not None:
        error_key = placement_error(recording.user_id, folder, user, denied_key)
        if error_key:
            return error_key
    if all(can(user, recording, effect) for effect in (UNSHARE_GROUP, KEEPING, SHARE_GROUP)):
        return None
    if folder is not None:
        error_key = group_reshare_error(recording, folder.group_id, user, everyone=bool(folder.auto_share_on_apply))
        if error_key:
            return error_key
    current = _stored_folder(recording)
    if current is None and folder is None:
        return None
    leaves = current is not None and (folder is None or folder.id != current.id)
    if leaves and (not current.group_id or GroupMembership.query.filter_by(
            group_id=current.group_id, user_id=user.id, role='admin').first() is None):
        return 'recording_modify_denied'
    if folder_change_decides_retention(current, folder):
        return 'recording_modify_denied'
    return None


def folder_share_targets(folder, owner_id, recording_id=None, sharing_enabled=None):
    """The user ids that putting a recording of owner_id into folder would share it with.

    recording_id: the recording, when it exists; users who already have a
    share of it are left out. sharing_enabled: as for apply_folder_shares.
    """
    from src.models import GroupMembership, InternalShare
    from src.services.tag_sharing import _sharing_enabled
    if folder is None or not folder.group_id or not _sharing_enabled(sharing_enabled):
        return []
    if folder.auto_share_on_apply:
        members = GroupMembership.query.filter_by(group_id=folder.group_id)
    elif folder.share_with_group_lead:
        members = GroupMembership.query.filter_by(group_id=folder.group_id, role='admin')
    else:
        return []
    already = set()
    if recording_id is not None:
        already = {uid for (uid,) in db.session.query(InternalShare.shared_with_user_id)
                   .filter(InternalShare.recording_id == recording_id)}
    return [m.user_id for m in members if m.user_id != owner_id and m.user_id not in already]


def folder_share_refusal(folder, owner_id, sharing_enabled=None):
    """The 403 for a scoped API token without the share scope when putting a new
    recording of owner_id into folder (an upload) would share it, else None."""
    from src.services.recording_access import SHARE_GROUP, scope_refusal
    return scope_refusal(SHARE_GROUP, lambda: folder_share_targets(folder, owner_id, sharing_enabled=sharing_enabled))


def assign_folder(recording, folder, sharing_enabled=None, *, by_owner=True, level=None, limits=None):
    """Put recording into folder (None: out of any folder); no commit.
    Returns how many people have more access than before: a new share, a flag
    of a share turned on, or a limit of the owner lifted (lift_limits).

    The recording must be in the session. A new recording gets its folder
    with its first insert. A group folder shares the recording as its
    settings say (apply_folder_shares); then the auto-shares whose reason is
    gone end, so leaving a group folder ends the shares it gave while a
    share the new folder also gives stays, with the new folder as its reason.
    The settings of this moment are stored with the recording
    (Recording.folder_share_level). A recording that is in the folder already
    keeps what it was given, whoever names the folder again. by_owner: whether
    the recording's owner puts it there. level: whom the folder shared the source
    of a copy with (share_level_on), instead of the settings of this moment.
    limits: what its owner left the members (strictest_limits), kept on the copy.
    The caller has checked folder_assign_error and edit access.
    sharing_enabled: the caller's ENABLE_INTERNAL_SHARING (None reads src.app's).
    """
    from src.services.auto_shares import (apply_folder_shares, drop_stale_auto_shares, lift_limits, limit_member,
                                          share_flags, share_level)
    is_new = recording.id is None
    if not is_new and recording.folder_id == (folder.id if folder is not None else None):
        return 0
    before = {} if is_new else share_flags(recording.id)
    if folder is None:
        recording.folder_share_level = None
    else:
        recording.folder_share_level = share_level(folder) if level is None else level
    recording.folder_id = folder.id if folder is not None else None
    db.session.flush()
    for uid, limit in (limits or {}).items():
        limit_member(recording.id, uid, limit)
    more = set()
    if folder is not None and folder.group_id:
        if by_owner and level is None:
            more = lift_limits(recording, folder)
        created = apply_folder_shares(recording, folder, sharing_enabled=sharing_enabled)
        if created:
            current_app.logger.info(f"Created {created} auto-shares for recording {recording.id} "
                                    f"via folder assignment")
    if not is_new:
        drop_stale_auto_shares(recording_ids=[recording.id])
    for uid, flags in share_flags(recording.id).items():
        if uid not in before or any(now and not old for now, old in zip(flags, before[uid])):
            more.add(uid)
    return len(more)
