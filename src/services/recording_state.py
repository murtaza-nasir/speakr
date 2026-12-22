"""Per-user archive state (#394).

Archive works like inbox and star: the owner's value lives on the recording,
and each user a recording is shared with keeps their own value on their
SharedRecordingState row, so archiving a shared recording never hides it for
anyone else. Inbox and highlighted status live here too, likewise with the
owner's value on the Recording and each shared user's value on their
SharedRecordingState row.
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


def get_user_recording_status(recording, user):
    """
    Get the inbox and highlighted status for a recording from a user's perspective.

    For owners: Returns status from Recording model
    For shared recipients: Returns status from SharedRecordingState (creates default if not exists)

    Args:
        recording: Recording object
        user: User object (typically current_user)

    Returns:
        Tuple of (is_inbox, is_highlighted)
    """
    # Owner uses the Recording model's global fields
    if is_owner(recording, user):
        return (recording.is_inbox, recording.is_highlighted)

    # Shared recipient uses SharedRecordingState
    state = _state(recording, user)

    if state:
        return (state.is_inbox, state.is_highlighted)
    else:
        # Return defaults if no state exists yet (inbox=True, highlighted=False)
        return (True, False)


def set_user_recording_status(recording, user, is_inbox=None, is_highlighted=None, commit=True):
    """
    Set the inbox and/or highlighted status for a recording from a user's perspective.

    For owners: Updates Recording model
    For shared recipients: Updates or creates SharedRecordingState

    Args:
        recording: Recording object
        user: User object (typically current_user)
        is_inbox: Boolean or None (None means don't change)
        is_highlighted: Boolean or None (None means don't change)
        commit: False leaves the commit to the caller (the API v1 PATCH routes)

    Returns:
        Tuple of (is_inbox, is_highlighted) after update
    """
    # Owner updates the Recording model's global fields
    if is_owner(recording, user):
        if is_inbox is not None:
            recording.is_inbox = is_inbox
        if is_highlighted is not None:
            recording.is_highlighted = is_highlighted
        if commit:
            db.session.commit()
        return (recording.is_inbox, recording.is_highlighted)

    # Shared recipient uses SharedRecordingState
    state = _state(recording, user)

    if not state:
        # Create new state with defaults
        state = SharedRecordingState(
            recording_id=recording.id,
            user_id=user.id,
            is_inbox=True,
            is_highlighted=False
        )
        db.session.add(state)

    # Update the requested fields
    if is_inbox is not None:
        state.is_inbox = is_inbox
    if is_highlighted is not None:
        state.is_highlighted = is_highlighted

    if commit:
        db.session.commit()
    return (state.is_inbox, state.is_highlighted)


def enrich_recording_dict_with_user_status(recording_dict, recording, user):
    """
    Enrich a recording dictionary with per-user status (inbox, highlighted).

    This should be called after recording.to_dict() or recording.to_list_dict()
    to replace the owner's status with the current user's per-user status.

    Args:
        recording_dict: Dictionary from recording.to_dict() or recording.to_list_dict()
        recording: Recording object
        user: User object (typically current_user)

    Returns:
        The enriched recording_dict (modified in place, but also returned for convenience)
    """
    user_inbox, user_highlighted = get_user_recording_status(recording, user)
    recording_dict['is_inbox'] = user_inbox
    recording_dict['is_highlighted'] = user_highlighted
    recording_dict['is_archived'] = get_user_archived(recording, user)
    return recording_dict
