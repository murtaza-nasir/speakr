"""Putting tags on a recording and taking them off: the one owner of the
rules and of the rows.

Every path that adds a tag to a recording goes through this module: the web
routes (single add and bulk add), API v1 (POST and PUT on a recording's
tags, the batch PATCH, uploads), form uploads and the folder watch, joined
upload parts, recording sessions (stitch) and merges. Every path that takes
a tag off one goes through it too: the web routes (single remove and bulk
remove) and API v1 (DELETE and PUT on a recording's tags, the batch PATCH).
Deleting a whole recording or a whole tag removes its rows by cascade.

- tag_use_error: whether a user may use a tag at all (a personal tag of
  their own, or a tag of a group they belong to).
- tag_apply_error: whether a user may put a tag on one recording. A
  personal tag needs view access to the recording; a group tag needs the
  group rule of group_tag_apply_error (membership, the recording's owner or
  a group admin, edit access; #578, #579) and, on another user's recording,
  re-share permission, since a group tag shares the recording.
- share_scope_refusal: the 403 for an API token without the share scope
  when the tags would share the recording, now or when processing
  completes (mailr spec section 8).
- tag_remove_error: whether a user may take a tag off one recording: a
  personal tag by its owner with view access, a group tag by the group rule
  (without re-share permission: a removal shares nothing), and any group tag
  by the recording's owner, member of the group or not. A group tag can
  share the owner's recording with a group the owner is not in, and the
  owner may always end that. Only the owner takes off a tag that decides how
  long the recording is kept.
- attach_tags: the only writer of new RecordingTag rows. It appends after the
  recording's last tag, sets added_at and applied_by_owner (only a tag the
  owner put on takes part in the retention, src/services/retention.py),
  skips tags already on the recording and applies the group-tag shares (src/services/tag_sharing.py). A
  recording that is not completed yet gets those shares when processing
  completes (apply_team_tag_auto_shares in src/tasks/processing.py).
- detach_tags: the only remover of single RecordingTag rows. It ends the
  shares the removed tags gave, unless another reason still gives them
  (drop_stale_auto_shares in src/services/auto_shares.py).
- drop_recipient_tags: a recipient's personal tags leave the recording when
  the share ends. The flush listener of src/services/recording_changes.py
  calls it for every ended share.

Callers check the rules first and keep their own response codes; attach_tags
and detach_tags check nothing.
"""

from datetime import datetime

from sqlalchemy import func

from src.services.recording_access import KEEPING, PERSONAL_TAG, UNSHARE_GROUP, can, is_owner
from src.database import db


def tag_use_error(user_id, tag):
    """Why the user with user_id may not use tag on any recording, as an error key, or None."""
    from src.models import GroupMembership
    if tag is None:
        return 'tag_not_found'
    if tag.group_id:
        member = GroupMembership.query.filter_by(group_id=tag.group_id, user_id=user_id).first()
        return None if member else 'tag_access_denied'
    return None if tag.user_id == user_id else 'personal_tag_apply_own_only'


def tag_apply_error(user, recording, tag):
    """Why user may not put tag on recording, as an error key, or None.

    Keys: tag_not_found, tag_access_denied, personal_tag_apply_own_only,
    group_tag_apply_restricted, group_tag_apply_denied,
    recording_share_denied and, for a personal tag on a recording the user cannot see, recording_not_found.
    Access to the recording is recording_access's.
    """
    from src.services.tag_sharing import group_tag_apply_error
    error = tag_use_error(user.id, tag)
    if error:
        return error
    if tag.group_id:
        return group_tag_apply_error(recording, tag.group_id, user, everyone=bool(tag.auto_share_on_apply))
    if not can(user, recording, PERSONAL_TAG):
        return 'recording_not_found'
    return None


REMOVE_ERRORS = {
    'personal_tag_apply_own_only': 'personal_tag_remove_own_only',
    'group_tag_apply_restricted': 'group_tag_remove_restricted',
    'group_tag_apply_denied': 'group_tag_remove_denied',
}


