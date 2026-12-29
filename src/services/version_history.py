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
import re
import zlib
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from sqlalchemy import inspect as sa_inspect, select

from src.database import db
from src.utils import system_settings

# Recording column -> the name in the API and in the table
FIELDS = {'transcription': 'transcript', 'summary': 'summary', 'notes': 'notes'}
COLUMNS = {name: column for column, name in FIELDS.items()}

# edit: a person changed the text. speakers: only speaker names changed.
# transcribe, summarize: a new run replaced it. restore: an earlier version did.
REASONS = ('edit', 'speakers', 'transcribe', 'summarize', 'restore')

# Changes of one person this close together are one editing session.
SESSION = timedelta(minutes=10)

# A text of more pieces than this is stored whole: comparing takes too long.
MAX_COMPARED = 20000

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


def canonical(text):
    """The text in one spelling. A transcript is stored by the server and by
    the browser as different JSON of the same segments (spaces, 1.0 and 1)."""
    text = text or ''
    if not text.startswith('['):
        return text
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if not isinstance(data, list) or not all(isinstance(seg, dict) for seg in data):
        return text
    return json.dumps([{key: _number(value) for key, value in seg.items()} for seg in data],
                      ensure_ascii=False, separators=(',', ':'))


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


def _opcodes(a, b):
    """The differing ranges of two lists: (tag, a from, a to, b from, b to)."""
    start, end = _shared_ends(a, b)
    matcher = SequenceMatcher(None, a[start:len(a) - end], b[start:len(b) - end], autojunk=False)
    return [(tag, start + i1, start + i2, start + j1, start + j2)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != 'equal']


def _changes(source, target):
    """What makes `target` from `source`, or None when that is not worked out.

    [from, to, pieces]: the pieces that replace source[from:to]. When as many
    pieces come as go (a renamed speaker), each is [start, end, middle]: what
    it shares with the piece it replaces is not repeated.
    """
    a, b = _pieces(source), _pieces(target)
    if max(len(a), len(b)) > MAX_COMPARED:
        return None
    out = []
    for _tag, i1, i2, j1, j2 in _opcodes(a, b):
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

def because(recording, reason):
    """Say what replaces the texts of this recording until the commit: a
    reason, or None when the replaced texts are not to be kept."""
    db.session.info.setdefault('version_reasons', {})[recording.id] = reason


def _is_kept_text(text):
    """Whether this is a text a person would want back, not an error or a
    note of the processing."""
    from src.utils.error_formatting import is_transcription_error
    return bool((text or '').strip()) and not is_transcription_error(text) and not text.startswith(
        ('[Summary', 'ERROR_JSON:', 'Processing failed'))


def _actor():
    """(user id, name of the API token) of this request, None where there is none."""
    from flask import has_request_context
    if not has_request_context():
        return None, None
    from flask_login import current_user
    from src.utils.token_auth import current_api_token
    token = current_api_token()
    return getattr(current_user, 'id', None), (getattr(token, 'name', None) or None) if token else None


def _only_names_differ(old, new):
    try:
        a, b = json.loads(old), json.loads(new)
    except ValueError:
        return False
    strip = ('speaker', 'speaker_id')
    return (isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and all(
        isinstance(x, dict) and isinstance(y, dict)
        and {k: v for k, v in x.items() if k not in strip} == {k: v for k, v in y.items() if k not in strip}
        for x, y in zip(a, b)))


def _shown(text):
    """The text without the links to saved speakers, which nobody sees."""
    return re.sub(r',"speaker_id":(?:\d+|null)(?=[,}])', '', text)


def _newest(session, recording_id, field):
    from src.models import TextVersion
    return session.execute(
        select(TextVersion).where(TextVersion.recording_id == recording_id, TextVersion.field == field)
        .order_by(TextVersion.id.desc()).limit(1)).scalar_one_or_none()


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
        for column in changed:
            history = sa_inspect(recording).attrs[column].history
            old = history.deleted[0] if history.deleted else session.execute(
                select(getattr(Recording, column)).where(Recording.id == recording.id)).scalar()
            _keep(session, recording, owner, FIELDS[column], old, getattr(recording, column), reason, now)


