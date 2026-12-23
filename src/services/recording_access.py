"""Who may do what with a recording, in one place.

Every route, service and background task that asks "may user U cause effect E
on recording R" or "which recordings may U see" asks this module. EFFECTS
below is the one table of effects: for each, who may cause it, the scope an
API token with limited scopes needs, and the setting that applies. decide()
reads it; can(), find(), resolve(), authorized() and allowed_ids() are its
short forms. An effect that is not in the table raises RuntimeError.
tests/test_access_owner.py keeps other modules from growing checks of their
own, and tests/test_effect_coverage.py runs every route and fails when one
changes or reads a recording without asking for the effect.

The rules:

- The owner may cause every effect; deleting also needs may_delete_recordings.
- A user with an InternalShare of the recording, while internal sharing is
  on, is a viewer; an editor with the share's can_edit, a resharer with its
  can_reshare. Manual, group tag and group folder shares are all
  InternalShare rows; those a group tag or folder gives the admins of the
  group are created with can_edit, and nothing else gives a group admin more
  than the share says.
- A site admin has no other rights over a recording, with one exception:
  through API v1 an admin may delete any recording (DELETE with channel API),
  also one without an owner (#581). The jobs of others are an admin's too.
- Anyone else may do nothing.

An action with several effects asks for each: a group tag needs GROUP_TAG and,
since it shares the recording, SHARE_GROUP.

Status codes: a recording the user may not VIEW answers like a missing id
(404), so its existence does not leak. A recording the user may VIEW but
not act on answers 403. decide() returns which of the two applies.

Lists: a recording appears in a user's lists, Shared with me and the
search and Inquire scope when the user owns it, or it is shared with the
user and has a transcript, or its run is past the transcription
(listed_condition, shared_recording_listed). A shared recording is hidden
from recipients only before its first transcript: while its status is in
TRANSCRIPT_NOT_READY_STATUSES, it holds no transcript and it never
completed (completed_at). Any reprocess, a transcription one too, keeps it
listed. It can still be opened by id.
"""

from typing import Callable, NamedTuple, Optional

from src.database import db

# decide() answers None, or why not: the route answers 404 for NOT_FOUND, and
# 403 for DENIED and for NOT_ALLOWED (the setting of the effect is off).
NOT_FOUND = 'not_found'
DENIED = 'denied'
NOT_ALLOWED = 'not_allowed'
NOT_OWNER = 'not_owner'     # delete_refusal()

# Where a request comes from (the channel of decide())
WEB = 'web'
API = 'api'

# List scopes of API v1 (mailr spec G4)
SCOPES = ('own', 'shared', 'all')


# --- who may cause an effect --------------------------------------------------
# Each takes the AccessContext and the facts of the question.

def owner(access, facts):
    return access.owner


def viewer(access, facts):
    return access.may_view


def editor(access, facts):
    return access.can_edit


def resharer(access, facts):
    return access.can_reshare


def owner_or_api_admin(access, facts):
    return access.owner or (facts['channel'] == API and bool(getattr(access.user, 'is_admin', False)))


def share_maker(access, facts):
    """The person who made facts['share'] by hand."""
    share = facts['share']
    return share.owner_id == _user_id(access.user) and (share.source_type or 'manual') == 'manual'


def share_maker_or_owner(access, facts):
    return share_maker(access, facts) or access.owner


def job_starter(access, facts):
    """The person who started facts['job'], or a full administrator."""
    return facts['job'].user_id == _user_id(access.user) or bool(getattr(access.user, 'is_admin', False))


def may_delete_recordings(user):
    """Whether user may delete their own recordings at all (the
    users_can_delete setting, read by recording_deletion)."""
    from src.services import recording_deletion
    return bool(user.is_admin) or recording_deletion.users_can_delete()


# --- the effects --------------------------------------------------------------

class Rule(NamedTuple):
    who: Callable
    scope: Optional[str]                    # None: no route for a token with limited scopes
    setting: Optional[Callable] = None      # asked with the user, when who allows it


VIEW = 'view'
PLAY = 'play'
ASK_MODEL = 'ask_model'
OWN_STATE = 'own_state'
PERSONAL_TAG = 'personal_tag'
EDIT = 'edit'
NAME_SPEAKERS = 'name_speakers'
ORDER_TAGS = 'order_tags'
DELETE_EVENT = 'delete_event'
REPROCESS = 'reprocess'
RESET = 'reset'
SEE_TRIM = 'see_trim'
TRIM = 'trim'
OWN_JOB = 'own_job'
END_JOB = 'end_job'
SEE_SHARES = 'see_shares'
SHARE_USER = 'share_user'
CHANGE_SHARE = 'change_share'
LOWER_SHARE = 'lower_share'
GROUP_TAG = 'group_tag'
SHARE_GROUP = 'share_group'
UNSHARE_GROUP = 'unshare_group'
PUBLIC_LINK = 'public_link'
MOVE = 'move'
KEEPING = 'keeping'
ADD_FILE = 'add_file'
REMOVE_FILE = 'remove_file'
MERGE = 'merge'
INDEX = 'index'
DELETE_AUDIO = 'delete_audio'
DELETE = 'delete'
# Not yet split into the effects above
RESHARE = 'reshare'
OWN = 'own'

