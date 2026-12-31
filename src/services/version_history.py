"""Version history: the earlier versions of transcripts, summaries and notes.

An administrator allows it (enable_version_history, off by default), and each
user can turn it off for their own recordings (User.keep_version_history).

The flush listener of src/services/recording_changes.py calls keep_replaced()
for every changed recording, so no path that writes a text can be forgotten.
A version is the text that was replaced. The autosaves of one editing session
make one version, the text from before the session.

Storage: the newest version of a text is stored whole, and each older one as
the changes that make it from the next newer one. The current text is not
part of that chain, so the history stays readable whatever happens to it, and
the oldest versions can be deleted at any time.
"""

import json
import logging
import re
import zlib
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

from sqlalchemy import func, inspect as sa_inspect, select, text as sql_text
from sqlalchemy.exc import SQLAlchemyError

from src.database import db
from src.services.text_align import aligned
from src.utils import system_settings

logger = logging.getLogger(__name__)

# Recording column -> the name in the API and in the table
FIELDS = {'transcription': 'transcript', 'summary': 'summary', 'notes': 'notes'}
MAX_DAYS = 36500  # a larger number of days has no date
COLUMNS = {name: column for column, name in FIELDS.items()}

# edit: a person changed the text. speakers, times: speaker names, or the start
# or end of a segment.
# transcribe, summarize: a new run replaced it. restore: an earlier version did.
# A version is stored with every reason of its editing session, with commas.
REASONS = ('edit', 'speakers', 'times', 'transcribe', 'summarize', 'restore')
EDITS = {'edit', 'speakers', 'times'}

# Changes of one person this close together are one editing session, for at
# most SESSION_LENGTH.
SESSION = timedelta(minutes=10)
SESSION_LENGTH = timedelta(hours=1)

_PIECES = re.compile(r'(?<=\},)(?=\{)|(?<=\n)')


# ---- on or off ---------------------------------------------------------------

def allowed():
    return bool(system_settings.get('enable_version_history'))


def is_on(user):
    """Whether the texts of this user's recordings are kept."""
    return user is not None and allowed() and user.keep_version_history is not False


# ---- texts -------------------------------------------------------------------

def _number(value):
    return int(value) if isinstance(value, float) and value.is_integer() else value


def canonical(text, field='transcript'):
    """The text in one spelling. A transcript is stored by the server and by
    the browser as different JSON of the same segments (spaces, 1.0 and 1)."""
    text = str(text or '')
    if field != 'transcript' or not text.startswith('['):
        return text
    try:
        data = json.loads(text)
        if not isinstance(data, list) or not all(isinstance(seg, dict) for seg in data):
            return text
        return json.dumps([{key: _number(value) for key, value in seg.items()} for seg in data],
                          ensure_ascii=False, separators=(',', ':'))
    except (ValueError, RecursionError):
        return text


def _pieces(text):
    """The text in segments or lines; joined they are the text again."""
    return _PIECES.split(text)


def _shared_ends(old, new):
    limit = min(len(old), len(new))
    start = 0
    while start < limit and old[start] == new[start]:
        start += 1
    end = 0
    while end < limit - start and old[-1 - end] == new[-1 - end]:
        end += 1
    return start, end


def _changes(source, target):
    """What makes `target` from `source`.

    [from, to, pieces]: the pieces that replace source[from:to]. When as many
    pieces come as go (a renamed speaker), each is [start, end, middle]: what
    it shares with the piece it replaces is not repeated.
    """
    a, b = _pieces(source), _pieces(target)
    out = []
    for tag, i1, i2, j1, j2 in aligned(a, b):
        if tag == 'equal':
            continue
        pieces = b[j1:j2]
        if i2 - i1 == j2 - j1:
            ends = [_shared_ends(old, new) for old, new in zip(a[i1:i2], pieces)]
            pieces = [[start, end, new[start:len(new) - end]] for (start, end), new in zip(ends, pieces)]
        out.append([i1, i2, pieces])
    return out


def _apply(source, changes):
    pieces, out, at = _pieces(source), [], 0
    for i1, i2, new in changes:
        out += pieces[at:i1]
        if new and isinstance(new[0], list):
            new = [old[:start] + middle + old[len(old) - end:] for old, (start, end, middle) in zip(pieces[i1:i2], new)]
        out += new
        at = i2
    return ''.join(out + pieces[at:])


def _pack(value):
    return zlib.compress(value.encode('utf-8', 'surrogatepass'), 6)


def _unpack(data):
    return zlib.decompress(data).decode('utf-8', 'surrogatepass')


# ---- keeping -----------------------------------------------------------------

def _stored(reasons, version=None):
    """The reasons, with those of the version, as they are stored: in the order of REASONS."""
    reasons = reasons | set(version.reason.split(',') if version else ())
    return ','.join(r for r in REASONS if r in reasons)


