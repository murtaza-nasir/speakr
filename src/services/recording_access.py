"""Who may do what with a recording, in one place.

Every route, service and background task that asks "may user U do action A
on recording R" or "which recordings may U see" asks this module. The web
routes, API v1, the share routes, exports, chat, Inquire and Ambrose, the
speaker, tag, folder and event routes, and the queued jobs had their own
copies of these checks, and the copies disagreed (tests/test_access_owner.py
keeps other modules from growing new ones; tests/test_access_paths.py
asks every entry point the same question).

Actions:

    VIEW       read the recording and everything derived from it (detail,
               transcript, summary, audio, peaks, exports, chat, events,
               speakers, status); set one's own inbox, star and archive
               flags and one's own notes.
    EDIT       change the recording (metadata, transcript, speaker names,
               summary, events, tag order, folder, translation).
    REPROCESS  queue a new transcription, summary or title. The same people
               as EDIT.
    RESHARE    share the recording with other users and see its shares. An
               existing share is changed by share_control.
    OWN        what only the owner does: public links, removing the audio, a
               trim, the deletion exemption, managing attachments, chunk processing, merging.
    DELETE     delete the recording (see delete_refusal).

The rules:

- The owner may do everything; DELETE also needs may_delete_recordings.
- A user with an InternalShare of the recording, while internal sharing is
  on, may VIEW. EDIT and REPROCESS need the share's can_edit, or the user
  administers a group whose sharing group tag is on the recording. RESHARE
  needs the share's can_reshare. Manual, group tag and group folder shares
  are all InternalShare rows.
- A site admin has no other rights over a recording, with one exception:
  through API v1 an admin may delete any recording (DELETE with via_api),
  also one without an owner (#581).
- Anyone else may do nothing.

Status codes: a recording the user may not VIEW answers like a missing id
(404), so its existence does not leak. A recording the user may VIEW but
not act on answers 403. find() returns which of the two applies.

Lists: a recording appears in a user's lists, Shared with me and the
search and Inquire scope when the user owns it, or it is shared with the
user and has a transcript, or its run is past the transcription
(listed_condition, shared_recording_listed). A shared recording is hidden
from recipients only before its first transcript: while its status is in
TRANSCRIPT_NOT_READY_STATUSES, it holds no transcript and it never
completed (completed_at). Any reprocess, a transcription one too, keeps it
listed. It can still be opened by id.
"""

from src.database import db

VIEW = 'view'
EDIT = 'edit'
REPROCESS = 'reprocess'
RESHARE = 'reshare'
OWN = 'own'
DELETE = 'delete'
ACTIONS = (VIEW, EDIT, REPROCESS, RESHARE, OWN, DELETE)

# find() refusals: the route answers 404 for NOT_FOUND, 403 for DENIED.
NOT_FOUND = 'not_found'
DENIED = 'denied'

# delete_refusal() answers
NOT_OWNER = 'not_owner'
NOT_ALLOWED = 'not_allowed'

# List scopes of API v1 (mailr spec G4)
SCOPES = ('own', 'shared', 'all')


def sharing_enabled():
    """Whether internal sharing is on (hot setting enable_internal_sharing)."""
    # src.app serves the hot setting through system_settings.module_attributes;
    # tests pin it there.
    from src import app as app_module
    return bool(app_module.ENABLE_INTERNAL_SHARING)


def _user_id(user):
    if user is None:
        return None
    if isinstance(user, int):
        return user
    return getattr(user, 'id', None)


def is_owner(recording, user):
    """Whether user (a User or a user id) owns recording.

    A recording without an owner is nobody's.
    """
    uid = _user_id(user)
    return recording is not None and uid is not None and recording.user_id is not None \
        and recording.user_id == uid


# --- shares -------------------------------------------------------------------

def share_of(recording, user):
    """The user's InternalShare of recording, or None (also while sharing is off)."""
    from src.models import InternalShare
    uid = _user_id(user)
    if recording is None or uid is None or is_owner(recording, uid) or not sharing_enabled():
        return None
    return InternalShare.query.filter_by(recording_id=recording.id, shared_with_user_id=uid).first()


