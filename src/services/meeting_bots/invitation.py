"""Whether two users were invited to the same meeting, by their calendars.

A bot that is in a meeting was admitted by the host for the user who sent it.
Another user joins the request without a question only with the same
calendar invitation (proof). A meeting link or a meeting number proves nothing:
it can be forwarded, guessed or read on a screen.

- The invitation is the iCalUId of the event, which every calendar the
  invitation is in has in common, with the original start of the occurrence.
  An event a user creates has an id of its own. It is stored as a keyed hash.
- The events of both users must lead to the meeting of the bot, at the time
  the bot was sent: an occurrence of last week proves nothing for today.
- An invitation counts, on both sides, only once its user has accepted it or
  organizes the event. Anyone can send an invitation with the link of somebody
  else's meeting, and Outlook puts it into the calendar unasked: sent to the
  user of the bot it would open the recording, and sent to an invited person it
  would lead them to the bot of the stranger, who then owns the recording. With
  two different accepted invitations to the same meeting there is no telling
  which one is real, and neither counts.
- A user is the organizer when the user organizes an event whose own online
  meeting is this one, and, for a bot somebody else sent, the calendar of the
  user who has the bot names the mailbox of the first user as the organizer.
  The second condition is one that a user cannot set in the own calendar.

A user who accepts the invitation of a stranger and has no other event for the
meeting joins the bot of the stranger. That is what the user agreed to.

What a user can still forge: a calendar file can be imported with an id of the
user's choice, so whoever knows the id of an invitation can copy it. The id
is not in the link; it is in the invitation itself.
"""

from datetime import datetime, timedelta

from src.models import CalendarConnection, CalendarMeeting
from src.services.meeting_bots.meeting_key import keyed_hash, meeting_key
from src.services.meeting_bots.platforms import MeetingUrlError

_INVITATION = b'speakr calendar invitation v1'
_ADDRESS = b'speakr calendar organizer v1'

# A bot belongs to an event when it was sent this long before its start at
# the earliest, or after its end at the latest (a meeting that runs over).
BEFORE_START = timedelta(hours=1)
AFTER_END = timedelta(minutes=30)
# The length of an event without an end
DEFAULT_LENGTH = timedelta(hours=1)
# An event the calendar has not shown for longer than this may be gone
SEEN_WITHIN = timedelta(hours=1)


def invitation_hash(invitation):
    return keyed_hash(invitation, _INVITATION) if invitation else None


def address_hash(address):
    return keyed_hash(address.strip().lower(), _ADDRESS) if address and address.strip() else None


def keys_of(urls):
    """The meeting keys of those links that lead to a meeting."""
    keys = set()
    for url in urls:
        try:
            keys.add(meeting_key(url))
        except MeetingUrlError:
            continue
    return keys


def _events(user_ids, meeting, at):
    """The events of the users that lead to the meeting and were on at that time."""
    rows = CalendarMeeting.query.filter(
        CalendarMeeting.user_id.in_(list(user_ids)), CalendarMeeting.meeting_key == meeting,
        CalendarMeeting.invitation_hash.isnot(None), CalendarMeeting.state != 'cancelled',
        CalendarMeeting.start_at <= at + BEFORE_START, CalendarMeeting.last_seen_at >= at - SEEN_WITHIN).all()
    return [row for row in rows if (row.end_at or row.start_at + DEFAULT_LENGTH) + AFTER_END >= at]


def own(user_id, meeting, at=None):
    """(hash, organizer) of the invitation a user who sends a bot has for the
    meeting: one that others can be compared with, or (None, organizer)."""
    if meeting is None:
        return None, False
    events = [row for row in _events([user_id], meeting, at or datetime.utcnow()) if row.accepted]
    hashes = {row.invitation_hash for row in events}
    return (hashes.pop() if len(hashes) == 1 else None), any(row.hosts_meeting for row in events)


def proof(user_id, bot, requests):
    """(hash, organizer) of the invitation the user has in common with one of
    requests (the accepted ones of the bot); (None, False) without one."""
    others = [request for request in requests if request.user_id != user_id and request.invitation_hash]
    if not others or bot.meeting_hash is None:
        return None, False
    mine, organizer = own(user_id, bot.meeting_hash, bot.created_at)
    if mine is None or mine not in {request.invitation_hash for request in others}:
        return None, False
    return mine, organizer and _named_organizer(user_id, bot, others, {mine})


def _named_organizer(user_id, bot, others, shared):
    """Whether the calendar of another user names the mailbox of this one as the organizer."""
    connection = CalendarConnection.query.filter_by(user_id=user_id).first()
    mailbox = address_hash(connection.account_email) if connection is not None else None
    if mailbox is None:
        return False
    holders = [request.user_id for request in others if request.invitation_hash in shared]
    return any(row.organizer_hash == mailbox and row.accepted and row.invitation_hash in shared
               for row in _events(holders, bot.meeting_hash, bot.created_at))
