"""Who gets which recording of a meeting bot.

Several users can ask for the bot of one meeting (MeetingBotRequest). When
the audio is ready, decide() creates the recordings, once per bot, in the
transaction that marks the bot with audio_ready_at:

- The owner is the organizer of the meeting if the organizer asked and the
  calendars show it (invitation.py), otherwise the first user who asked. The owner is not changed afterwards.
- With the setting meeting_bot_shared_recording (the default) the recording is
  shared with everybody else who asked, with editing and without sharing
  on, by src/api/shares.py (share_as_owner). The share is an ordinary one: the
  owner sees it and can lower or end it.
- Without the setting, while internal sharing is off, or when the share cannot
  be made, that user gets a recording of their own from the same audio.
- A user who joins, or is accepted by the owner, after that (give) gets a share or a recording of their own
  in the same way.

What belongs to one user stays with that user. The title, notes, tags and
folder of a request apply to the recording its user owns. On a shared
recording the notes become the personal notes of the user, the personal tags
are put on for the user alone, and the folder and the group tags are left
out, since they would share or move a recording of someone else.

settle() records the outcome of each request once its recording is stored or
given up. Every function here is called with the row of the bot locked
(service.py, _lock) and leaves the commit to the caller.
"""

from sqlalchemy.exc import IntegrityError

from src.database import db
from src.models import MeetingBotRequest, Recording, Tag, User
from src.services import recording_access
from src.utils import system_settings

PLATFORM_LABELS = {'teams': 'Teams', 'zoom': 'Zoom', 'google_meet': 'Google Meet', 'webex': 'Webex'}


def requests_of(bot_id):
    """The accepted requests for a bot, in the order in which the users asked:
    a user who waits for an answer or was declined has no part in the bot."""
    return (MeetingBotRequest.query.filter_by(bot_id=bot_id, status='accepted').populate_existing()
            .order_by(MeetingBotRequest.created_at, MeetingBotRequest.id).all())


def file_stem(bot, owner):
    """The name of the meeting's audio: "<Platform> meeting <date time>", in the owner's time."""
    from src.utils.timezones import to_user_local
    moment = to_user_local(bot.recording_started_at or bot.started_at or bot.created_at, owner)
    return f"{PLATFORM_LABELS.get(bot.platform, 'Online')} meeting {moment:%Y-%m-%d %H-%M}"


def shared_mode():
    """Whether the users who asked for one bot get one shared recording."""
    return bool(system_settings.get('meeting_bot_shared_recording')) and recording_access.sharing_enabled()


def _own_recording(bot, request, delivery):
    """A placeholder recording for the user of request; its audio is fetched next."""
    from src.services.recording_create import new_recording
    owner = db.session.get(User, request.user_id)
    recording = new_recording(owner.id, source='meeting_bot', status='STITCHING',
                              original_filename=file_stem(bot, owner) + '.mp3',
                              meeting_date=bot.recording_started_at, title=request.title)
    db.session.flush()
    request.delivery = delivery
    request.recording_id = recording.id
    return recording


def _share(recording, request):
    """Share recording with the user of request; False when it cannot be done."""
    from src.api.shares import share_as_owner
    if recording_access.share_of(recording, request.user_id) is None:
        try:
            with db.session.begin_nested():
                share_as_owner(recording, request.user_id, can_edit=True, can_reshare=False)
        except IntegrityError:
            if recording_access.share_of(recording, request.user_id) is None:
                return False
    request.delivery = 'share'
    request.recording_id = recording.id
    return True


def give(bot, request):
    """Give the user of request the recording of bot, whose owner is decided.
    Returns a new recording whose audio is to be fetched, or None for a share."""
    recording = db.session.get(Recording, bot.recording_id) if bot.recording_id is not None else None
    if recording is not None and shared_mode() and _share(recording, request):
        return None
    return _own_recording(bot, request, 'separate')


def decide(bot):
    """Create the recordings of bot: one for the owner, and what each other
    user who asked gets. Returns the recordings whose audio is to be fetched."""
    requests = requests_of(bot.id)
    if not requests:
        return []
    owner = next((r for r in requests if r.is_organizer), requests[0])
    recording = _own_recording(bot, owner, 'owner')
    bot.recording_id = recording.id
    others = [give(bot, r) for r in requests if r is not owner]
    return [recording] + [r for r in others if r is not None]


def _hand_over_own_things(recording, request):
    """The notes and personal tags of a user on a recording shared with them."""
    from src.services.auto_shares import ensure_recipient_state
    from src.services.tag_apply import attach_tags, tag_apply_error
    user = db.session.get(User, request.user_id)
    if not recording_access.can(user, recording, recording_access.OWN_STATE):
        return
    if request.notes:
        inbox = ensure_recipient_state(recording.id, user.id)
        # Notes the user wrote on the recording in the meantime are kept
        inbox.personal_notes = '\n\n'.join(text for text in (request.notes, inbox.personal_notes) if text)
    tags = [db.session.get(Tag, tag_id) for tag_id in request.tag_id_list()]
    attach_tags(recording, [tag for tag in tags if tag is not None and not tag.group_id
                            and not tag_apply_error(user, recording, tag)], by_owner=False)


def settle(bot):
    """Note the outcome of every request whose recording is stored or given up.

    Returns (waiting, failed): the recordings that still wait for their
    audio, and the requests that failed just now. A share whose recording was
    deleted before the audio arrived becomes a recording of the user's own.
    """
    waiting, failed = {}, []
    for request in requests_of(bot.id):
        if request.outcome is not None:
            continue
        recording = db.session.get(Recording, request.recording_id) if request.recording_id is not None else None
        if recording is None:
            if request.delivery == 'share':
                recording = _own_recording(bot, request, 'separate')
                waiting[recording.id] = recording
            else:
                # The user deleted the recording before its audio arrived
                request.outcome = 'done'
        elif recording.status == 'STITCHING':
            waiting[recording.id] = recording
        elif recording.status == 'FAILED' and not recording.audio_path:
            request.outcome = 'failed'
            failed.append(request)
        else:
            if request.delivery == 'share':
                _hand_over_own_things(recording, request)
            request.outcome = 'done'
    return list(waiting.values()), failed


def visible_recording_id(request, user):
    """The id of the recording a user gets, or None: there is none yet, or the
    owner has ended the share."""
    if request.recording_id is None or request.delivery != 'share':
        return request.recording_id
    recording = db.session.get(Recording, request.recording_id)
    return request.recording_id if recording_access.can(user, recording, recording_access.VIEW) else None