def shares_of(user, recording_ids):
    """{recording id: InternalShare} of the user's shares among recording_ids.

    Rows are returned whatever the sharing setting: a page that lists them
    applies the setting through the access functions.
    """
    from src.models import InternalShare
    uid = _user_id(user)
    ids = [rid for rid in recording_ids if rid is not None]
    if uid is None or not ids:
        return {}
    return {s.recording_id: s for s in InternalShare.query.filter(
        InternalShare.recording_id.in_(ids), InternalShare.shared_with_user_id == uid)}


def _group_admin_recording_ids(user_id, recording_ids):
    """The ids among recording_ids that carry a sharing group tag of a group
    the user administers: such an admin may edit them."""
    from src.models import GroupMembership, RecordingTag, Tag
    if not recording_ids:
        return set()
    return {rid for (rid,) in db.session.query(RecordingTag.recording_id).join(
        Tag, RecordingTag.tag_id == Tag.id
    ).join(
        GroupMembership, Tag.group_id == GroupMembership.group_id
    ).filter(
        RecordingTag.recording_id.in_(list(recording_ids)),
        GroupMembership.user_id == user_id,
        GroupMembership.role == 'admin',
        Tag.group_id.isnot(None),
        db.or_(Tag.auto_share_on_apply == True, Tag.share_with_group_lead == True)  # noqa: E712
    ).distinct()}


def _share_may_edit(recording, user_id, share):
    return bool(share.can_edit) or recording.id in _group_admin_recording_ids(user_id, [recording.id])


# --- one recording ------------------------------------------------------------

class AccessContext:
    """One user's resolved access to one recording.

    Ownership and the user's InternalShare are read once; every access
    question about the same recording afterwards reuses them. ``share`` is
    the InternalShare row only while internal sharing is on, as share_of().
    """

    __slots__ = ('_can_edit', '_share', '_share_resolved', 'owner', 'recording', 'user')

    def __init__(self, recording, user):
        self.recording = recording
        self.user = user
        self.owner = is_owner(recording, user)
        self._share = None
        self._share_resolved = False
        self._can_edit = None

    @property
    def share(self):
        if not self._share_resolved:
            self._share = None if self.owner else share_of(self.recording, self.user)
            self._share_resolved = True
        return self._share

    @property
    def may_view(self):
        return self.owner or self.share is not None

    @property
    def can_edit(self):
        if self.owner:
            return True
        if self._can_edit is None:
            share = self.share
            self._can_edit = bool(share is not None and _share_may_edit(
                self.recording, _user_id(self.user), share))
        return self._can_edit

    @property
    def can_reshare(self):
        return self.owner or bool(self.share is not None and self.share.can_reshare)

    def decide(self, action, via_api=False):
        """(may view, may do action) for a recording that exists."""
        if self.user is None or _user_id(self.user) is None:
            return False, False
        recording = self.recording
        owner = self.owner
        share = None if owner else self.share
        may_view = owner or share is not None
        if action == DELETE:
            return may_view, delete_refusal(self.user, recording, via_api=via_api) is None
        if action == VIEW or owner:
            return may_view, may_view
        if action == OWN or share is None:
            return may_view, False
        if action in (EDIT, REPROCESS):
            return True, self.can_edit
        return True, bool(share.can_reshare)  # RESHARE

    def refusal(self, action, via_api=False):
        """NOT_FOUND or DENIED when the action is refused, else None."""
        if action not in ACTIONS:
            raise ValueError(f'unknown action {action!r}')
        if self.recording is None:
            return NOT_FOUND
        may_view, may_act = self.decide(action, via_api)
        if may_act:
            return None
        if not may_view and not (action == DELETE and via_api and getattr(self.user, 'is_admin', False)):
            return NOT_FOUND
        return DENIED


