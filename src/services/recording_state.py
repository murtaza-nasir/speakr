"""Per-user archive state (#394).

Archive works like inbox and star: the owner's value lives on the recording,
and each user a recording is shared with keeps their own value on their
SharedRecordingState row, so archiving a shared recording never hides it for
anyone else.
"""

from sqlalchemy import select

from src.services.recording_access import is_owner
from src.database import db
from src.models.sharing import SharedRecordingState


def _state(recording, user):
    return SharedRecordingState.query.filter_by(recording_id=recording.id, user_id=user.id).first()


def get_user_archived(recording, user):
    if is_owner(recording, user):
        return bool(recording.is_archived)
    state = _state(recording, user)
    return bool(state and state.is_archived)


def set_user_archived(recording, user, value, commit=True):
    value = bool(value)
    if is_owner(recording, user):
        recording.is_archived = value
    else:
        state = _state(recording, user)
        if not state:
            state = SharedRecordingState(recording_id=recording.id, user_id=user.id,
                                         is_inbox=True, is_highlighted=False)
            db.session.add(state)
        state.is_archived = value
    if commit:
        db.session.commit()
    return value


def parse_archived_flag(value):
    """Strict boolean for an API is_archived field; None when it is not one.

    The same lenient reading as every other flag field (parse_flag in
    src/utils/request_body.py): bool("false") is True, so a string must be
    parsed, not cast.
    """
    from src.utils.request_body import parse_flag
    return parse_flag(value)


def archived_condition(recording_model, user_id):
    """SQL condition: the recording is archived for this user.

    NULL counts as not archived, so rows written before the column existed
    can never disappear from the list.
    """
    shared_archived = select(SharedRecordingState.recording_id).where(
        db.and_(SharedRecordingState.user_id == user_id,
                db.func.coalesce(SharedRecordingState.is_archived, False) == True)  # noqa: E712
    ).scalar_subquery()
    return db.or_(
        db.and_(recording_model.user_id == user_id,
                db.func.coalesce(recording_model.is_archived, False) == True),  # noqa: E712
        recording_model.id.in_(shared_archived),
    )


def set_user_notes(recording, user, notes):
    """The owner writes the recording's notes; anyone else writes their own
    personal notes and never sees or changes the owner's (mailr spec Q2)."""
    if is_owner(recording, user):
        recording.notes = notes
        return
    state = _state(recording, user)
    if not state:
        state = SharedRecordingState(recording_id=recording.id, user_id=user.id,
                                     is_inbox=True, is_highlighted=False)
        db.session.add(state)
    state.personal_notes = notes



def user_notes_condition(recording_model, user_id, contains):
    """SQL condition: the user's own notes of the recording match.

    contains(column) builds the match on a notes column. The owner's notes
    are the recording's; anyone else's are their personal notes
    (SharedRecordingState), never the owner's (mailr spec Q2), as in
    Recording.get_user_notes.
    """
    personal = select(SharedRecordingState.recording_id).where(
        db.and_(SharedRecordingState.user_id == user_id, contains(SharedRecordingState.personal_notes))
    ).scalar_subquery()
    return db.or_(
        db.and_(recording_model.user_id == user_id, contains(recording_model.notes)),
        db.and_(recording_model.user_id != user_id, recording_model.id.in_(personal)),
    )


def user_notes_by_id(recording, user_id):
    """Recording.get_user_notes for a user known by id (the assistant tools)."""
    from src.models import User
    user = db.session.get(User, user_id)
    return recording.get_user_notes(user) if user is not None else None
