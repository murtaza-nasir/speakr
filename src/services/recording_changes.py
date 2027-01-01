"""Change tracking for recordings: updated_at, tombstones, the changes feed
and ETags (mailr spec G2 and G11).

updated_at is set in one before_flush listener, so no write path can forget
it: a change to a field a client sees, or to a row that belongs to the
recording (tags, events, shares, per-user state), moves it. Fields that only
processing uses (embeddings, timings, resolved settings, export file name) do
not.

Deleting a recording writes a tombstone for the owner and for every user it
was shared with; removing an internal share writes an access_revoked
tombstone for that user and takes the user's personal tags off the recording. The changes feed reads updated_at and the
tombstones in one order, (changed_at, kind, id), and pages with an opaque
cursor.

The same listener collects what changed per recording; after the commit one
recording.updated webhook goes out per recording (spec W3), so an edit from
the web app fires the same event as an API PATCH. Status changes during
processing fire none: the lifecycle events cover them.

Bulk Query.update() bypasses ORM events; tests/test_recording_changes.py fails
if one is added for the recording table.
"""

import base64
import json
from datetime import datetime, timedelta

from sqlalchemy import event, or_, and_, func, select
from sqlalchemy.orm import Session

from src.database import db

# Fields whose change a client should see.
TRACKED_FIELDS = (
    'title', 'participants', 'notes', 'summary', 'transcription', 'status', 'meeting_date',
    'folder_id', 'is_inbox', 'is_highlighted', 'is_archived', 'audio_deleted_at', 'completed_at',
    'error_message', 'speaker_label_map', 'deletion_exempt', 'prompt_variables',
    'transcription_translation',
)

# Column -> the word in recording.updated fields_changed. Columns not listed
# (status, completed_at, error_message, transcription_translation) move
# updated_at but fire no recording.updated; the lifecycle events cover the
# first three, and translations are not part of the webhook contract.
WEBHOOK_FIELD_NAMES = {
    'title': 'title', 'participants': 'participants', 'notes': 'notes', 'summary': 'summary',
    'transcription': 'transcript', 'meeting_date': 'meeting_date', 'folder_id': 'folder_id',
    'is_inbox': 'is_inbox', 'is_highlighted': 'is_highlighted', 'is_archived': 'is_archived',
    'speaker_label_map': 'speakers', 'audio_deleted_at': 'audio', 'deletion_exempt': 'deletion_exempt',
    'prompt_variables': 'prompt_variables',
}

SETTLE_SECONDS = 2
FEED_SINCE_KEY = 'changes_feed_since'
PRUNED_BEFORE_KEY = 'recording_tombstones_pruned_before'

_UPSERT, _DELETE = 0, 1
_MAX_ID = 2 ** 62

_registered = False


def iso_z(value):
    """ISO 8601 with microseconds and a Z suffix, for new fields."""
    if value is None:
        return None
    return value.strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def effective_updated_at(recording):
    return recording.updated_at or recording.created_at


# ---------------------------------------------------------------- listener

def _child_recording_ids(session):
    """{recording id: webhook field or None} for rows that belong to a recording.

    Tags, events, attachments and external references are part of the
    owner's view. Shares and a recipient's own state
    move updated_at but fire no recording.updated for the owner (None).
    """
    from src.models import Event, InternalShare, RecordingAttachment, RecordingTag, SharedRecordingState, Tag
    kinds = [(RecordingTag, 'tags'), (Event, 'events'), (InternalShare, None),
             (SharedRecordingState, None), (RecordingAttachment, 'attachments')]
    try:
        from src.models import RecordingExternalRef  # G8
        kinds.append((RecordingExternalRef, 'external_refs'))
    except ImportError:
        pass
    ids = {}
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        for model, field in kinds:
            if isinstance(obj, model):
                rid = getattr(obj, 'recording_id', None)
                if rid is not None:
                    fields = ids.setdefault(rid, set())
                    if field == 'external_refs':
                        # References are private: only the owner's own tell
                        # the owner's webhooks something changed.
                        fields.add(('external_refs', getattr(obj, 'user_id', None)))
                    elif field == 'tags':
                        # A personal tag is private to its owner, a group tag
                        # is seen by everyone who sees the recording's tags.
                        with session.no_autoflush:
                            tag = session.get(Tag, obj.tag_id) if obj.tag_id is not None else obj.tag
                        personal = tag is not None and tag.group_id is None
                        fields.add(('tags', tag.user_id) if personal else 'tags')
                    elif field:
                        fields.add(field)
    return ids