def resolve(recording_id, user, action=VIEW, *, via_api=False, load_options=None):
    """(AccessContext, refusal) for a recording id.

    The recording is read once, with load_options when given (the detail
    view loads tags, folder and events in that query). The context keeps
    the ownership and share answer for further access checks of the same
    request.
    """
    from src.models import Recording
    if recording_id is None:
        recording = None
    elif load_options:
        recording = db.session.get(Recording, recording_id, options=load_options)
    else:
        recording = db.session.get(Recording, recording_id)
    context = AccessContext(recording, user)
    return context, context.refusal(action, via_api=via_api)


def _decide(user, recording, action, via_api=False):
    """(may view, may do action) for a recording that exists."""
    return AccessContext(recording, user).decide(action, via_api=via_api)


def can(user, recording, action, *, via_api=False):
    """Whether user may do action on recording (see the module docstring).

    via_api: the request came through API v1 (only DELETE reads it).
    """
    if action not in ACTIONS:
        raise ValueError(f'unknown action {action!r}')
    if recording is None:
        return False
    return _decide(user, recording, action, via_api)[1]


def refusal(user, recording, action, *, via_api=False):
    """None when user may do action on recording, else NOT_FOUND or DENIED.

    NOT_FOUND for a missing recording or one the user may not VIEW (the
    route answers 404); DENIED for one the user may view but not act on
    (403). An admin deleting through the API finds every recording.
    """
    if action not in ACTIONS:
        raise ValueError(f'unknown action {action!r}')
    if recording is None:
        return NOT_FOUND
    may_view, may_act = _decide(user, recording, action, via_api)
    if may_act:
        return None
    if not may_view and not (action == DELETE and via_api and getattr(user, 'is_admin', False)):
        return NOT_FOUND
    return DENIED


def find(recording_id, user, action=VIEW, *, via_api=False):
    """(recording, refusal) for a recording id: refusal as in refusal().

    The recording is returned with DENIED too, so a route can name it;
    with NOT_FOUND it is None.
    """
    context, why = resolve(recording_id, user, action, via_api=via_api)
    return (None if why == NOT_FOUND else context.recording), why


def has_recording_access(recording, user, require_edit=False, require_reshare=False):
    """The older form of can(): VIEW, and EDIT with require_edit, RESHARE
    with require_reshare."""
    if recording is None or user is None or _user_id(user) is None:
        return False
    context = AccessContext(recording, user)
    if context.owner:
        return True
    share = context.share
    if share is None:
        return False
    if require_edit and not context.can_edit:
        return False
    if require_reshare and not share.can_reshare:
        return False
    return True


def grantable_from_share(share):
    """What the holder of share may grant on its recording: their own flags
    while the share lets them reshare, else nothing."""
    if share is None or not share.can_reshare:
        return {'can_edit': False, 'can_reshare': False}
    return {'can_edit': bool(share.can_edit), 'can_reshare': True}


def grantable_permissions(recording, user):
    """The most user may grant when sharing recording: {'can_edit', 'can_reshare'}.

    The owner may grant both; a recipient who may reshare what their share
    has (the share's own flags, not the group-admin edit rule); anyone else
    nothing.
    """
    if is_owner(recording, user):
        return {'can_edit': True, 'can_reshare': True}
    from src.models import InternalShare
    uid = _user_id(user)
    share = None if uid is None else InternalShare.query.filter_by(
        recording_id=recording.id, shared_with_user_id=uid).first()
    return grantable_from_share(share)


def reshare_refusal(recording, user, requested):
    """None when user may grant the requested flags ({'can_edit', 'can_reshare'}),
    else the server.apiError key."""
    if is_owner(recording, user):
        return None
    most = grantable_permissions(recording, user)
    if requested.get('can_edit', False) and not most['can_edit']:
        return 'reshare_edit_not_permitted'
    if requested.get('can_reshare', False) and not most['can_reshare']:
        return 'reshare_reshare_not_permitted'
    return None


# What someone may do to an existing share (share_control)
CHANGE = 'change'
LOWER = 'lower'