def _keep(session, recording, owner, field, old, new, reason, now):
    from src.models import TextVersion
    old, new = canonical(old), canonical(new)
    if _shown(old) == _shown(new):
        return
    if not _is_kept_text(old):
        # A canceled run puts the text back: it is no earlier version then
        newest = _newest(session, recording.id, field) if new else None
        if newest is not None and _unpack(newest.data) == new:
            _drop_newest(session, newest)
        return
    user_id, token_name = _actor()
    if reason is None:
        if user_id is None and field != 'summary':
            return  # the processing finishes its own transcript
        if user_id is None:
            reason = 'summarize'
        elif field == 'transcript' and _only_names_differ(old, new):
            reason = 'speakers'
        else:
            reason = 'edit'
    if user_id != owner.id:
        token_name = None
    newest = _newest(session, recording.id, field)
    if (newest is not None and reason in ('edit', 'speakers') and newest.reason == reason
            and newest.user_id == user_id and newest.token_name == token_name and now - newest.last_at < SESSION):
        newest.last_at = now
        return
    data = _pack(old)
    if newest is not None:
        _store_as_changes(newest, old)
    session.add(TextVersion(recording_id=recording.id, field=field, replaced_at=now, last_at=now, reason=reason,
                            user_id=user_id, token_name=token_name, is_whole=True, size=len(data), data=data))
    session.info.setdefault('version_limits', set()).add((recording.id, field))


def _store_as_changes(version, newer_text):
    """Store the version, until now the newest, as the changes from the text after it."""
    changes = _changes(newer_text, _unpack(version.data))
    if changes is None:
        return
    data = _pack(json.dumps(changes, ensure_ascii=False, separators=(',', ':')))
    if len(data) < version.size:
        version.data, version.size, version.is_whole = data, len(data), False


def _drop_newest(session, newest):
    """Delete the newest version; the one before it is then stored whole."""
    from src.models import TextVersion
    before = session.execute(
        select(TextVersion).where(TextVersion.recording_id == newest.recording_id, TextVersion.field == newest.field,
                                  TextVersion.id < newest.id).order_by(TextVersion.id.desc()).limit(1)
    ).scalar_one_or_none()
    if before is not None and not before.is_whole:
        text = _apply(_unpack(newest.data), json.loads(_unpack(before.data)))
        before.data = _pack(text)
        before.size, before.is_whole = len(before.data), True
    session.delete(newest)


def apply_limits(session):
    """Delete the oldest versions past the limits (the after_flush listener)."""
    from src.models import TextVersion
    touched = session.info.pop('version_limits', None)
    if not touched:
        return
    table = TextVersion.__table__
    most = system_settings.get('version_history_max_versions')
    limit = system_settings.get('version_history_max_kb') * 1024
    gone = []
    for recording_id in {rid for rid, _field in touched}:
        count, total = {}, 0
        # Newest first over all texts, so a limit takes the oldest of any text.
        # A version is made from the newer ones, so none after it is needed.
        for vid, field, size in session.execute(
                select(table.c.id, table.c.field, table.c.size).where(table.c.recording_id == recording_id)
                .order_by(table.c.id.desc())):
            count[field] = count.get(field, 0) + 1
            total += size
            if count[field] > most or total > limit:
                gone.append(vid)
    if gone:
        session.execute(table.delete().where(table.c.id.in_(gone)))


def prune(now=None):
    """Delete the versions older than version_history_days. Returns the count."""
    from src.models import TextVersion
    days = system_settings.get('version_history_days')
    if days <= 0:
        return 0
    horizon = (now or datetime.utcnow()) - timedelta(days=days)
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
    query = TextVersion.query.filter_by(recording_id=recording.id, field=field)
    days = system_settings.get('version_history_days')
    if days > 0:
        query = query.filter(TextVersion.replaced_at >= datetime.utcnow() - timedelta(days=days))
    return query.order_by(TextVersion.id.desc()).all()


def texts_from(recording, field, version_id):
    """(the text of the version, the text that replaced it), or None."""
    from src.models import TextVersion
    chain = (TextVersion.query.filter(TextVersion.recording_id == recording.id, TextVersion.field == field,
                                      TextVersion.id >= version_id).order_by(TextVersion.id.desc()).all())
    if not chain or chain[-1].id != version_id:
        return None
    after = canonical(getattr(recording, COLUMNS[field]))
    text = None
    for version in chain:
        if text is not None:
            after = text
        stored = _unpack(version.data)
        text = stored if version.is_whole else _apply(text, json.loads(stored))
    return text, after


def drop_if_newest(recording, version):
    """Delete the version when it is the newest of its text. The caller commits."""
    newest = _newest(db.session, recording.id, version.field)
    if newest is None or newest.id != version.id:
        return False
    _drop_newest(db.session, newest)
    return True
