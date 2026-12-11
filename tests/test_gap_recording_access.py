"""Access decisions that no route test reaches (src/services/recording_access.py).

A mutation run found answers of the access service that no test read: the
answer for a request without a user, the older check with a missing user or
recording, what a recipient may grant when they share a recording on, the
recipients of one recording among several, the bulk edit check when the
caller has no shares at hand, and the listing of a shared recording with an
empty transcript or without a status.

One owner has two recordings. `rec` is shared with viewer (view), editor
(edit), resharer (reshare) and both (edit and reshare); `other` is shared
with outsider and, view only, with editor. editor also owns `mine`.

SHARED-DB: users, recordings, shares and notices are removed afterwards.
"""

import secrets
from unittest.mock import patch

import pytest
from flask_login import AnonymousUserMixin

from src.app import app, db
from src.models import InternalShare, Notification, Recording, User
from src.services import recording_access as access

PEOPLE = ("owner", "viewer", "editor", "resharer", "both", "outsider", "stranger")
# who: (can_edit, can_reshare) of their share of `rec`
SHARES = {"viewer": (False, False), "editor": (True, False), "resharer": (False, True), "both": (True, True)}


@pytest.fixture
def cast():
    with app.app_context():
        s = secrets.token_hex(4)
        users = {key: User(username=f"ga{key[:5]}_{s}", email=f"ga{key}_{s}@local.test", password="x")
                 for key in PEOPLE}
        db.session.add_all(users.values())
        db.session.commit()
        ids = {key: user.id for key, user in users.items()}
        recordings = {
            "rec": Recording(user_id=ids["owner"], title="Budget", status="COMPLETED", original_filename="a.wav",
                             transcription="We discussed the budget."),
            "other": Recording(user_id=ids["owner"], title="Hiring", status="COMPLETED",
                               original_filename="b.wav", transcription="We discussed hiring."),
            "mine": Recording(user_id=ids["editor"], title="Notes", status="COMPLETED",
                              original_filename="c.wav", transcription="My own notes."),
        }
        db.session.add_all(recordings.values())
        db.session.commit()
        ids.update({key: recording.id for key, recording in recordings.items()})
        for who, (can_edit, can_reshare) in SHARES.items():
            db.session.add(InternalShare(recording_id=ids["rec"], owner_id=ids["owner"],
                                         shared_with_user_id=ids[who], can_edit=can_edit, can_reshare=can_reshare))
        for who in ("outsider", "editor"):
            db.session.add(InternalShare(recording_id=ids["other"], owner_id=ids["owner"],
                                         shared_with_user_id=ids[who], can_edit=False, can_reshare=False))
        db.session.commit()
        with patch("src.app.ENABLE_INTERNAL_SHARING", True):
            yield ids
        db.session.rollback()
        user_ids = [ids[key] for key in PEOPLE]
        recording_ids = [ids[key] for key in recordings]
        InternalShare.query.filter(InternalShare.recording_id.in_(recording_ids)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recording_ids)).delete(synchronize_session=False)
        Notification.query.filter(Notification.user_id.in_(user_ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        db.session.commit()


def _recording(cast, key="rec"):
    return db.session.get(Recording, cast[key])


def _user(cast, who):
    return db.session.get(User, cast[who])


# --- no user ------------------------------------------------------------------

@pytest.mark.parametrize("action", access.ACTIONS)
@pytest.mark.parametrize("visitor", ["no user", "anonymous user"])
def test_a_request_without_a_user_may_do_nothing(cast, visitor, action):
    user = None if visitor == "no user" else AnonymousUserMixin()
    assert access.can(user, _recording(cast), action) is False
    assert access.refusal(user, _recording(cast), action) == access.NOT_FOUND


def test_the_older_check_refuses_a_missing_user_and_a_missing_recording(cast):
    recording, owner = _recording(cast), _user(cast, "owner")
    assert access.has_recording_access(recording, owner) is True
    assert access.has_recording_access(None, owner) is False
    assert access.has_recording_access(recording, None) is False
    assert access.has_recording_access(recording, AnonymousUserMixin()) is False


# --- sharing a recording on ---------------------------------------------------

@pytest.mark.parametrize("who,can_edit,can_reshare", [
    ("owner", True, True),
    ("both", True, True),
    ("resharer", False, True),
    # Without the reshare right a recipient grants nothing, not even the edit right they hold
    ("editor", False, False),
    ("viewer", False, False),
    ("stranger", False, False),
])
def test_a_person_grants_at_most_the_rights_of_their_own_share(cast, who, can_edit, can_reshare):
    granted = access.grantable_permissions(_recording(cast), _user(cast, who))
    assert granted == {"can_edit": can_edit, "can_reshare": can_reshare}


@pytest.mark.parametrize("who,requested,refused_with", [
    ("viewer", {"can_reshare": True}, "reshare_reshare_not_permitted"),
    ("viewer", {"can_edit": True}, "reshare_edit_not_permitted"),
    ("viewer", {}, None),
    ("editor", {"can_reshare": True}, "reshare_reshare_not_permitted"),
    ("resharer", {"can_reshare": True}, None),
    ("resharer", {"can_edit": True, "can_reshare": True}, "reshare_edit_not_permitted"),
    ("both", {"can_edit": True, "can_reshare": True}, None),
    ("owner", {"can_edit": True, "can_reshare": True}, None),
])
def test_a_recipient_cannot_grant_a_right_they_do_not_hold(cast, who, requested, refused_with):
    assert access.reshare_refusal(_recording(cast), _user(cast, who), requested) == refused_with


# --- the recipients of a recording --------------------------------------------

def test_the_recipients_are_those_of_the_one_recording(cast):
    assert sorted(access.recipient_ids(cast["rec"])) == sorted(cast[who] for who in SHARES)
    assert sorted(access.recipient_ids(cast["other"])) == sorted([cast["outsider"], cast["editor"]])


def test_a_recording_has_no_recipients_while_sharing_is_off(cast):
    with patch("src.app.ENABLE_INTERNAL_SHARING", False):
        assert access.recipient_ids(cast["rec"]) == []
        # The tombstones of a deleted recording still reach them
        assert sorted(access.recipient_ids(cast["rec"], any_setting=True)) == sorted(cast[who] for who in SHARES)


# --- many recordings ----------------------------------------------------------

def test_the_bulk_edit_check_reads_the_shares_of_the_user_itself(cast):
    recordings = [_recording(cast, key) for key in ("rec", "other", "mine")]
    # editor: an edit share of rec, a view share of other, the owner of mine
    assert access.editable_recording_ids(recordings, _user(cast, "editor")) == {cast["rec"], cast["mine"]}
    assert access.editable_recording_ids(recordings, _user(cast, "viewer")) == set()


@pytest.mark.parametrize("status,transcript,listed", [
    ("PROCESSING", "", False),      # an empty transcript is no transcript
    ("PROCESSING", "x", True),
    (None, None, True),             # a row without a status is not waiting for a transcript
])
def test_a_shared_recording_waiting_for_its_first_transcript_is_not_listed(cast, status, transcript, listed):
    recording = _recording(cast)
    recording.status, recording.transcription, recording.completed_at = status, transcript, None
    db.session.commit()
    assert (cast["rec"] in access.get_accessible_recording_ids(cast["viewer"])) is listed
    assert access.shared_recording_listed(recording) is listed
    # The owner's own list is not affected
    assert cast["rec"] in access.get_accessible_recording_ids(cast["owner"])
