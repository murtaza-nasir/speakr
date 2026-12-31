"""
Sharing routes for public and internal recording shares.

This blueprint handles:
- Public sharing (shareable links)
- Internal sharing (user-to-user sharing)
- Share management (CRUD operations)
"""

import os
import json
from flask import Blueprint, abort, render_template, request, redirect, jsonify, current_app
from flask_login import login_required, current_user
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from src.services import recording_access
from src.services.auto_shares import VIEW_ONLY, limit_member, note_revoked
from src.services.recording_access import (
    CHANGE_LINK, CHANGE_SHARE, LOWER_SHARE, PUBLIC_LINK, SEE_SHARES, SHARE_USER, can, is_owner,
    owned_condition)
from src.api.access_http import authorized_response
from src.database import db
from src.models import Recording, Share, InternalShare, SharedRecordingState, User, Folder
from src.services import audit
from src.utils import md_to_html
from src.utils.route_errors import internal_error
from src.services.storage import get_storage_service
from src.services.public_shares import (active_share, link_includes_attachments, link_is_https,
                                        public_attachments_enabled, public_sharing_enabled, public_url,
                                        user_can_share_publicly)
from src.api.media_serving import recording_media_response, stale_media_redirect_response
from src.utils.mime import served_media_mime
from src.utils.log_filters import loggable_error, loggable_locator
from src.utils.localization import api_error, translate, request_language
from src.utils.request_body import flag_fields, json_body, json_object_body

# Configuration from environment
READABLE_PUBLIC_LINKS = os.environ.get('READABLE_PUBLIC_LINKS', 'false').lower() == 'true'

# Create blueprint
shares_bp = Blueprint('shares', __name__)

limiter = None

def init_shares_helpers(_limiter=None):
    """Initialize helper functions from app."""
    global limiter
    limiter = _limiter


from src.utils.rate_limit import make_rate_limit as _make_rate_limit

rate_limit = _make_rate_limit(lambda: limiter)