def _changed_fields(session, recording):
    from sqlalchemy import inspect as sa_inspect
    state = sa_inspect(recording)
    keys = state.attrs.keys()
    return [name for name in TRACKED_FIELDS if name in keys and state.attrs[name].history.has_changes()]


def _previous_transcript(session, recording):
    """The transcript that this flush replaces."""
    from sqlalchemy import inspect as sa_inspect
    deleted = sa_inspect(recording).attrs['transcription'].history.deleted
    if deleted:
        return deleted[0]
    # The old value was expired (for example by an earlier commit in the same
    # request); the row still holds it until this flush.
    from src.models import Recording
    return session.execute(select(Recording.transcription).where(Recording.id == recording.id)).scalar()


def _reconcile_translation(session, recording):
    """A changed transcript updates or clears its stored translation, unless
    the translation was written in the same flush."""
    from sqlalchemy import inspect as sa_inspect
    from src.services.transcription_translation import reconcile_translation
    attrs = sa_inspect(recording).attrs
    if 'transcription_translation' not in attrs.keys():
        return
    history = attrs['transcription'].history
    if not history.has_changes() or attrs['transcription_translation'].history.has_changes():
        return
    with session.no_autoflush:
        reconcile_translation(recording, _previous_transcript(session, recording))


def _before_flush(session, flush_context, instances):
    from src.models import InternalShare, Recording
    from src.services.version_history import keep_replaced
    now = datetime.utcnow()
    changes = session.info.setdefault('recording_changes', {})

    for obj in session.new:
        if isinstance(obj, Recording):
            if obj.created_at is None:
                obj.created_at = now
            if obj.updated_at is None:
                obj.updated_at = obj.created_at

    # By id: two flushes that lock several recordings do so in the same order
    for obj in sorted((obj for obj in session.dirty if isinstance(obj, Recording)), key=lambda rec: rec.id or 0):
        if session.is_modified(obj, include_collections=False):
            _reconcile_translation(session, obj)
            keep_replaced(session, obj, now)
            fields = _changed_fields(session, obj)
            if fields:
                obj.updated_at = now
                changes.setdefault(obj.id, set()).update(fields)
                if 'transcription' in fields and obj.id is not None:
                    from src.services.ambrose_chats import transcript_changed
                    with session.no_autoflush:
                        transcript_changed(obj.id, _previous_transcript(session, obj), obj.transcription, session)

    deleted_recordings = {obj.id for obj in session.deleted if isinstance(obj, Recording)}
    with session.no_autoflush:
        for rid, fields in _child_recording_ids(session).items():
            if rid in deleted_recordings:
                continue
            rec = session.get(Recording, rid)
            if rec is not None and rec not in session.new:
                rec.updated_at = now
                plain = {f for f in fields if isinstance(f, str)}
                if ('external_refs', rec.user_id) in fields:
                    plain.add('external_refs')
                plain.update(f for f in fields if isinstance(f, tuple) and f[0] == 'tags')
                changes.setdefault(rid, set()).update(plain)

        deleted = list(session.deleted)
        for obj in sorted((obj for obj in deleted if isinstance(obj, Recording)), key=lambda rec: rec.id or 0):
            _tombstones_for_deleted_recording(session, obj, now)
        shares = sorted((obj for obj in deleted if isinstance(obj, InternalShare)),
                        key=lambda share: (share.recording_id or 0, share.shared_with_user_id or 0, share.id or 0))
        for obj in shares:
            if obj.recording_id in deleted_recordings:
                continue
            _add_tombstone(session, obj.recording_id, obj.shared_with_user_id, now, 'access_revoked')
            from src.services.ambrose_chats import delete_for_recording_recipient
            with session.no_autoflush:
                delete_for_recording_recipient(obj.recording_id, obj.shared_with_user_id, session=session)
            from src.services.tag_apply import drop_recipient_tags
            drop_recipient_tags(session, obj.recording_id, obj.shared_with_user_id)
            from src.services.voice_profiles import drop_recipient_samples
            drop_recipient_samples(session, obj.recording_id, obj.shared_with_user_id)