def tag_remove_error(user, recording, tag):
    """Why user may not take tag off recording, as an error key, or None.

    A personal tag comes off by its owner with view access, a group tag by a
    member who owns the recording or administers the group, with edit
    access. The recording's owner takes off any group tag, also of a group
    the owner is not in, since such a tag shares the owner's recording with
    that group. Nobody else takes off a tag that protects the recording from
    deletion or sets how long it is kept. Another user's personal tag stays
    its owner's to remove. Keys: tag_not_found, tag_access_denied,
    personal_tag_remove_own_only, group_tag_remove_restricted,
    group_tag_remove_denied and recording_not_found.
    """
    if tag is not None and tag.group_id and can(user, recording, UNSHARE_GROUP):
        return None
    if tag is not None and tag.group_id:
        from src.services.retention import tag_decides_retention
        from src.services.tag_sharing import group_tag_manage_error
        error = tag_use_error(user.id, tag) or group_tag_manage_error(recording, tag.group_id, user)
        if error is None and not can(user, recording, KEEPING) and tag_decides_retention(recording, tag):
            error = 'group_tag_apply_denied'
    else:
        error = tag_apply_error(user, recording, tag)
    return REMOVE_ERRORS.get(error, error)


def tags_that_share(tags, *, recording=None, owner_id=None, user_id=None, sharing_enabled=None):
    """The tags among tags that would share the recording with someone.

    With recording, tags already on it are left out, except when user_id, who
    puts them on, owns the recording: a group tag then shares it by the
    current settings (adopt_tag). A recording still processing counts as
    completed (its shares come when processing completes). Without recording (an upload not stored yet), owner_id is
    the owner the recording will have.
    """
    from src.models import RecordingTag
    from src.services.tag_sharing import group_share_members, readded_targets, share_targets
    present = set()
    if recording is not None and recording.id is not None:
        present = {tag_id for (tag_id,) in db.session.query(RecordingTag.tag_id)
                   .filter(RecordingTag.recording_id == recording.id)}
    sharing = []
    for tag in tags:
        if tag is None:
            continue
        if tag.id in present:
            targets = readded_targets(recording, tag, sharing_enabled=sharing_enabled) \
                if is_owner(recording, user_id) else []
        elif recording is not None:
            targets = share_targets(recording, tag, require_completed=False, sharing_enabled=sharing_enabled)
        else:
            targets = [m for m in group_share_members(tag, sharing_enabled=sharing_enabled)
                       if m.user_id != owner_id]
        if targets:
            sharing.append(tag)
    return sharing


def share_scope_refusal(tags, *, recording=None, owner_id=None, sharing_enabled=None):
    """The 403 insufficient_scope response when the request's API token lacks
    the share scope and one of tags would share the recording, else None.

    Session requests and full-access tokens always pass. Nothing has been
    changed when the caller returns the refusal.
    """
    from src.utils.token_auth import current_api_token, scope_error_response
    token = current_api_token()
    if token is None or token.scope_set is None or 'share' in token.scope_set:
        return None
    if tags_that_share(tags, recording=recording, owner_id=owner_id, user_id=token.user_id,
                       sharing_enabled=sharing_enabled):
        return scope_error_response({'share'}, token)
    return None