def public_transcript(transcription_str):
    """The transcript as the public share page receives it.

    A transcript stored as segments becomes
    ``{'speakers': [name, ...], 'segments': [[speaker, start, end, text], ...]}``,
    where ``speaker`` is an index into ``speakers`` (-1 for none) and the
    times are seconds or None. Only these four values of a segment leave the
    server, whatever else is stored with it. Any other transcript is
    ``{'text': str}``.

    One short row per segment keeps the page of a long recording small: the
    stored JSON, embedded as a string, was more than twice the size.
    """
    if not transcription_str:
        return {'text': ''}
    try:
        data = json.loads(transcription_str)
    except (json.JSONDecodeError, TypeError):
        return {'text': transcription_str}
    if not isinstance(data, list):
        return {'text': transcription_str}

    def seconds(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    speakers = {}
    segments = []
    for seg in data:
        if not isinstance(seg, dict):
            continue
        name = seg.get('speaker')
        name = name if isinstance(name, str) and name else None
        start = seg.get('start_time', seg.get('startTime'))
        end = seg.get('end_time', seg.get('endTime'))
        sentence = seg.get('sentence')
        segments.append([
            speakers.setdefault(name, len(speakers)) if name else -1,
            seconds(start), seconds(end),
            sentence if isinstance(sentence, str) else '',
        ])
    return {'speakers': list(speakers), 'segments': segments}


# --- Public Sharing Routes ---

# The translation namespaces the public share page reads, so a visitor with
# only a link does not receive the other 90-odd namespaces of the catalogue.
# Derived from the page and everything it loads: templates/share.html, its
# includes (components/detail/_transcript-find.html, the transcript-turn slot
# of every UI theme), static/js/share-page.js and the modules that script
# imports (composables/transcript-view.js for noMatches, utils/toast.js for
# toast.dismiss, and the pure helpers that translate nothing). Every key was
# checked; the copy confirmations are passed from share-page.js to copy()
# rather than written inline as t('messages.…'), which is why messages is
# here. A new t('namespace.…') call on the page needs its namespace added.
SHARE_PAGE_I18N_NAMESPACES = frozenset({
    'attachments',
    'buttons',
    'common',
    'fileSize',
    'findReplace',
    'help',
    'messages',
    'notes',
    'sharePage',
    'speakerModal',
    'summary',
    'toast',
    'tooltips',
    'transcription',
})


def _audit_public_link(event, share):
    """An open or a play through a public link: one row per half hour, share
    and visitor. The public_id is the access secret and is never recorded."""
    audit.record(event, actor_kind='public_link', recording_id=share.recording_id,
                 recording_owner_id=share.user_id, details={'share_id': share.id},
                 dedup=audit.DEDUP_VIEW, dedup_extra=f's{share.id}{audit.stamp(share.created_at)}')


def _audit_internal_share(action, share, old=None, cascade=False, **actor):
    """share.internal.created, .changed or .revoked, in the transaction of the
    share. The caller commits. actor: actor_kind, where it is not the caller."""
    recording = db.session.get(Recording, share.recording_id)
    details = {'share_id': share.id}
    if action != 'revoked':
        details.update(can_edit=bool(share.can_edit), can_reshare=bool(share.can_reshare))
    if old is not None:
        details.update(old_can_edit=bool(old.get('can_edit')), old_can_reshare=bool(old.get('can_reshare')))
    if cascade:
        details['cascade'] = True
    audit.record_in_tx(f'share.internal.{action}', recording_id=share.recording_id,
                       recording_owner_id=recording.user_id if recording is not None else None,
                       target_user_id=share.shared_with_user_id, details=details, **actor)


def share_as_owner(recording, user_id, can_edit=False, can_reshare=False):
    """Share recording with user_id in the name of its owner, for a share that
    Speakr makes by itself (the recording of a meeting bot). The owner changes
    and ends it like one made by hand. The caller has checked that sharing is
    on. No commit."""
    share = _add_manual_share(recording.id, user_id, can_edit, can_reshare, granted_by=recording.user_id)
    db.session.flush()
    _audit_internal_share('created', share, actor_kind='system')
    return share


def revoke_share(share):
    """End an internal share and every share below it; no commit. Returns the
    number of shares that ended below it.

    CASCADE REVOCATION: every share below the user losing access, at any
    depth (#740). Each of those recipients reached the recording only
    through this chain, so none of them keeps access.
    """
    from src.services.ambrose_chats import delete_for_recording_recipient
    downstream = InternalShare.find_downstream_shares(share.recording_id, share.shared_with_user_id)
    for below in downstream:
        delete_for_recording_recipient(below.recording_id, below.shared_with_user_id, reason='share_revoked')
        _audit_internal_share('revoked', below, cascade=True)
        db.session.delete(below)
    delete_for_recording_recipient(share.recording_id, share.shared_with_user_id, reason='share_revoked')
    _audit_internal_share('revoked', share)
    db.session.delete(share)
    return len(downstream)


@shares_bp.route('/share/<string:public_id>', methods=['GET'])
def view_shared_recording(public_id):
    """View a publicly shared recording."""
    share = active_share(public_id)
    if share is None:
        abort(404)
    recording = share.recording
    _audit_public_link('share.public.opened', share)

    # Create a limited dictionary for the public view. templates/share.html
    # embeds it as JSON for static/js/share-page.js: nothing may be added here
    # that a person with only the link should not see.
    recording_data = {
        'public_id': share.public_id,
        'title': recording.title,
        'transcript': public_transcript(recording.transcription),
        'summary': md_to_html(recording.summary) if share.share_summary else None,
        'summary_raw': recording.summary if share.share_summary else None,
        'notes': md_to_html(recording.notes) if share.share_notes else None,
        'notes_raw': recording.notes if share.share_notes else None,
        'meeting_date': recording.meeting_date.isoformat() if recording.meeting_date else None,
        'mime_type': recording.mime_type,
        'audio_revision': recording.audio_revision,
        'audio_deleted_at': recording.audio_deleted_at.isoformat() if recording.audio_deleted_at else None,
        'audio_duration': recording.get_audio_duration()
    }

    if link_includes_attachments(share) and recording.attachments:
        recording_data['attachments'] = [item.to_dict() for item in recording.attachments]

    # The viewer's language for the embedded translations: their interface
    # language when signed in, otherwise the browser's Accept-Language.
    # With READABLE_PUBLIC_LINKS the transcript is also in the page as plain
    # HTML (in <noscript>), for readers that do not run the page's script.
    return render_template('share.html', recording=recording_data,
                           readable_mode=READABLE_PUBLIC_LINKS, user_language=request_language(),
                           i18n_namespaces=SHARE_PAGE_I18N_NAMESPACES)


@shares_bp.route('/share/audio/<string:public_id>')
def get_shared_audio(public_id):
    """Serve audio file for a publicly shared recording."""
    try:
        share = active_share(public_id)
        if share is None:
            abort(404)
        recording = share.recording
        if not recording or not recording.audio_path:
            return jsonify(api_error('recording_or_audio_not_found')), 404
        serve_mime = served_media_mime(recording.mime_type, recording.audio_path)
        delivery = get_storage_service().get_audio_delivery(
            recording.audio_path,
            download=False,
            mime_type=serve_mime,
            download_name=recording.original_filename,
            is_public=True,
        )
        if delivery.mode == 'redirect_url':
            # A range under an earlier revision is refused here (#707)
            rejection = stale_media_redirect_response(recording)
            if rejection is not None:
                return rejection
            _audit_public_link('share.public.media.played', share)
            return redirect(delivery.url, code=302)
        if not delivery.local_path or not os.path.exists(delivery.local_path):
            current_app.logger.error(f"Audio file of recording {recording.id} missing from server: {loggable_locator(recording.audio_path)}")
            return jsonify(api_error('audio_file_missing')), 404
        _audit_public_link('share.public.media.played', share)
        return recording_media_response(recording, delivery.local_path, serve_mime)
    except HTTPException:
        # Let abort(404) (and any other HTTP error) keep its real status —
        # an unknown public_id must stay a 404, not be masked as a 500.
        raise
    except Exception as e:
        current_app.logger.error(f"Error serving shared audio for public_id {public_id}: {loggable_error(e)}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@shares_bp.route('/api/recording/<int:recording_id>/share', methods=['GET'])
@login_required
def get_existing_share(recording_id):
    """Check if a share already exists for this recording."""
    # Public links are the owner's: a recording the user cannot see answers
    # 404, one the user sees through a share 403 (recording_access)
    recording, error = authorized_response(recording_id, current_user, PUBLIC_LINK, 'recording_share_denied',
                                  missing='recording_not_found_or_no_view')
    if error:
        return error

    existing_share = Share.query.filter_by(
        recording_id=recording.id,
        user_id=current_user.id
    ).order_by(Share.created_at.desc()).first()

    if existing_share:
        share_url = public_url(existing_share.public_id)
        return jsonify({
            'success': True,
            'exists': True,
            'share_url': share_url,
            'share': existing_share.to_dict()
        }), 200
    else:
        return jsonify({
            'success': True,
            'exists': False
        }), 200


@shares_bp.route('/api/recording/<int:recording_id>/share', methods=['POST'])
@login_required
@audit.emits('share.public.created', 'share.public.changed')
def create_share(recording_id):
    """Create a public share link for a recording."""
    # Check if public sharing is globally enabled
    if not public_sharing_enabled():
        return jsonify(api_error('public_sharing_disabled')), 403

    # Check if user has permission to create public shares
    if not current_user.can_share_publicly:
        return jsonify(api_error('public_share_not_permitted')), 403

    if not link_is_https():
        return jsonify(api_error('sharing_https_required')), 403

    recording, error = authorized_response(recording_id, current_user, PUBLIC_LINK, 'recording_share_denied',
                                  missing='recording_not_found_or_no_share')
    if error:
        return error

    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    # Flags, read like every other one: "false" is false (#665, #687)
    flags, flag_error = flag_fields(data, ('share_summary', 'share_notes', 'share_attachments', 'force_new'))
    if flag_error:
        return flag_error
    share_summary = flags.get('share_summary', True)
    share_notes = flags.get('share_notes', True)
    share_attachments = flags.get('share_attachments', False)
    if share_attachments and not public_attachments_enabled():
        return jsonify(api_error('public_attachments_disabled')), 403
    force_new = flags.get('force_new', False)

    # The web dialog sets the flags of a reused link to what it sent.
    from src.services.public_shares import get_or_create
    share, created, _ = get_or_create(recording, current_user, share_summary, share_notes,
                                      force_new=force_new, update_existing=True, share_attachments=share_attachments)
    if not created:
        share_url = public_url(share.public_id)
        return jsonify({
            'success': True,
            'share_url': share_url,
            'share': share.to_dict(),
            'existing': True,
            'message': translate('server.apiMessage.existingShareLinkUsed')
        }), 200

    share_url = public_url(share.public_id)

    return jsonify({
        'success': True,
        'share_url': share_url,
        'share': share.to_dict(),
        'existing': False
    }), 201


@shares_bp.route('/api/shares', methods=['GET'])
@login_required
def get_shares():
    """Get all public shares for the current user."""
    shares = Share.query.filter_by(user_id=current_user.id).order_by(Share.created_at.desc()).all()
    enabled = public_sharing_enabled()
    return jsonify([share.to_dict(sharing_enabled=enabled) for share in shares])


@shares_bp.route('/api/shares/overview', methods=['GET'])
@login_required
def get_shares_overview():
    """Everything the Shared Transcripts list shows (#416).

    The list predates internal sharing and showed public links only. It now
    has what the user shared (public links, and recordings shared with people
    and groups) and what was shared with them.

    The recordings, users, source tags and source folders of the shares are
    read once per list (D#483), with only the recording columns shown here.
    """
    from sqlalchemy import or_
    from sqlalchemy.orm import joinedload, selectinload
    folders = {}

    def _source(share):
        if share.source_type == 'group_tag' and share.source_tag is not None:
            return {'type': 'group_tag', 'name': share.source_tag.name}
        if share.source_type == 'group_folder' and share.source_folder_id:
            folder = folders.get(share.source_folder_id)
            return {'type': 'group_folder', 'name': folder.name if folder else None}
        return {'type': 'manual', 'name': None}

    def _internal(query):
        shares = (query
                  .options(selectinload(InternalShare.recording).load_only(
                               Recording.id, Recording.user_id, Recording.title, Recording.original_filename,
                               Recording.status),
                           joinedload(InternalShare.shared_with), joinedload(InternalShare.owner),
                           joinedload(InternalShare.source_tag))
                  .order_by(InternalShare.created_at.desc(), InternalShare.id.desc()).all())
        wanted = {s.source_folder_id for s in shares
                  if s.source_type == 'group_folder' and s.source_folder_id and s.source_folder_id not in folders}
        if wanted:
            folders.update({f.id: f for f in Folder.query.filter(Folder.id.in_(sorted(wanted)))})
        return shares

    sharing_enabled = public_sharing_enabled()
    public_links = [s.to_dict(sharing_enabled=sharing_enabled) for s in
                    Share.query.filter_by(user_id=current_user.id)
                    .options(selectinload(Share.recording).load_only(
                        Recording.id, Recording.title, Recording.audio_deleted_at))
                    .order_by(Share.created_at.desc(), Share.id.desc()).all()]
    shared_by_me, shared_with_me = [], []
    if _self.ENABLE_INTERNAL_SHARING:
        from src.services import user_lookup
        show_usernames = _self.SHOW_USERNAMES_IN_UI
        received = _internal(recording_access.received_shares_query(current_user))
        # What the user may grant on each recording, for changing a share's
        # permissions in place (D#517): everything on their own recordings,
        # their own flags on a recording shared with them.
        # Without re-share permission they can no longer grant anything.
        held = {s.recording_id: recording_access.grantable_from_share(s) for s in received}
        by_recording = {}
        # The shares the user made, and every share of the user's own recordings
        for share in _internal(InternalShare.query.join(InternalShare.recording).filter(
                or_(InternalShare.owner_id == current_user.id, owned_condition(current_user)))):
            recording = share.recording
            if recording is None:
                continue
            entry = by_recording.setdefault(recording.id, {
                'recording_id': recording.id,
                'recording_title': recording.title or recording.original_filename or f'#{recording.id}',
                'grantable': ({'can_edit': True, 'can_reshare': True} if is_owner(recording, current_user)
                              else held.get(recording.id, {'can_edit': False, 'can_reshare': False})),
                'recipients': [],
            })
            source = _source(share)
            entry['recipients'].append({
                'share_id': share.id,
                'user_id': share.shared_with_user_id,
                # With usernames hidden, the owner of the recording is given
                # its recipients, and a person who shared it onward is given
                # the people they added.
                'username': user_lookup.visible_username(
                    share.shared_with, show_usernames or _recipient_named(recording, share)),
                'can_edit': bool(share.can_edit),
                'can_reshare': bool(share.can_reshare),
                'source': source,
                'revocable': can(current_user, recording, LOWER_SHARE, share=share),
                **_change_options(recording, share),
                'created_at': share.created_at.isoformat() if share.created_at else None,
            })
        shared_by_me = list(by_recording.values())

        for share in received:
            recording = share.recording
            if recording is None:
                continue
            shared_with_me.append({
                'share_id': share.id,
                'recording_id': recording.id,
                'recording_title': recording.title or recording.original_filename or f'#{recording.id}',
                'owner_username': user_lookup.visible_username(share.owner, show_usernames),
                'can_edit': bool(share.can_edit),
                'can_reshare': bool(share.can_reshare),
                'source': _source(share),
                'status': recording.status,
                'created_at': share.created_at.isoformat() if share.created_at else None,
            })

    return jsonify({
        'public_sharing_enabled': sharing_enabled,
        'can_share_publicly': user_can_share_publicly(current_user, sharing_enabled),
        'can_share_attachments': user_can_share_publicly(current_user, sharing_enabled) and public_attachments_enabled(),
        'internal_sharing_enabled': _self.ENABLE_INTERNAL_SHARING,
        'public_links': public_links,
        'shared_by_me': shared_by_me,
        'shared_with_me': shared_with_me,
    })


def _own_link(share_id):
    """The public link when the current user made it, else 404."""
    share = db.session.get(Share, share_id)
    if share is None or not can(current_user, None, CHANGE_LINK, share=share):
        abort(404)
    return share


@shares_bp.route('/api/share/<int:share_id>', methods=['PUT'])
@login_required
def update_share(share_id):
    """Update a public share's settings."""
    share = _own_link(share_id)
    data, body_error = json_object_body()
    if body_error:
        return body_error
    flags, flag_error = flag_fields(data, ('share_summary', 'share_notes', 'share_attachments'))
    if flag_error:
        return flag_error

    if flags.get('share_attachments') and not (user_can_share_publicly(current_user) and public_attachments_enabled()):
        return jsonify(api_error('public_attachments_disabled')), 403
    if 'share_attachments' in flags:
        share.share_attachments = flags['share_attachments']
    if 'share_summary' in flags:
        share.share_summary = flags['share_summary']
    if 'share_notes' in flags:
        share.share_notes = flags['share_notes']

    audit.record_in_tx('share.public.changed', recording_id=share.recording_id,
                       recording_owner_id=share.user_id,
                       details={'share_id': share.id, **share.content_flags(), 'expires': share.expires_at is not None})
    db.session.commit()
    return jsonify({'success': True, 'share': share.to_dict()})


@shares_bp.route('/api/share/<int:share_id>', methods=['DELETE'])
@login_required
def delete_share(share_id):
    """Delete a public share."""
    share = _own_link(share_id)
    from src.services.public_shares import revoke
    revoke(share)
    return jsonify({'success': True})


# --- Internal Sharing Routes ---

# Searches per signed-in person. A full email address resolves to a username
# at every level of user_search_scope, so the search is not left open to
# running through a list of addresses. The share window waits 300 ms after
# the last keystroke, which stays far below this.
USER_SEARCH_RATE_LIMIT = '30 per minute'


def _user_search_rate_key():
    return f"user:{current_user.get_id()}"


@shares_bp.route('/api/users/search', methods=['GET'])
@login_required
@rate_limit(USER_SEARCH_RATE_LIMIT, key_func=_user_search_rate_key)
def search_users():
    """Find people to share a recording with (D#519).

    Who is found follows the user_search_scope setting (see
    src/services/user_lookup.py): part of a username finds every account,
    only accounts in a shared group, or nobody. The full username or the full
    email address always finds its account. Up to 10 accounts, never the
    person searching; a query under 2 characters returns nothing, so the list
    of accounts is never sent in one response. The email address is part of a
    result only for a site admin. More than USER_SEARCH_RATE_LIMIT searches by
    one person are answered 429 with Retry-After.
    """
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    from src.services import user_lookup
    users = user_lookup.search_users(current_user, request.args.get('q', ''))
    return jsonify([user_lookup.user_result(user, current_user) for user in users])


# Most people one share request may name (D#519)
MAX_SHARE_RECIPIENTS = 25
_SHARE_FLAGS = ('can_edit', 'can_reshare')
# Longest username or email address a share request may name a person by
MAX_IDENTIFIER_LENGTH = 320


def _valid_identifier(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= MAX_IDENTIFIER_LENGTH


def _add_manual_share(recording_id, user_id, can_edit, can_reshare, granted_by=None):
    """Add a manual share and put the recording in the recipient's inbox. A
    share by the owner ends the limit the owner had set on group shares.
    granted_by: the id of the user who shares, the current user by default.

    The caller has already checked access and the permission ceiling. Does not
    commit.
    """
    granted_by = current_user.id if granted_by is None else granted_by
    share = InternalShare(
        recording_id=recording_id,
        owner_id=granted_by,
        shared_with_user_id=user_id,
        can_edit=can_edit,
        can_reshare=can_reshare
    )
    db.session.add(share)
    if is_owner(db.session.get(Recording, recording_id), granted_by):
        limit_member(recording_id, user_id, None)

    state = SharedRecordingState.query.filter_by(
        recording_id=recording_id,
        user_id=user_id
    ).first()
    if not state:
        # New shares appear in the inbox and are not favorited
        db.session.add(SharedRecordingState(
            recording_id=recording_id,
            user_id=user_id,
            is_inbox=True,
            is_highlighted=False
        ))
    else:
        # Back to the inbox, e.g. after an earlier share was revoked
        state.is_inbox = True
    return share


def _share_with_many(recording_id, data):
    """Share one recording with several people at once (D#519).

    Recipients are named in `user_ids`, in `identifiers` (full usernames or
    full email addresses), or in both. A user id is accepted only for an
    account the requester could find in the user search
    (user_lookup.nameable_user_ids): at the level everyone any account, at
    groups an account in a shared group, and at every level an account that
    one of the identifiers names. The share window sends the id and the
    username of each person it selected.

    The request is checked as a whole before anything is written: the lists,
    the flags, access to the recording and the permission ceiling. Each person
    then gets a result: shared, already_shared (that share is left as it is),
    not_found, share_with_owner or share_with_self. not_found covers both an
    account that does not exist and one the requester may not name by id.
    """
    if 'user_id' in data or 'identifier' in data:
        return jsonify(api_error('share_recipients_conflict')), 400

    invalid = jsonify(api_error('share_recipients_invalid', max=MAX_SHARE_RECIPIENTS)), 400
    raw_ids = data.get('user_ids', [])
    raw_names = data.get('identifiers', [])
    if (not isinstance(raw_ids, list) or len(raw_ids) > MAX_SHARE_RECIPIENTS
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in raw_ids)):
        return invalid
    if (not isinstance(raw_names, list) or len(raw_names) > MAX_SHARE_RECIPIENTS
            or any(not _valid_identifier(name) for name in raw_names)):
        return invalid
    if not raw_ids and not raw_names:
        return invalid
    user_ids = list(dict.fromkeys(raw_ids))
    identifiers = list(dict.fromkeys(name.strip() for name in raw_names))

    flags = {}
    for key in _SHARE_FLAGS:
        value = data.get(key, False)
        if not isinstance(value, bool):
            return jsonify(api_error('share_permissions_invalid')), 400
        flags[key] = value

    recording, error = authorized_response(recording_id, current_user, SHARE_USER, 'recording_share_denied')
    if error:
        return error

    error_code = recording_access.reshare_refusal(recording, current_user, flags)
    if error_code:
        return jsonify(api_error(error_code)), 403

    from src.services import user_lookup
    named = user_lookup.find_named_users(identifiers, user_ids)
    named_ids = {user.id for user in named.values() if user is not None}
    # One row per person: an identifier of somebody already in user_ids adds none.
    targets = [(user_id, None) for user_id in user_ids]
    listed = set(user_ids)
    for identifier, user in named.items():
        if user is None:
            targets.append((None, identifier))
        elif user.id not in listed:
            listed.add(user.id)
            targets.append((user.id, identifier))
    if len(targets) > MAX_SHARE_RECIPIENTS:
        return invalid

    found = user_lookup.nameable_user_ids(current_user, user_ids, named_ids) | named_ids
    existing = {share.shared_with_user_id for share in InternalShare.query.filter(
        InternalShare.recording_id == recording_id,
        InternalShare.shared_with_user_id.in_(listed)
    ).all()} if listed else set()

    results, created = [], []
    for user_id, identifier in targets:
        # Unknown and not allowed look the same, so an id tells nothing
        # about an account the search would not show.
        if user_id is None or user_id not in found:
            status = 'not_found'
        elif is_owner(recording, user_id):
            status = 'share_with_owner'
        elif user_id == current_user.id:
            status = 'share_with_self'
        elif user_id in existing:
            status = 'already_shared'
        else:
            status = 'shared'
            created.append(_add_manual_share(recording_id, user_id, flags['can_edit'], flags['can_reshare']))
        row = {'status': status}
        if identifier is not None:
            row['identifier'] = identifier
        if user_id is not None and (identifier is None or status != 'not_found'):
            row['user_id'] = user_id
        results.append(row)

    if created:
        try:
            db.session.flush()
            for share in created:
                _audit_internal_share('created', share)
            db.session.commit()
        except IntegrityError:
            # Another request shared with one of these people in the meantime
            db.session.rollback()
            return jsonify(api_error('already_shared')), 409

    shares = {share.shared_with_user_id: share.to_dict(
                  _self.SHOW_USERNAMES_IN_UI, recipient_named=_recipient_named(recording, share))
              for share in created}
    for row in results:
        if row.get('user_id') in shares:
            row['share'] = shares[row['user_id']]
    return jsonify({'success': True, 'results': results, 'shared_count': len(created)}), 200


@shares_bp.route('/api/recordings/<int:recording_id>/share-internal', methods=['POST'])
@login_required
@audit.emits('share.internal.created')
def share_recording_internal(recording_id):
    """Share a recording with another user internally.

    Body: `user_id`, `identifier` (the full username or the full email
    address), or both, with `can_edit` and `can_reshare`. A `user_id` is
    accepted only for an account the requester could find in the user search
    (user_lookup.nameable_user_ids): at the level everyone any account, at
    groups an account in a shared group, and at every level the account the
    identifier names. A site admin is not restricted. An account that does
    not exist and one that may not be named by id get the same 404.

    A body with `user_ids` or `identifiers` shares with several people at
    once (D#519).
    """
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    try:
        # A value that is not an object keeps its user_id_required answer
        data, body_error = json_body()
        if body_error:
            return body_error
        if isinstance(data, dict) and ('user_ids' in data or 'identifiers' in data):
            return _share_with_many(recording_id, data)

        if not isinstance(data, dict):
            return jsonify(api_error('user_id_required')), 400
        shared_with_user_id = data.get('user_id')
        identifier = data.get('identifier')
        can_edit = data.get('can_edit', False)
        can_reshare = data.get('can_reshare', False)

        if shared_with_user_id is None and identifier is None:
            return jsonify(api_error('user_id_required')), 400
        # A user id is a positive integer. JSON true is a Python bool, which
        # is an int equal to 1, and shared the recording with account 1 (#600);
        # the user_ids list refuses the same values.
        if shared_with_user_id is not None and (
                isinstance(shared_with_user_id, bool) or not isinstance(shared_with_user_id, int)
                or shared_with_user_id < 1):
            return jsonify(api_error('user_id_required')), 400
        if identifier is not None and not _valid_identifier(identifier):
            return jsonify(api_error('user_id_required')), 400

        # Check recording exists and user has permission to share it
        recording, error = authorized_response(recording_id, current_user, SHARE_USER, 'recording_share_denied')
        if error:
            return error

        # The target exists and the requester may name it: by the
        # identifier, or by an id the user search would also show. Both
        # failures get the same answer.
        from src.services import user_lookup
        named = None
        if identifier is not None:
            ids = () if shared_with_user_id is None else (shared_with_user_id,)
            named = user_lookup.find_named_users([identifier], ids)[identifier]
        named_ids = {named.id} if named is not None else set()
        if shared_with_user_id is None:
            shared_with_user_id = named.id if named is not None else None
        if (shared_with_user_id is None or shared_with_user_id not in
                user_lookup.nameable_user_ids(current_user, [shared_with_user_id], named_ids)):
            return jsonify(api_error('target_user_not_found')), 404

        # Prevent sharing back to owner (circular share)
        if is_owner(recording, shared_with_user_id):
            return jsonify(api_error('share_with_owner')), 400

        # Prevent sharing with self
        if shared_with_user_id == current_user.id:
            return jsonify(api_error('share_with_self')), 400

        # Check if already shared
        existing_share = InternalShare.query.filter_by(
            recording_id=recording_id,
            shared_with_user_id=shared_with_user_id
        ).first()

        if existing_share:
            return jsonify(api_error('already_shared')), 409

        # PERMISSION VALIDATION: Validate that current user can grant the requested permissions
        requested_permissions = {'can_edit': can_edit, 'can_reshare': can_reshare}
        error_code = recording_access.reshare_refusal(recording, current_user, requested_permissions)
        if error_code:
            return jsonify(api_error(error_code)), 403

        share = _add_manual_share(recording_id, shared_with_user_id, can_edit, can_reshare)
        db.session.flush()
        _audit_internal_share('created', share)
        db.session.commit()

        return jsonify({
            'success': True,
            'share': share.to_dict(_self.SHOW_USERNAMES_IN_UI, recipient_named=_recipient_named(recording, share))
        }), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error sharing recording internally: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@shares_bp.route('/api/recordings/<int:recording_id>/shares-internal', methods=['GET'])
@login_required
def get_internal_shares(recording_id):
    """Get list of users a recording is shared with, including owner."""
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    # Check recording exists and user has permission to view shares
    recording, error = authorized_response(recording_id, current_user, SEE_SHARES, 'shares_view_denied')
    if error:
        return error

    from src.services import user_lookup

    # Get all internal shares
    show_usernames = _self.SHOW_USERNAMES_IN_UI
    # The owner of the recording always sees who it is shared with. A person
    # who may share it onward always sees the people they added, and the
    # other names only while usernames are shown.
    viewer_owns = is_owner(recording, current_user)
    shares = InternalShare.query.filter_by(recording_id=recording_id).all()
    shares_list = []
    for share in shares:
        entry = share.to_dict(show_usernames, recipient_named=_recipient_named(recording, share))
        entry.update(_change_options(recording, share))
        shares_list.append(entry)

    # Add owner as first entry (owner always has full permissions)
    owner = db.session.get(User, recording.user_id)
    if owner:
        owner_name = user_lookup.visible_username(owner, show_usernames or viewer_owns)
        owner_entry = {
            'id': None,  # No share ID for owner
            'recording_id': recording_id,
            'owner_id': owner.id,
            'owner_username': owner_name,
            'user_id': owner.id,
            'username': owner_name,
            'can_edit': True,
            'can_reshare': True,
            'is_owner': True,  # Mark as owner
            'source_type': 'owner',
            'source_tag_id': None,
            'created_at': recording.created_at.isoformat() if recording.created_at else None
        }
        # Insert owner at the beginning
        shares_list.insert(0, owner_entry)

    return jsonify({'shares': shares_list})


def _recipient_named(recording, share):
    """Whether the current user is given the username of the recipient of a
    share while usernames are hidden: the owner of the recording, and the
    person who granted this share. The granter typed the recipient's full
    username or email address, and is the one who can change the share."""
    if share.owner_id == current_user.id:
        return True
    return recording is not None and is_owner(recording, current_user)


def _change_options(recording, share):
    """What the share windows offer the current user on this share:
    permissions_editable, and permissions_lower_only when a flag can be turned
    off but not on (D#517)."""
    change = can(current_user, recording, CHANGE_SHARE, share=share)
    lower_only = not change and can(current_user, recording, LOWER_SHARE, share=share)
    return {'permissions_editable': change or (lower_only and bool(share.can_edit or share.can_reshare)),
            'permissions_lower_only': lower_only}


@shares_bp.route('/api/internal-shares/<int:share_id>', methods=['PATCH'])
@login_required
def update_internal_share(share_id):
    """Change can_edit and can_reshare on a share (D#517).

    The person who made the share by hand may turn a flag on within their own
    permissions on the recording, and off. The recording's owner may turn a
    flag off on every share of it, also one that someone else, a group tag or
    a group folder gave (CHANGE_SHARE and LOWER_SHARE). Turning a
    flag off leaves the shares the recipient has granted in place; revoking is
    what removes those. The share id, the recipient's inbox state and notes
    stay as they are.
    """
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    share = db.session.get(InternalShare, share_id)
    if not share:
        return jsonify(api_error('share_not_found')), 404
    recording = db.session.get(Recording, share.recording_id)
    if not can(current_user, recording, LOWER_SHARE, share=share):
        return jsonify(api_error('share_update_denied')), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not any(key in data for key in _SHARE_FLAGS):
        return jsonify(api_error('share_permissions_required')), 400

    old = {key: bool(getattr(share, key)) for key in _SHARE_FLAGS}
    new = dict(old)
    for key in _SHARE_FLAGS:
        if key in data:
            if not isinstance(data[key], bool):
                return jsonify(api_error('share_permissions_invalid')), 400
            new[key] = data[key]

    from_group = (share.source_type or 'manual') != 'manual'
    if (not can(current_user, recording, CHANGE_SHARE, share=share)
            and any(new[key] and (from_group or not old[key]) for key in _SHARE_FLAGS if key in data)):
        # A group share follows its tag or folder; the owner only lowers it
        return ((jsonify(api_error('share_source_locked')), 409) if from_group
                else (jsonify(api_error('share_update_denied')), 403))

    if new != old:
        if not recording:
            return jsonify(api_error('recording_not_found')), 404

        # Only a flag being turned on is checked against the ceiling, so a
        # grantor can always narrow a share they made.
        raised = {key: True for key in _SHARE_FLAGS if new[key] and not old[key]}
        if raised:
            if not can(current_user, recording, SHARE_USER):
                return jsonify(api_error('recording_share_denied')), 403
            error_code = recording_access.reshare_refusal(recording, current_user, raised)
            if error_code:
                return jsonify(api_error(error_code)), 403

        share.can_edit = new['can_edit']
        share.can_reshare = new['can_reshare']
        if from_group and not new['can_edit']:
            limit_member(share.recording_id, share.shared_with_user_id, VIEW_ONLY)
        _audit_internal_share('changed', share, old=old)
        db.session.commit()

    entry = share.to_dict(_self.SHOW_USERNAMES_IN_UI,
                          recipient_named=_recipient_named(recording, share))
    entry.update(_change_options(recording, share))
    return jsonify({'success': True, 'share': entry})


@shares_bp.route('/api/internal-shares/<int:share_id>', methods=['DELETE'])
@login_required
def revoke_internal_share(share_id):
    """Revoke an internal share with cascade revocation. The person who made
    the share may, and the recording's owner (LOWER_SHARE)."""
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    share = db.session.get(InternalShare, share_id)
    if not share:
        return jsonify(api_error('share_not_found')), 404

    recording = db.session.get(Recording, share.recording_id)
    if not can(current_user, recording, LOWER_SHARE, share=share):
        return jsonify(api_error('share_revoke_denied')), 403

    try:
        if is_owner(recording, current_user):
            note_revoked(recording, share)
        revoked_count = revoke_share(share)
        db.session.commit()

        return jsonify({
            'success': True,
            'revoked_count': revoked_count + 1,  # Include primary share
            'cascaded': revoked_count
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error revoking internal share: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@shares_bp.route('/api/recordings/shared-with-me', methods=['GET'])
@login_required
def get_shared_with_me():
    """Get recordings that have been shared with the current user."""
    if not _self.ENABLE_INTERNAL_SHARING:
        return jsonify(api_error('internal_sharing_disabled')), 403

    try:
        # Get shares where current user is the recipient, with their
        # recordings and owners, and the rows' lookups read once (D#483)
        from sqlalchemy.orm import selectinload
        from src.services.recording_list import RecordingListBatch, list_load_options
        shares = recording_access.received_shares_query(current_user).options(
            selectinload(InternalShare.recording).options(*list_load_options()),
            selectinload(InternalShare.owner),
        ).all()
        listed = [s for s in shares if recording_access.shared_recording_listed(s.recording)]
        batch = RecordingListBatch([s.recording for s in listed], current_user,
                                   {s.recording_id: s for s in listed})

        from src.services import user_lookup
        show_usernames = _self.SHOW_USERNAMES_IN_UI
        result = []
        for share in listed:
            recording = share.recording
            rec_data = recording.to_list_dict(viewer_user=current_user, batch=batch)
            # Mark as shared recording with owner info
            rec_data['is_shared'] = True
            owner_username = user_lookup.visible_username(share.owner, show_usernames)
            rec_data['owner_username'] = owner_username
            # Don't show outgoing share counts for recordings you don't own
            rec_data['shared_with_count'] = 0
            rec_data['public_share_count'] = 0
            # Check if recording has group tags (among visible tags)
            visible_tags = batch.visible_tags(recording)
            rec_data['has_group_tags'] = any(tag.is_group_tag for tag in visible_tags) if visible_tags else False
            rec_data['share_info'] = {
                'share_id': share.id,
                'owner_username': owner_username,
                'can_edit': share.can_edit,
                'can_reshare': share.can_reshare,
                'shared_at': share.created_at.isoformat()
            }
            result.append(rec_data)

        return jsonify(result)

    except Exception as e:
        current_app.logger.error(f"Error fetching shared recordings: {e}")
        return internal_error(e)


@shares_bp.route('/api/permissions/can-share-publicly', methods=['GET'])
@login_required
def can_share_publicly():
    """Check if the current user has permission to create public shares."""
    allowed = user_can_share_publicly(current_user)
    return jsonify({
        'can_share_publicly': allowed,
        'can_share_attachments': allowed and public_attachments_enabled(),
    })


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(
    __name__,
    'ENABLE_PUBLIC_SHARING',
    'ENABLE_INTERNAL_SHARING',
    'SHOW_USERNAMES_IN_UI',
)