def _tombstones_for_deleted_recording(session, recording, now):
    from src.services.recording_access import recipient_ids
    reason = session.info.get('tombstone_reason', 'deleted')
    users = set()
    if recording.user_id is not None:
        users.add(recording.user_id)
    # Every recipient, also while sharing is off: a client may hold the recording
    users.update(recipient_ids(recording.id, session, any_setting=True))
    for uid in users:
        _add_tombstone(session, recording.id, uid, now, reason)


def _add_tombstone(session, recording_id, user_id, now, reason):
    from src.models import RecordingTombstone
    session.add(RecordingTombstone(recording_id=recording_id, user_id=user_id, deleted_at=now, reason=reason))


def _after_flush(session, flush_context):
    """Remember owner, title and updated_at while the rows are loaded; after
    the commit the objects are expired and the session cannot query."""
    from sqlalchemy.orm.util import identity_key
    from src.models import Recording
    from src.services.version_history import apply_limits
    apply_limits(session)
    changes = session.info.get('recording_changes')
    if not changes:
        return
    facts = session.info.setdefault('recording_change_facts', {})
    for rid in changes:
        rec = session.identity_map.get(identity_key(Recording, rid))
        if rec is not None:
            facts[rid] = (rec.user_id, rec.title, iso_z(rec.updated_at or rec.created_at))


def _after_commit(session):
    session.info.pop('version_reasons', None)
    session.info.pop('version_apart', None)
    changes = session.info.pop('recording_changes', None) or {}
    facts = session.info.pop('recording_change_facts', None) or {}
    events = []
    for rid, columns in changes.items():
        fields = sorted({WEBHOOK_FIELD_NAMES.get(c, c) for c in columns
                         if c in WEBHOOK_FIELD_NAMES or c in ('tags', 'events', 'external_refs', 'attachments')})
        # The users whose personal tags changed: 'tags' is named to them alone
        tag_owners = {c[1] for c in columns if isinstance(c, tuple)}
        if (fields or tag_owners) and rid in facts:
            user_id, title, updated_at = facts[rid]
            events.append((user_id, {'recording_id': rid, 'title': title, 'fields_changed': fields,
                                     'updated_at': updated_at}, tag_owners))
    if not events:
        return
    try:
        from src.services.webhook_dispatch import _global_enabled, enqueue_event
        if not _global_enabled():
            return
        with Session(bind=session.get_bind()) as webhook_session:
            for user_id, data, tag_owners in events:
                enqueue_event(webhook_session, user_id, 'recording.updated', data, tag_owners=tag_owners)
    except Exception as e:  # webhooks never undo or fail the change itself
        import logging
        logging.getLogger(__name__).warning(f"recording.updated webhook not queued: {e}")


def _after_rollback(session):
    session.info.pop('version_reasons', None)
    session.info.pop('version_apart', None)
    session.info.pop('version_limits', None)
    session.info.pop('recording_changes', None)
    session.info.pop('recording_change_facts', None)


def register_change_tracking():
    """Register the listeners once, for every session."""
    global _registered
    if _registered:
        return
    event.listen(Session, 'before_flush', _before_flush)
    event.listen(Session, 'after_flush', _after_flush)
    event.listen(Session, 'after_commit', _after_commit)
    event.listen(Session, 'after_soft_rollback', lambda session, previous_transaction: _after_rollback(session))
    _registered = True