def attach_tags(recording, tags, *, by_owner, sharing_enabled=None, level=None):
    """Put tags on recording in the given order, after its last tag (no commit).

    A tag already on the recording, or repeated in tags, is skipped; when the
    owner puts on a tag that is there already, adopt_tag applies. Each new row
    gets added_at and the tag's share settings of this moment (share_level),
    and a group tag shares the recording as apply_tag_shares says. Returns the tags added. by_owner: whether the
    recording's owner puts the tags on; it is stored with each row. level: whom
    the tag shared the source of a copy with (share_level_on), instead of the
    settings of this moment.
    sharing_enabled is the caller's ENABLE_INTERNAL_SHARING (None reads
    src.app's).
    """
    from src.models import RecordingTag
    from src.services.auto_shares import lift_limits, share_level
    from src.services.tag_sharing import apply_tag_shares
    present = {tag_id for (tag_id,) in db.session.query(RecordingTag.tag_id)
               .filter(RecordingTag.recording_id == recording.id)}
    order = db.session.query(func.max(RecordingTag.order)).filter(
        RecordingTag.recording_id == recording.id).scalar() or 0
    now = datetime.utcnow()
    added = []
    for tag in tags:
        if tag is None or tag.id in present:
            if tag is not None and by_owner:
                adopt_tag(recording, tag, sharing_enabled=sharing_enabled)
            continue
        present.add(tag.id)
        order += 1
        if by_owner:
            lift_limits(recording, tag)
        db.session.add(RecordingTag(recording_id=recording.id, tag_id=tag.id, order=order, added_at=now,
                                    applied_by_owner=by_owner,
                                    share_level=share_level(tag) if level is None else level))
        apply_tag_shares(recording, tag, sharing_enabled=sharing_enabled)
        added.append(tag)
    return added


def adopt_tag(recording, tag, sharing_enabled=None):
    """The recording's owner puts a tag on it that it has already (no commit).
    Returns whether that changed anything.

    The tag is the owner's from now on, whoever had put it there, and takes
    part in the retention. A group tag shares the recording by its current
    settings, also when they gave less when the tag was put on, and with the
    members whose access the owner had lowered.
    """
    from src.models import RecordingTag
    from src.services.auto_shares import drop_stale_auto_shares, lift_limits, share_level
    from src.services.tag_sharing import apply_tag_shares
    row = db.session.get(RecordingTag, (recording.id, tag.id))
    if row is None:
        return False
    level = share_level(tag)
    changed = not row.applied_by_owner or (row.share_level is not None and row.share_level != level)
    row.applied_by_owner = True
    row.share_level = level
    if lift_limits(recording, tag):
        drop_stale_auto_shares(recording_ids=[recording.id])  # gives editing back to the group's admins
        changed = True
    return apply_tag_shares(recording, tag, sharing_enabled=sharing_enabled) > 0 or changed


def detach_tags(recording, tags):
    """Take tags off recording (no commit); returns the tags taken off.

    A tag not on the recording is skipped. The shares a removed tag gave end,
    unless another group tag or the recording's group folder still gives
    them (#570, #582). The rows are deleted through the session, so the
    change counts as a change of the recording's tags (updated_at and the
    recording.updated webhook).
    """
    from src.models import RecordingTag
    from src.services.auto_shares import drop_stale_auto_shares
    wanted = {tag.id: tag for tag in tags if tag is not None}
    if not wanted:
        return []
    rows = RecordingTag.query.filter(RecordingTag.recording_id == recording.id,
                                     RecordingTag.tag_id.in_(list(wanted))).all()
    for row in rows:
        db.session.delete(row)
    if rows:
        drop_stale_auto_shares(recording_ids=[recording.id])
    removed = {row.tag_id for row in rows}
    return [tag for tag_id, tag in wanted.items() if tag_id in removed]


def drop_recipient_tags(session, recording_id, user_id):
    """Take a former recipient's personal tags off a recording (no flush).

    Nobody else sees those tags, so they would stay on the owner's recording
    with no one able to remove them. For the flush listener: session is the
    session that ends the share.
    """
    from src.models import Recording, RecordingTag, Tag
    if is_owner(session.get(Recording, recording_id), user_id):
        return
    for row in session.query(RecordingTag).join(Tag, RecordingTag.tag_id == Tag.id).filter(
            RecordingTag.recording_id == recording_id, Tag.group_id.is_(None), Tag.user_id == user_id):
        session.delete(row)