def because(recording, reason):
    """Say what replaces the texts of this recording until the commit: a
    reason, or None when the replaced texts are not to be kept."""
    db.session.info.setdefault('version_reasons', {})[recording.id] = reason


def keep_apart(recording, column):
    """The text is replaced as a whole until the commit: the text from before
    is then kept as a version of its own, also within an editing session."""
    db.session.info.setdefault('version_apart', set()).add((recording.id, column))


def _is_kept_text(text, field):
    """Whether this is a text a person would want back, not an error or a
    note of the processing."""
    from src.services.recording_filters import SUMMARY_NEEDS_PREFIXES
    from src.utils.error_formatting import is_transcription_error
    if not (text or '').strip():
        return False
    if field == 'transcript':
        return not is_transcription_error(text)
    return field != 'summary' or not text.startswith(tuple(SUMMARY_NEEDS_PREFIXES))


# (user id, whether replaced summaries are kept) of the job that runs
_job = ContextVar('version_history_job', default=(None, True))


@contextmanager
def job_of(user_id, keep_summary=True):
    """What a job writes was asked for by this user. With keep_summary False,
    a new summary also removes the earlier ones: they describe what was cut."""
    token = _job.set((user_id, keep_summary))
    try:
        yield
    finally:
        _job.reset(token)


def asked_by():
    """The user who asked for the job that runs, or None."""
    return _job.get()[0]


def _actor():
    """(user id, name of the API token) of this request, or of the job."""
    from flask import has_request_context
    if not has_request_context():
        return _job.get()[0], None
    from flask_login import current_user
    from src.utils.token_auth import current_api_token
    token = current_api_token()
    return getattr(current_user, 'id', None), (getattr(token, 'name', None) or None) if token else None


def _edits(old, new):
    """What a person changed in a transcript: the text, speaker names, times."""
    try:
        return _edits_of(json.loads(old), json.loads(new))
    except (ValueError, RecursionError):
        return {'edit'}


def _edits_of(a, b):
    if not all(isinstance(segments, list) and all(isinstance(s, dict) for s in segments) for segments in (a, b)):
        return {'edit'}

    def times(segment):
        return [_number(segment.get(key, segment.get(older))) for key, older in (('start_time', 'start'), ('end_time', 'end'))]

    def rest(segment):
        return {k: v for k, v in segment.items()
                if k not in ('speaker', 'speaker_id', 'start_time', 'end_time', 'start', 'end')}

    def names(segments):
        return {str(times(s)): s.get('speaker') for s in segments}

    kinds = set()
    before, after = names(a), names(b)
    if any(before[at] != after[at] for at in before.keys() & after.keys()):
        kinds.add('speakers')
    if len(a) != len(b):
        return kinds | {'edit'}
    for x, y in zip(a, b):
        if rest(x) != rest(y):
            kinds.add('edit')
            continue
        if x.get('speaker') != y.get('speaker'):
            kinds.add('speakers')
        if times(x) != times(y):
            kinds.add('times')
    return kinds or {'edit'}


def _shown(text):
    """The text without the links to saved speakers, which nobody sees."""
    return re.sub(r',"speaker_id":(?:\d+|null)(?=[,}])', '', text)


# The rows are written with plain statements: a row that somebody else deleted
# meanwhile must not make the save of the text fail.

def _table():
    from src.models import TextVersion
    return TextVersion.__table__


def _newest(session, recording_id, field, before=None):
    table = _table()
    query = select(table).where(table.c.recording_id == recording_id, table.c.field == field)
    if before is not None:
        query = query.where(table.c.id < before)
    return session.execute(query.order_by(table.c.id.desc()).limit(1)).first()


def _update(session, version, **values):
    table = _table()
    session.execute(table.update().where(table.c.id == version.id).values(**values))


def _lock(session, recording_id):
    """Let no other save change this recording or its versions until the
    commit. The versions are read and then written again; two saves at once
    would otherwise leave changes that do not fit the text after them."""
    from src.models import Recording
    if session.get_bind().dialect.name == 'sqlite':
        # A write takes the lock of the whole database; nothing is changed
        session.execute(sql_text('UPDATE recording SET id = id WHERE id = :id'), {'id': recording_id})
    else:
        session.execute(select(Recording.id).where(Recording.id == recording_id).with_for_update(key_share=True))


