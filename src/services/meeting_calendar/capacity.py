"""Whether the coming calendar meetings need more bots at the same time than allowed.

Computed on request from the stored rows of the connected calendars, for the
look-ahead window, with the rule that sends the bots (service.decide). Several
users in one meeting need one bot. The answers hold numbers and a time: no title, no
name and no user. Bots sent by hand cannot be foreseen and are not in it.
"""

from datetime import datetime, timedelta

from src.models import CalendarConnection, CalendarMeeting, CalendarSeries, User
from src.services.meeting_calendar import service as calendar
from src.utils import system_settings
from src.utils.dates import utc_iso

# The length of an event without an end
DEFAULT_LENGTH = timedelta(hours=1)


def _limit(key, default):
    return max(1, int(system_settings.get(key) or default))


def _wanted(now, user_id=None):
    """(user id, row id, meeting, start, end) of the meetings that get a bot."""
    end = now + timedelta(hours=calendar.lookahead_hours())
    query = (CalendarMeeting.query.join(User, User.id == CalendarMeeting.user_id)
             .filter(User.can_use_meeting_bot.is_(True), CalendarMeeting.state.in_(('scheduled', 'sent')),
                     CalendarMeeting.meeting_key.isnot(None), CalendarMeeting.start_at < end))
    connections = CalendarConnection.query.filter(CalendarConnection.status != 'reauth_required')
    paused = CalendarSeries.query.filter(CalendarSeries.paused_at.isnot(None))
    if user_id is not None:
        query = query.filter(CalendarMeeting.user_id == user_id)
        connections = connections.filter_by(user_id=user_id)
        paused = paused.filter_by(user_id=user_id)
    connections = {c.user_id: c for c in connections}
    paused = {(s.user_id, s.series_key) for s in paused}
    found = []
    for row in query:
        ends = row.end_at or row.start_at + DEFAULT_LENGTH
        connection = connections.get(row.user_id)
        if connection is None or ends <= now or ends <= row.start_at:
            continue
        if row.state == 'sent' or calendar.decide(connection, row, (row.user_id, row.series_key) in paused)[0]:
            found.append((row.user_id, row.id, row.meeting_key, max(row.start_at, now), ends))
    return found


def _most(meetings):
    """(number, time) of the most different meetings at one time. A meeting that
    starts when another one ends does not overlap it."""
    changes = sorted([(start, 1, key) for _, _, key, start, _ in meetings]
                     + [(end, 0, key) for _, _, key, _, end in meetings])
    open_now, most, when = {}, 0, None
    for moment, starts, key in changes:
        open_now[key] = open_now.get(key, 0) + (1 if starts else -1)
        if not open_now[key]:
            del open_now[key]
        if len(open_now) > most:
            most, when = len(open_now), moment
    return most, when


def _warning(most, allowed):
    needed, when = most
    return {'needed': needed, 'allowed': allowed, 'at': utc_iso(when)} if needed > allowed else None


def forecast(now=None):
    """{instance, user}: for the instance, and for the user with the most
    meetings at one time, {needed, allowed, at}, or None while the limit is enough."""
    if not calendar.is_enabled():
        return {'instance': None, 'user': None}
    meetings = _wanted(now or datetime.utcnow())
    by_user = {}
    for meeting in meetings:
        by_user.setdefault(meeting[0], []).append(meeting)
    # Of several users with the same number, the one whose meetings are first
    busiest = min((_most(own) for own in by_user.values()), key=lambda most: (-most[0], most[1]), default=(0, None))
    return {'instance': _warning(_most(meetings), _limit('meeting_bot_max_concurrent', 2)),
            'user': _warning(busiest, _limit('meeting_bot_max_per_user', 1))}


def over_limit(user_id, now=None):
    """The ids of the user's meetings for which the user may have no bot left:
    those that start while as many others as allowed are still on."""
    allowed = _limit('meeting_bot_max_per_user', 1)
    meetings = sorted(_wanted(now or datetime.utcnow(), user_id), key=lambda m: (m[3], m[1]))
    return {row_id for i, (_, row_id, key, start, _) in enumerate(meetings)
            if len({other for _, _, other, _, end in meetings[:i] if other != key and end > start}) >= allowed}