# ---------------------------------------------------------------- pruning

def prune_tombstones(now=None):
    """Remove tombstones older than RECORDING_TOMBSTONE_DAYS. Returns the count."""
    from src.models import RecordingTombstone, SystemSetting
    now = now or datetime.utcnow()
    horizon = now - timedelta(days=_self.RECORDING_TOMBSTONE_DAYS)
    removed = RecordingTombstone.query.filter(RecordingTombstone.deleted_at < horizon).delete(
        synchronize_session=False)
    db.session.commit()
    if removed:
        SystemSetting.set_setting(PRUNED_BEFORE_KEY, iso_z(horizon),
                                  'Tombstones before this time are pruned (changes feed 410)')
    return removed


# ---------------------------------------------------------------- feed

class CursorError(ValueError):
    pass


def encode_cursor(changed_at, kind, rid, full_since=None):
    data = {'u': iso_z(changed_at), 'k': kind, 'i': rid}
    if full_since is not None:
        data['s'] = iso_z(full_since)
    raw = json.dumps(data, separators=(',', ':')).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def _parse_z(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%S.%fZ')


def decode_cursor(cursor):
    try:
        raw = base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4))
        data = json.loads(raw)
        changed_at = _parse_z(data['u'])
        kind, rid = int(data['k']), int(data['i'])
        full_since = _parse_z(data['s']) if data.get('s') else None
    except Exception as e:
        raise CursorError('cursor could not be decoded') from e
    if kind not in (_UPSERT, _DELETE):
        raise CursorError('cursor could not be decoded')
    return changed_at, kind, rid, full_since


def _after(column, id_column, kind, cursor_key):
    """SQL for (column, kind, id) > cursor_key, for one constant kind."""
    at, ck, ci = cursor_key
    same_time = column == at
    if kind > ck:
        tie = same_time
    elif kind == ck:
        tie = and_(same_time, id_column > ci)
    else:
        tie = False
    return or_(column > at, tie) if tie is not False else column > at


def cursor_expired(user_id, changed_at, full_since):
    """True when deletions the cursor still needs may have been pruned."""
    from src.models import SystemSetting
    needed_from = full_since or changed_at
    pruned = SystemSetting.get_setting(PRUNED_BEFORE_KEY)
    if pruned:
        try:
            if needed_from < _parse_z(pruned):
                return True
        except ValueError:
            pass
    since = SystemSetting.get_setting(FEED_SINCE_KEY)
    if since and full_since is None:
        try:
            # A first answer can put the cursor up to the settle window before
            # the upgrade time; no deletion can be missing from that gap.
            if changed_at < _parse_z(since) - timedelta(seconds=SETTLE_SECONDS + 1):
                return True
        except ValueError:
            pass
    return False