def keep_replaced(session, recording, now):
    """Keep the texts this flush replaces (the before_flush listener)."""
    reasons = session.info.get('version_reasons') or {}
    reason = reasons.get(recording.id)
    changed = [column for column in FIELDS if sa_inspect(recording).attrs[column].history.has_changes()]
    if not changed:
        return
    if recording.id in reasons and reason is None:
        return
    from src.models import Recording, User
    with session.no_autoflush:
        owner = session.get(User, recording.user_id) if recording.user_id else None
        if not is_on(owner):
            return
        _lock(session, recording.id)
        for column in changed:
            # The stored text, not the one this request has read: another
            # request can have saved in between
            old = session.execute(select(getattr(Recording, column)).where(Recording.id == recording.id)).scalar()
            read = sa_inspect(recording).attrs[column].history.deleted
            try:
                _keep(session, recording, owner, FIELDS[column], old, getattr(recording, column), reason, now,
                      unseen=bool(read) and (read[0] or '') != (old or ''))
            except SQLAlchemyError:
                raise
            except Exception as error:
                # The text is saved in any case, without an earlier version
                logger.error("No version of the %s of recording %s was kept: %s",
                             FIELDS[column], recording.id, type(error).__name__)


def _is_mostly_removed(old, new):
    """Whether an edit cleared the text or took most of it away. The text from
    before is then kept, also within an editing session."""
    return bool(old.strip()) and (not new.strip() or len(old) - len(new) > max(200, len(old) / 2))


def _keep(session, recording, owner, field, old, new, reason, now, unseen=False):
    """unseen: the old text was saved by another request after this one began."""
    old, new = canonical(old, field), canonical(new, field)
    if _shown(old) == _shown(new):
        return
    from flask import has_request_context
    by_person = has_request_context()
    user_id, token_name = _actor()
    if field == 'summary' and not by_person and not _job.get()[1] and _is_kept_text(new, field):
        table = _table()
        session.execute(table.delete().where(table.c.recording_id == recording.id, table.c.field == field))
        return
    # Notes a person starts, and what a restore fills, can be made empty again
    was_empty = not old.strip() and (reason == 'restore' or field == 'notes' and reason is None and by_person)
    if not was_empty and not _is_kept_text(old, field):
        # A canceled run puts the text back: it is no earlier version then
        newest = _newest(session, recording.id, field) if new else None
        if newest is not None and _unpack(newest.data) == new:
            _drop_newest(session, newest)
        return
    if reason is None:
        if not by_person and field != 'summary':
            return  # the processing finishes its own transcript
        if not by_person:
            reason = 'summarize'
    if reason is not None:
        reasons = {reason}
    else:
        reasons = _edits(old, new) if field == 'transcript' else {'edit'}
    if user_id != owner.id:
        token_name = None
    newest = _newest(session, recording.id, field)
    from src.services.edit_conflicts import saved_over
    if (newest is not None and reasons <= EDITS and EDITS.issuperset(newest.reason.split(','))
            and not unseen and not saved_over(COLUMNS[field]) and not _is_mostly_removed(old, new)
            and (recording.id, COLUMNS[field]) not in session.info.get('version_apart', ())
            and newest.user_id == user_id and newest.token_name == token_name
            and now - newest.last_at < SESSION and now - newest.replaced_at < SESSION_LENGTH):
        _update(session, newest, last_at=now, reason=_stored(reasons, newest))
        return
    data = _pack(old)
    by_other = newest is not None and newest.user_id != owner.id
    if by_other and not _has_room(session, recording.id, field, len(data)):
        # The replaced text was written by somebody else. It never pushes out
        # what the owner had: the change is added to the newest version.
        _update(session, newest, last_at=now, reason=_stored(reasons, newest), user_id=user_id,
                token_name=token_name)
        return
    if newest is not None:
        _store_as_changes(session, newest, old)
    session.execute(_table().insert().values(
        recording_id=recording.id, field=field, replaced_at=now, last_at=now, reason=_stored(reasons),
        user_id=user_id, token_name=token_name, is_whole=True, size=len(data), data=data))
    session.info.setdefault('version_limits', set()).add(recording.id)


def _store_as_changes(session, version, newer_text):
    """Store the version, until now the newest, as the changes from the text after it."""
    try:
        changes = _changes(newer_text, _unpack(version.data))
        data = _pack(json.dumps(changes, ensure_ascii=False, separators=(',', ':')))
    except (ValueError, zlib.error) as error:
        # It stays whole, and the replaced text is kept in any case
        logger.error("A version of the %s of recording %s stays whole: %s",
                     version.field, version.recording_id, type(error).__name__)
        return
    if len(data) < version.size:
        _update(session, version, data=data, size=len(data), is_whole=False)


def _drop_newest(session, newest):
    """Delete the newest version; the one before it is then stored whole."""
    before = _newest(session, newest.recording_id, newest.field, before=newest.id)
    if before is not None and not before.is_whole:
        data = _pack(_apply(_unpack(newest.data), json.loads(_unpack(before.data))))
        _update(session, before, data=data, size=len(data), is_whole=True)
    table = _table()
    session.execute(table.delete().where(table.c.id == newest.id))