EFFECTS = {
    # Read
    VIEW: Rule(viewer, 'read'),             # the recording and what was made from it: exports, events, status
    PLAY: Rule(viewer, 'read'),             # the audio or video and its peaks
    ASK_MODEL: Rule(viewer, 'process'),     # chat, and names the model suggests
    # One's own state on it
    OWN_STATE: Rule(viewer, 'write'),       # inbox, star, archive, and one's own notes
    PERSONAL_TAG: Rule(viewer, 'write'),    # put on or take off a tag of one's own
    # Edit
    EDIT: Rule(editor, 'write'),            # title, participants, date, summary, transcript, references
    NAME_SPEAKERS: Rule(editor, 'write'),
    ORDER_TAGS: Rule(editor, 'write'),
    DELETE_EVENT: Rule(editor, 'delete'),
    REPROCESS: Rule(editor, 'process'),     # a new transcription, summary, title or translation
    RESET: Rule(editor, 'process'),         # the status of a stuck or failed recording
    SEE_TRIM: Rule(editor, None),           # how the newest trim went
    TRIM: Rule(owner, None),
    # Jobs (src/services/job_actions.py)
    OWN_JOB: Rule(job_starter, 'process'),  # retry, cancel or remove a job
    END_JOB: Rule(owner, 'process'),        # cancel or remove a job somebody else started on it
    # Share
    SEE_SHARES: Rule(resharer, 'share'),
    SHARE_USER: Rule(resharer, 'share'),    # within grantable_permissions
    CHANGE_SHARE: Rule(share_maker, 'share'),
    LOWER_SHARE: Rule(share_maker_or_owner, 'share'),   # turn a flag off, or end the share
    GROUP_TAG: Rule(editor, 'write'),       # put on or take off (src/services/tag_sharing.py)
    SHARE_GROUP: Rule(resharer, 'share'),   # by a group tag or folder
    UNSHARE_GROUP: Rule(owner, 'write'),    # take off any group tag, leave any group folder
    PUBLIC_LINK: Rule(owner, 'share'),
    # Place and keep
    MOVE: Rule(editor, 'write'),            # into or out of a folder (src/services/folder_assign.py)
    KEEPING: Rule(owner, 'delete'),         # how long it is kept; the scope when it is kept less
    # Own and delete
    ADD_FILE: Rule(owner, 'write'),
    REMOVE_FILE: Rule(owner, 'delete'),
    MERGE: Rule(owner, 'write'),
    INDEX: Rule(owner, None),               # process its chunks for the search
    DELETE_AUDIO: Rule(owner, 'delete', may_delete_recordings),
    DELETE: Rule(owner_or_api_admin, 'delete', may_delete_recordings),
    RESHARE: Rule(resharer, 'share'),
    OWN: Rule(owner, None),
}


def rule_of(effect):
    """The Rule of an effect; an effect that is not in the table is an error."""
    try:
        return EFFECTS[effect]
    except KeyError:
        raise RuntimeError(f'unknown effect {effect!r}') from None


def scope_refusal(effect, causes=True):
    """The 403 when the request has the effect and its API token lacks the
    scope of the effect, else None. Sessions and full tokens pass.

    For an effect that depends on what the request asks for, so that the route
    cannot declare its scope with require_scope. causes: whether the request
    has the effect, or a function that finds out, called only for a token
    without the scope. The caller rolls back on a refusal.
    """
    from src.utils.token_auth import missing_scope_refusal
    answer = missing_scope_refusal(rule_of(effect).scope)
    if answer is None or not (causes() if callable(causes) else causes):
        return None
    return answer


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


# --- one recording ------------------------------------------------------------

_UNREAD = object()