def read_changes(user_id, cursor=None, limit=100, now=None, scope='own'):
    """One page of the feed. Returns (items, next_cursor, has_more); each item
    is ('upsert', Recording) or ('delete', RecordingTombstone).

    Raises CursorError for an undecodable cursor. The caller checks
    cursor_expired first.
    """
    from src.models import Recording, RecordingTombstone
    now = now or datetime.utcnow()
    settle = now - timedelta(seconds=SETTLE_SECONDS)

    if cursor:
        at, kind, rid, full_since = decode_cursor(cursor)
        key = (at, kind, rid)
    else:
        key, full_since = None, now   # a full pass: tombstones only from its start

    changed = func.coalesce(Recording.updated_at, Recording.created_at)
    from src.services.recording_list import api_v1_list_load_options
    from src.services.recording_scope import scope_condition
    rq = (Recording.query.options(*api_v1_list_load_options())
          .filter(scope_condition(user_id, scope), changed <= settle))
    if key:
        rq = rq.filter(_after(changed, Recording.id, _UPSERT, key))
    recs = rq.order_by(changed.asc(), Recording.id.asc()).limit(limit + 1).all()

    tq = RecordingTombstone.query.filter(RecordingTombstone.user_id == user_id,
                                         RecordingTombstone.deleted_at <= settle)
    if scope == 'own':
        # access_revoked concerns recordings shared with the user
        tq = tq.filter(RecordingTombstone.reason != 'access_revoked')
    if full_since is not None:
        tq = tq.filter(RecordingTombstone.deleted_at >= full_since)
    if key:
        tq = tq.filter(_after(RecordingTombstone.deleted_at, RecordingTombstone.id, _DELETE, key))
    stones = tq.order_by(RecordingTombstone.deleted_at.asc(), RecordingTombstone.id.asc()).limit(limit + 1).all()

    merged = [((effective_updated_at(r), _UPSERT, r.id), 'upsert', r) for r in recs]
    merged += [((t.deleted_at, _DELETE, t.id), 'delete', t) for t in stones]
    merged.sort(key=lambda item: item[0])
    page, has_more = merged[:limit], len(merged) > limit

    if has_more:
        last = page[-1][0]
        next_cursor = encode_cursor(*last, full_since=full_since)
    else:
        # Everything up to the settle point has been returned.
        next_cursor = encode_cursor(settle, _DELETE, _MAX_ID)
    return [(kind, obj) for _, kind, obj in page], next_cursor, has_more


# ---------------------------------------------------------------- ETags

def updated_at_us(recording):
    value = effective_updated_at(recording)
    if value is None:
        return 0
    return int((value - datetime(1970, 1, 1)).total_seconds() * 1_000_000)


def etag_matches(header, etag):
    """Whether an If-None-Match header names the tag."""
    if not header:
        return False
    if header.strip() == '*':
        return True
    bare = etag[2:] if etag.startswith('W/') else etag
    for candidate in header.split(','):
        candidate = candidate.strip()
        if candidate.startswith('W/'):
            candidate = candidate[2:]
        if candidate == bare:
            return True
    return False


# The web app revalidates from its own script and keeps the last answer in
# memory (static/js/modules/composables/recordings.js), so the browser has no
# reason to keep a copy: with no-store a transcript is not written to the
# HTTP cache on disk. An API client keeps its own copy as before.
WEB_CACHE_CONTROL = 'private, no-store'
API_CACHE_CONTROL = 'private, no-cache'


def list_etag(user_id, params, total, body, if_none_match):
    """(weak ETag, matched) for a page of recordings.

    The tag holds the caller, every query parameter (page, per_page, sort,
    filters), the total and a hash of the page as sent, so a change to any
    recording on the page, to the page's order or to the number of matches
    gives a new tag. It is applied to the finished answer, after the scope,
    access and parameter checks: a refused request gets its error, never 304.
    The route sets the ETag/Cache-Control headers, or answers 304 empty when
    matched.
    """
    import hashlib

    key = hashlib.sha1(f'{user_id}|{params}|{total}'.encode('utf-8')).hexdigest()[:12]
    digest = hashlib.sha1(body).hexdigest()[:16]
    etag = f'W/"rl{user_id}-{key}-{digest}"'
    return etag, etag_matches(if_none_match, etag)


def detail_etag(prefix, recording_id, recording, body, if_none_match):
    """(weak ETag, matched) for a GET on one recording.

    The tag holds a prefix, the recording id, its updated_at and a hash of the
    body, so it also changes when something outside the recording changes the
    answer (a tag or folder name, the viewer's transcript template, voice
    suggestions). Apply it to the finished 200 answer after the access check.
    """
    import hashlib

    digest = hashlib.sha1(body).hexdigest()[:16]
    etag = f'W/"{prefix}{recording_id}-{updated_at_us(recording) if recording else 0}-{digest}"'
    return etag, etag_matches(if_none_match, etag)


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'RECORDING_TOMBSTONE_DAYS')