def _sizes(session, recording_id):
    """{field: [(id, size)]}, newest first."""
    table = _table()
    rows = {}
    for vid, field, size in session.execute(
            select(table.c.id, table.c.field, table.c.size).where(table.c.recording_id == recording_id)
            .order_by(table.c.id.desc())):
        rows.setdefault(field, []).append((vid, size))
    return rows


def _limits():
    return system_settings.get('version_history_max_versions'), system_settings.get('version_history_max_kb') * 1024


def _has_room(session, recording_id, field, size):
    """Whether one more version fits without removing another."""
    most, limit = _limits()
    rows = _sizes(session, recording_id)
    total = sum(size for versions in rows.values() for _id, size in versions)
    return len(rows.get(field, ())) < most and total + size <= limit


def apply_limits(session):
    """Delete the oldest versions past the limits (the after_flush listener)."""
    touched = session.info.pop('version_limits', None)
    if not touched:
        return
    most, limit = _limits()
    gone = []
    for recording_id in touched:
        rows = _sizes(session, recording_id)
        for versions in rows.values():
            gone += [vid for vid, _size in versions[most:]]
            del versions[most:]
        # The oldest version of the text with the most stored data is removed,
        # so that notes are not removed because of a long transcript.
        totals = {field: sum(size for _id, size in versions) for field, versions in rows.items()}
        while sum(totals.values()) > limit:
            field = max(totals, key=totals.get)
            vid, size = rows[field].pop()
            totals[field] -= size
            gone.append(vid)
    if gone:
        table = _table()
        session.execute(table.delete().where(table.c.id.in_(gone)))


def prune(now=None):
    """Delete the versions older than version_history_days. Returns the count."""
    from src.models import TextVersion
    days = system_settings.get('version_history_days')
    if days <= 0:
        return 0
    horizon = (now or datetime.utcnow()) - timedelta(days=min(days, MAX_DAYS))
    removed = TextVersion.query.filter(TextVersion.replaced_at < horizon).delete(synchronize_session=False)
    db.session.commit()
    return removed


def forget(recording_ids, fields=None):
    """Delete the history of recordings (a list or a subquery of ids). The caller commits."""
    from src.models import TextVersion
    rows = TextVersion.query.filter(TextVersion.recording_id.in_(recording_ids))
    if fields:
        rows = rows.filter(TextVersion.field.in_(fields))
    return rows.delete(synchronize_session=False)


def forget_of_user(user):
    from src.models import Recording
    from src.services.recording_access import owned_condition
    return forget(select(Recording.id).where(owned_condition(user)))


# ---- reading -----------------------------------------------------------------

def versions_of(recording, field):
    """The versions of one text, newest first, without their texts."""
    from src.models import TextVersion
    return _within_the_days(TextVersion.query.filter_by(recording_id=recording.id, field=field)).order_by(
        TextVersion.id.desc()).all()


def counts_of(recording):
    """({text: number of versions}, the text changed last or None)."""
    from src.models import TextVersion
    rows = _within_the_days(TextVersion.query.filter_by(recording_id=recording.id)).with_entities(
        TextVersion.field, func.count(), func.max(TextVersion.last_at), func.max(TextVersion.id)).group_by(
        TextVersion.field).all()
    latest = max(rows, key=lambda row: (row[2], row[3]), default=None)
    return {**dict.fromkeys(COLUMNS, 0), **{row[0]: row[1] for row in rows}}, latest and latest[0]


def _within_the_days(query):
    from src.models import TextVersion
    days = system_settings.get('version_history_days')
    return query.filter(TextVersion.replaced_at >= datetime.utcnow() - timedelta(days=min(days, MAX_DAYS))) if days > 0 else query


def version_of(recording, version_id):
    from src.models import TextVersion
    return _within_the_days(TextVersion.query.filter_by(recording_id=recording.id, id=version_id)).first()


def texts_from(recording, field, version_id):
    """(the text of the version, the text that replaced it), or None."""
    from src.models import TextVersion
    chain = (TextVersion.query.filter(TextVersion.recording_id == recording.id, TextVersion.field == field,
                                      TextVersion.id >= version_id).order_by(TextVersion.id.desc()).all())
    if not chain or chain[-1].id != version_id:
        return None
    after = canonical(getattr(recording, COLUMNS[field]), field)
    text = None
    for version in chain:
        if text is not None:
            after = text
        stored = _unpack(version.data)
        text = stored if version.is_whole else _apply(text, json.loads(stored))
    return text, after


def drop_if_newest(recording, version):
    """Delete the version when it is the newest of its text. The caller commits."""
    _lock(db.session, recording.id)
    newest = _newest(db.session, recording.id, version.field)
    if newest is None or newest.id != version.id:
        return False
    _drop_newest(db.session, newest)
    return True