def share_control(user, recording, share):
    """What user may do to an internal share of recording, or None: nothing.

    CHANGE for the person who made the share by hand: turn its flags on, as far
    as reshare_refusal allows, and off, and end it. LOWER for the recording's
    owner, on every share, also one made by someone else or by a group tag or
    group folder: turn its flags off and end it.
    """
    uid = _user_id(user)
    if uid is None or share is None:
        return None
    if share.owner_id == uid and (share.source_type or 'manual') == 'manual':
        return CHANGE
    return LOWER if is_owner(recording, uid) else None


# --- deleting -----------------------------------------------------------------

def may_delete_recordings(user):
    """Whether user may delete their own recordings at all (the
    users_can_delete setting, read by recording_deletion)."""
    from src.services import recording_deletion
    return bool(user.is_admin) or recording_deletion.users_can_delete()


def delete_refusal(user, recording, *, via_api, allowed=None):
    """None when user may delete recording, else NOT_OWNER or NOT_ALLOWED.

    The owner may delete while users_can_delete is on (admins are not bound
    by it). Through API v1 an admin may delete any recording, also one
    without an owner. The web interface stays owner-only for admins too.
    allowed: may_delete_recordings(user), when the caller has it already.
    """
    if not is_owner(recording, user) and not (via_api and user.is_admin):
        return NOT_OWNER
    if not (may_delete_recordings(user) if allowed is None else allowed):
        return NOT_ALLOWED
    return None


def deletable_recording(recording_id, user, *, via_api):
    """The recording a delete route may look at, or None (the route's 404).

    Through the API an admin finds any recording; everyone else the
    recordings they may view.
    """
    recording, why = find(recording_id, user, VIEW)
    if why == NOT_FOUND and via_api and getattr(user, 'is_admin', False):
        from src.models import Recording
        return db.session.get(Recording, recording_id)
    return recording


# --- many recordings ----------------------------------------------------------

def viewable_recording_ids(recordings, user, share_map=None):
    """The ids among recordings that user may VIEW: owned or shared.

    One query at most for the shares of the recordings not owned (none when
    all are owned, or while internal sharing is off). share_map:
    {recording_id: InternalShare} of the user's shares, when the caller
    already has them (shares_of).
    """
    if _user_id(user) is None:
        return set()
    items = [r for r in recordings if r is not None]
    if not items:
        return set()
    viewable = {r.id for r in items if is_owner(r, user)}
    if not sharing_enabled():
        return viewable
    needed = [r.id for r in items if r.id not in viewable]
    if not needed:
        return viewable
    if share_map is None:
        share_map = shares_of(user, needed)
    return viewable | {rid for rid in needed if rid in share_map}


def editable_recording_ids(recordings, user, share_map=None):
    """The ids among recordings that user may EDIT, with one query in all for
    the group-admin rule (D#483).

    share_map: {recording_id: InternalShare} of the user's shares of these
    recordings, when the caller has it (shares_of).
    """
    editable = {r.id for r in recordings if is_owner(r, user)}
    if not sharing_enabled():
        return editable
    if share_map is None:
        share_map = shares_of(user, [r.id for r in recordings if r.id not in editable])
    needs_admin = []
    for recording in recordings:
        share = share_map.get(recording.id)
        if recording.id in editable or not share:
            continue
        if share.can_edit:
            editable.add(recording.id)
        else:
            needs_admin.append(recording.id)
    editable |= _group_admin_recording_ids(user.id, needs_admin)
    return editable


def owned_condition(user):
    """SQL condition on Recording: owned by user (a User or an id)."""
    from src.models import Recording
    return Recording.user_id == _user_id(user)


def not_owned_condition(user):
    """SQL condition on Recording: not owned by user."""
    from src.models import Recording
    return Recording.user_id != _user_id(user)


def visible_folder_condition(user):
    """SQL condition on Recording: its folder is one user sees on it.

    The owner sees the folder of a recording; anyone else only while it is
    the folder that shared the recording with them (the rule of
    recording_scope.visible_folder and src/services/library_labels.py).
    """
    from sqlalchemy import or_
    from src.models import InternalShare, Recording
    uid = _user_id(user)
    shared_through_folder = db.session.query(InternalShare.id).filter(
        InternalShare.recording_id == Recording.id,
        InternalShare.shared_with_user_id == uid,
        InternalShare.source_folder_id == Recording.folder_id).exists()
    return or_(Recording.user_id == uid, shared_through_folder)