class AccessContext:
    """One user's resolved access to one recording.

    Ownership and the user's InternalShare are read once; every access
    question about the same recording afterwards reuses them. ``share`` is
    the InternalShare row only while internal sharing is on, as share_of().
    """

    __slots__ = ('_share', 'owner', 'recording', 'user')

    def __init__(self, recording, user, share=_UNREAD):
        self.recording = recording
        self.user = user
        self.owner = is_owner(recording, user)
        self._share = share

    @property
    def share(self):
        if self._share is _UNREAD:
            self._share = None if self.owner else share_of(self.recording, self.user)
        return self._share

    @property
    def may_view(self):
        return self.owner or self.share is not None

    @property
    def can_edit(self):
        return self.owner or bool(self.share is not None and self.share.can_edit)

    @property
    def can_reshare(self):
        return self.owner or bool(self.share is not None and self.share.can_reshare)

    def _refused(self, effect, channel, facts):
        """None, DENIED or NOT_ALLOWED; whether the user sees the recording is left open."""
        rule = rule_of(effect)
        if _user_id(self.user) is None or not rule.who(self, {**facts, 'channel': channel}):
            return DENIED
        if rule.setting is not None and not (
                facts['may_delete'] if 'may_delete' in facts else rule.setting(self.user)):
            return NOT_ALLOWED
        return None

    def may(self, effect, channel=WEB, **facts):
        """Whether decide() allows it, with no query when only the owner may."""
        return self._refused(effect, channel, facts) is None

    def decide(self, effect, channel=WEB, **facts):
        """None, or NOT_FOUND, DENIED or NOT_ALLOWED: see decide()."""
        why = self._refused(effect, channel, facts)
        return NOT_FOUND if why == DENIED and not self.may_view else why


def decide(user, recording, effect, channel=WEB, **facts):
    """None when user may cause effect on recording, else why not.

    NOT_FOUND for a missing recording or one the user may not VIEW (the
    route answers 404); DENIED for one the user may view but not act on
    (403); NOT_ALLOWED when the setting of the effect is off (403).
    channel: API for a request through API v1 (only DELETE reads it).
    facts: share for CHANGE_SHARE and LOWER_SHARE, job for OWN_JOB, and
    may_delete, may_delete_recordings(user), when the caller has it already.
    """
    return AccessContext(recording, user).decide(effect, channel, **facts)


def can(user, recording, effect, channel=WEB, **facts):
    """Whether decide() allows it, with no query when only the owner may."""
    return AccessContext(recording, user).may(effect, channel, **facts)


def resolve(recording_id, user, effect=VIEW, channel=WEB, *, load_options=None):
    """(AccessContext, decide()) for a recording id.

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
    return context, context.decide(effect, channel)


def find(recording_id, user, effect=VIEW, channel=WEB):
    """(recording, decide()) for a recording id.

    The recording is returned with DENIED too, so a route can name it;
    with NOT_FOUND it is None.
    """
    context, why = resolve(recording_id, user, effect, channel)
    return (None if why == NOT_FOUND else context.recording), why


def authorized(recording_id, user, effect, denied='permission_denied', *, missing='recording_not_found',
               not_allowed=None, channel=WEB, load_options=None):
    """(recording, None), or (None, the answer of the route) for a recording id.

    denied, missing and not_allowed are the api_error() keys of the route for
    DENIED (403), NOT_FOUND (404) and NOT_ALLOWED (403).
    """
    from flask import jsonify
    from src.utils.localization import api_error
    context, why = resolve(recording_id, user, effect, channel, load_options=load_options)
    if why is None:
        return context.recording, None
    key, status = {NOT_FOUND: (missing, 404), DENIED: (denied, 403), NOT_ALLOWED: (not_allowed, 403)}[why]
    return None, (jsonify(api_error(key)), status)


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
    has; anyone else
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

def delete_refusal(user, recording, *, via_api, allowed=None):
    """None when user may delete recording, else NOT_OWNER or NOT_ALLOWED.

    allowed: may_delete_recordings(user), when the caller has it already.
    """
    facts = {} if allowed is None else {'may_delete': allowed}
    context = AccessContext(recording, user)
    if context.may(DELETE, API if via_api else WEB, **facts):
        return None
    return NOT_ALLOWED if context.may(DELETE, API if via_api else WEB, may_delete=True) else NOT_OWNER


def deletable_recording(recording_id, user, *, via_api):
    """The recording a delete route may look at, or None (the route's 404)."""
    return find(recording_id, user, DELETE, API if via_api else WEB)[0]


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
    """The ids among recordings that user may EDIT, with one query at most (D#483).

    share_map: {recording_id: InternalShare} of the user's shares of these
    recordings, when the caller has it (shares_of).
    """
    editable = {r.id for r in recordings if is_owner(r, user)}
    if not sharing_enabled():
        return editable
    needed = [r.id for r in recordings if r.id not in editable]
    if share_map is None:
        share_map = shares_of(user, needed)
    return editable | {rid for rid in needed if rid in share_map and share_map[rid].can_edit}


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