def no_visible_folder_condition(user):
    """SQL condition on Recording: user sees no folder on it (folder "none").

    A shared recording in a folder that the user does not see counts as
    being in no folder, so the filter does not tell the two apart.
    """
    from sqlalchemy import not_, or_
    from src.models import Recording
    return or_(Recording.folder_id.is_(None), not_(visible_folder_condition(user)))


def _shared_ids_query(user_id):
    from src.models import InternalShare
    return db.session.query(InternalShare.recording_id).filter(InternalShare.shared_with_user_id == user_id)


def _listed_shared_condition():
    """SQL form of shared_recording_listed."""
    from sqlalchemy import and_, func, or_
    from src.models import Recording
    from src.models.recording_status import TRANSCRIPT_NOT_READY_STATUSES
    has_transcript = and_(Recording.transcription.isnot(None), func.length(Recording.transcription) > 0)
    return or_(Recording.status.notin_(TRANSCRIPT_NOT_READY_STATUSES), Recording.status.is_(None), has_transcript,
               Recording.completed_at.isnot(None))


def listed_condition(user, scope='all'):
    """SQL condition on Recording for the recordings user sees in a list.

    scope: own, shared or all (API v1, mailr spec G4). Shared means an
    InternalShare for the user on a recording of someone else that is
    listed (_listed_shared_condition); with internal sharing off it is
    empty and all equals own.
    """
    from sqlalchemy import and_, or_
    from src.models import Recording
    uid = _user_id(user)
    own = Recording.user_id == uid
    if scope == 'own' or not sharing_enabled():
        return own if scope != 'shared' else Recording.id.is_(None)
    shared = and_(Recording.id.in_(_shared_ids_query(uid)), Recording.user_id != uid,
                  _listed_shared_condition())
    return shared if scope == 'shared' else or_(own, shared)


# The older name, kept for the callers of recording_scope
scope_condition = listed_condition


def get_accessible_recording_ids(user_id):
    """The ids of the recordings listed for the user: listed_condition(all)."""
    from src.models import Recording
    return [rid for (rid,) in db.session.query(Recording.id).filter(listed_condition(user_id, 'all'))]


def received_shares_query(user):
    """Query of the InternalShare rows shared with user (for the share lists)."""
    from src.models import InternalShare
    return InternalShare.query.filter(InternalShare.shared_with_user_id == _user_id(user))


def shared_recording_listed(recording):
    """Whether a recording shared with someone appears in their lists
    (listed_condition): unless its status is in TRANSCRIPT_NOT_READY_STATUSES
    and it never had a transcript (none now, never completed)."""
    from src.models.recording_status import TRANSCRIPT_NOT_READY_STATUSES
    if recording is None:
        return False
    return (recording.status not in TRANSCRIPT_NOT_READY_STATUSES or bool(recording.transcription)
            or recording.completed_at is not None)


def recipient_ids(recording_id, session=None, *, any_setting=False):
    """The ids of the users who see recording_id through a share (not the
    owner). Empty while internal sharing is off, unless any_setting (the
    tombstones of a deleted recording). session: a session to read with (a
    flush hook or a worker)."""
    from src.models import InternalShare
    if not any_setting and not sharing_enabled():
        return []
    session = session or db.session
    return [uid for (uid,) in session.query(InternalShare.shared_with_user_id)
            .filter(InternalShare.recording_id == recording_id)]


def still_shared_ids(user_id, recording_ids):
    """The ids among recording_ids still shared with the user (any setting)."""
    from src.models import InternalShare
    if not recording_ids:
        return set()
    return {rid for (rid,) in db.session.query(InternalShare.recording_id).filter(
        InternalShare.shared_with_user_id == user_id, InternalShare.recording_id.in_(list(recording_ids)))}
