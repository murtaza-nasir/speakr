"""Meeting calendar: a meeting bot for the meetings of the user's calendar.

A user connects an Outlook calendar (microsoft.py) in Account settings and
chooses which meetings get a bot: none, all online meetings, those the user
organises, those organised by someone of an internal domain, or those with
a keyword in the subject or text. A switch per meeting overrides the choice.
The rules held here:

- Who: a user who may send meeting bots (can_use_meeting_bot), on an
  instance with meeting bots, the Microsoft app registration
  (MS_CALENDAR_*) and the system setting meeting_calendar_enabled. Without
  them the feature is not shown, and connections are not read.
- The sync (sync_once, every MEETING_CALENDAR_SYNC_INTERVAL_SECONDS on one
  process) reads each connected calendar for the next
  MEETING_CALENDAR_LOOKAHEAD_HOURS. Each event becomes or updates one
  CalendarMeeting row: its time, title, platform, people and what the rules
  decide. Organizer and attendees are only shown to the user whose calendar
  it is.
  The meeting link is taken from the online meeting, else from the location
  or the text, and is accepted only through the meeting-bot link check
  (src/services/meeting_bots/platforms.py). It is used in the same pass and
  never stored or logged.
- The bot: meeting_calendar_lead_seconds before the start, the meeting's
  bot is sent through meeting_bots.service.create, in the name of the
  user, so the permission, the storage quota, the transcription budget and
  the limits per user and per instance apply as for a bot sent by hand. A
  refusal that can pass (a limit, the provider) is tried again on the next
  pass until JOIN_LATE_MINUTES after the start; any other ends as missed.
- One bot per meeting: when a bot is in the meeting already, for this user
  or another one, the user joins that request, and the row follows the
  user's own request.
- Once: one row per event and user, so a meeting gets one bot. A meeting
  moved after its bot was sent (or after it was missed) gets one again at
  its new start; a cancelled or removed meeting gets none.
- Series: a bot of a series that is not admitted SERIES_PAUSE_AFTER times
  in a row pauses that series; the user resumes it in the meeting list.
- Audit: calendar.connected, .disconnected, .settings_changed,
  .reauth_required and .series_paused; the bot itself is meeting_bot.created
  with origin calendar. Never a token, a link, a meeting title or a name.
"""

import base64
import hashlib
import logging
import os
import secrets
import time
from datetime import datetime, timedelta

from src.database import db
from src.models import User
from src.models.meeting_calendar import (
    CHOICES, DEFAULT_KEYWORD, KEYWORD_MAX_LENGTH, MODES, SERIES_PAUSE_AFTER,
    CalendarConnection, CalendarMeeting, CalendarSeries,
)
from src.services.meeting_calendar import crypto, microsoft
from src.services.meeting_calendar.microsoft import CalendarProviderError, GraphClient
from src.utils import system_settings
from src.utils.dates import utc_iso

logger = logging.getLogger(__name__)

DEFAULT_SYNC_INTERVAL_SECONDS = 60
DEFAULT_LOOKAHEAD_HOURS = 12
# A week: every calendar is read in full on each pass, and a full week stays
# below the number of events one pass reads (PAGE_SIZE * MAX_PAGES).
MAX_LOOKAHEAD_HOURS = 168
# A bot is still sent this long after the start (a refusal that can pass, or
# a pass that came late); after that the meeting is missed.
JOIN_LATE_MINUTES = 15
# The access token is renewed when it ends within this time.
TOKEN_MARGIN = timedelta(minutes=5)
# Rows of meetings that ended longer ago than this are removed.
KEEP_DAYS = 7
# The sign-in started in Account settings must come back within this time.
OAUTH_STATE_TTL_SECONDS = 600
SESSION_KEY = 'meeting_calendar_oauth'
# The list shows whatever one pass can read.
UPCOMING_LIMIT = microsoft.PAGE_SIZE * microsoft.MAX_PAGES

# Refusals of meeting_bots.service.create that can pass by the next pass.
_RETRY_CODES = frozenset({'limit_user', 'limit_instance', 'provider_error', 'not_configured', 'bot_leaving'})
# States in which the meeting was handled: a bot was sent or it was given up.
_HANDLED_STATES = ('sent', 'recorded', 'not_admitted', 'failed', 'missed')


# responseStatus of Graph for a meeting the user agreed to.
ACCEPTED_RESPONSES = frozenset({'accepted', 'tentativelyaccepted', 'organizer'})
# Mail services open to everyone: a shared address domain there says nothing
# about an organization, so it is never taken as the internal domain.
PUBLIC_MAIL_DOMAINS = frozenset({
    'outlook.com', 'hotmail.com', 'live.com', 'msn.com', 'gmail.com', 'googlemail.com', 'yahoo.com',
    'icloud.com', 'me.com', 'aol.com', 'gmx.com', 'gmx.net', 'gmx.de', 'web.de', 'proton.me',
    'protonmail.com', 'mail.com', 'yandex.com', 'qq.com', '163.com', 'mail.ru',
})


class CalendarRefused(Exception):
    """A request refused with an api_error code and an HTTP status."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


# --- Configuration -------------------------------------------------------------

def _int_env(name, default, minimum):
    try:
        return max(minimum, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def sync_interval_seconds():
    return _int_env('MEETING_CALENDAR_SYNC_INTERVAL_SECONDS', DEFAULT_SYNC_INTERVAL_SECONDS, 15)


def lookahead_hours():
    return min(MAX_LOOKAHEAD_HOURS, _int_env('MEETING_CALENDAR_LOOKAHEAD_HOURS', DEFAULT_LOOKAHEAD_HOURS, 1))


def lead_seconds():
    try:
        return min(600, max(0, int(system_settings.get('meeting_calendar_lead_seconds') or 0)))
    except (TypeError, ValueError):
        return 60


def internal_domains(connection=None, user=None):
    """The domains whose organisers are internal: MEETING_CALENDAR_INTERNAL_DOMAINS,
    else the domain of the connected mailbox, else that of the user's address.
    None for a mailbox at a public mail service."""
    configured = [d.strip().lower().lstrip('@') for d in
                  (os.environ.get('MEETING_CALENDAR_INTERNAL_DOMAINS') or '').split(',') if d.strip()]
    if configured:
        return configured
    for address in (getattr(connection, 'account_email', None), getattr(user, 'email', None)):
        if isinstance(address, str) and '@' in address:
            domain = address.rsplit('@', 1)[1].strip().lower()
            return [] if domain in PUBLIC_MAIL_DOMAINS else [domain]
    return []


def is_configured():
    """Whether the instance can offer the feature at all: meeting bots and the app registration."""
    from src.services.meeting_bots import service as bots
    return bool(microsoft.is_configured() and microsoft.redirect_uri() and bots.is_configured())


def is_enabled():
    return is_configured() and bool(system_settings.get('meeting_calendar_enabled'))


def available_for(user):
    from src.services.meeting_bots import service as bots
    return is_enabled() and bots.user_allowed(user)


def _connection(user):
    return CalendarConnection.query.filter_by(user_id=user.id).first()


def config_for(user, now=None):
    """GET /api/meeting-calendar: what Account settings shows."""
    if not available_for(user):
        return {'available': False}
    connection = _connection(user)
    return {
        'available': True,
        'provider': 'microsoft',
        'connection': connection.to_dict() if connection else None,
        'modes': list(MODES),
        'default_keyword': DEFAULT_KEYWORD,
        'keyword_max_length': KEYWORD_MAX_LENGTH,
        'internal_domains': internal_domains(connection, user),
        'lead_seconds': lead_seconds(),
        'lookahead_hours': lookahead_hours(),
        'meetings': upcoming_for(user, now) if connection else [],
    }


# --- Connecting ------------------------------------------------------------------

def _pkce_pair():
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=')
    return verifier, challenge.decode('ascii')


def start_connect(user, store):
    """The Microsoft sign-in address for user; the state and the PKCE verifier
    are kept in store (the Flask session) for the callback."""
    if not available_for(user):
        raise CalendarRefused('calendar_not_available', 404)
    state = secrets.token_urlsafe(32)
    verifier, challenge = _pkce_pair()
    store[SESSION_KEY] = {'state': state, 'verifier': verifier, 'user_id': user.id, 'at': int(time.time())}
    return microsoft.authorize_url(state, challenge, login_hint=user.email)


def finish_connect(user, args, store, client=None):
    """The callback: check the state, redeem the code, store the connection.
    CalendarRefused with the reason for every failure; the pending sign-in
    is used up either way."""
    pending = store.pop(SESSION_KEY, None)
    if not available_for(user):
        raise CalendarRefused('calendar_not_available', 404)
    if not isinstance(pending, dict) or pending.get('user_id') != user.id \
            or not secrets.compare_digest(str(pending.get('state') or '').encode(), str(args.get('state') or '').encode()) \
            or time.time() - int(pending.get('at') or 0) > OAUTH_STATE_TTL_SECONDS:
        raise CalendarRefused('calendar_state_invalid')
    if args.get('error'):
        raise CalendarRefused('calendar_consent_denied')
    code = args.get('code')
    if not isinstance(code, str) or not code:
        raise CalendarRefused('calendar_state_invalid')
    client = client or GraphClient()
    try:
        tokens = client.redeem_code(code, pending['verifier'])
        if not any(s.lower().endswith('calendars.read') for s in tokens.scopes):
            raise CalendarRefused('calendar_scope_missing')
        if not tokens.refresh_token:
            raise CalendarRefused('calendar_scope_missing')
        account = client.calendar_owner(tokens.access_token)
    except CalendarProviderError as e:
        logger.warning(f"Calendar of user {user.id} could not be connected: {e}")
        raise CalendarRefused('calendar_provider_error', 502)
    db.session.refresh(user)
    if not available_for(user):
        # The permission was withdrawn while the provider was asked
        raise CalendarRefused('calendar_not_available', 404)
    now = datetime.utcnow()
    connection = _connection(user)
    if connection is None:
        connection = CalendarConnection(user_id=user.id, provider='microsoft', mode='off', created_at=now)
        db.session.add(connection)
    connection.account_email = account
    connection.refresh_token = crypto.encrypt(tokens.refresh_token)
    connection.access_token = crypto.encrypt(tokens.access_token)
    connection.access_token_expires_at = tokens.expires_at
    connection.status = 'connected'
    connection.last_error = None
    connection.updated_at = now
    from src.services import audit
    audit.record_in_tx('calendar.connected', target_user_id=user.id, details={'provider': 'microsoft'})
    db.session.commit()
    logger.info(f"Calendar connected for user {user.id} (microsoft)")
    return connection


def remove_connection(user, reason, **actor):
    """Remove the user's connection, its tokens and its meetings; bots already
    sent stay. The caller commits. False without a connection."""
    connection = _connection(user)
    if connection is None:
        return False
    _forget(user.id)
    db.session.delete(connection)
    from src.services import audit
    audit.record_in_tx('calendar.disconnected', target_user_id=user.id,
                       details={'provider': connection.provider, 'reason': reason}, **actor)
    return True


def follow_permission(user):
    """Remove the connection of a user who may no longer send meeting bots.

    Without the permission no bot is sent, and the user no longer sees the
    settings to remove the connection there. The caller commits. True when a
    connection was removed.
    """
    # The permission only: the connection of an account that the LDAP directory
    # check turned off is kept for the case that it is turned on again.
    if user.can_use_meeting_bot:
        return False
    return remove_connection(user, 'permission_withdrawn')


def disconnect(user):
    """DELETE /api/meeting-calendar: the user removes the connection."""
    if not remove_connection(user, 'user'):
        return False
    db.session.commit()
    logger.info(f"Calendar disconnected for user {user.id}")
    return True


def _forget(user_id):
    CalendarMeeting.query.filter_by(user_id=user_id).delete(synchronize_session=False)
    CalendarSeries.query.filter_by(user_id=user_id).delete(synchronize_session=False)


def save_settings(user, data):
    """PUT /api/meeting-calendar/settings: {mode, keyword}, either may be left out."""
    if not available_for(user):
        raise CalendarRefused('calendar_not_available', 404)
    connection = _connection(user)
    if connection is None:
        raise CalendarRefused('calendar_not_connected', 404)
    mode = data.get('mode', connection.mode)
    if mode not in MODES:
        raise CalendarRefused('invalid_calendar_mode')
    if 'keyword' in data:
        keyword = data.get('keyword')
        if keyword is None:
            keyword = ''
        if not isinstance(keyword, str) or len(keyword.strip()) > KEYWORD_MAX_LENGTH:
            raise CalendarRefused('invalid_calendar_keyword')
        connection.keyword = keyword.strip() or None
    if mode == 'keyword' and not (connection.keyword or DEFAULT_KEYWORD).strip():
        raise CalendarRefused('invalid_calendar_keyword')
    changed = mode != connection.mode
    connection.mode = mode
    connection.updated_at = datetime.utcnow()
    if changed:
        from src.services import audit
        audit.record_in_tx('calendar.settings_changed', target_user_id=user.id, details={'mode': mode})
    db.session.commit()
    return connection


def _own_meeting(user, meeting_id):
    meeting = db.session.get(CalendarMeeting, meeting_id)
    if meeting is None or meeting.user_id != user.id:
        raise CalendarRefused('calendar_meeting_not_found', 404)
    return meeting


def set_choice(user, meeting_id, choice):
    """PUT /api/meeting-calendar/meetings/<id>: auto, on or off for one meeting.
    On also resumes the meeting's series when it was paused."""
    if not available_for(user):
        raise CalendarRefused('calendar_not_available', 404)
    if choice not in CHOICES:
        raise CalendarRefused('invalid_calendar_choice')
    meeting = _own_meeting(user, meeting_id)
    meeting.choice = choice
    if choice == 'on':
        series = _series(user.id, meeting.series_key, create=False)
        if series is not None:
            series.paused_at = None
            series.not_admitted_count = 0
    db.session.commit()
    return meeting


def resume_series(user, meeting_id):
    """POST /api/meeting-calendar/meetings/<id>/resume: the series gets bots again."""
    if not available_for(user):
        raise CalendarRefused('calendar_not_available', 404)
    meeting = _own_meeting(user, meeting_id)
    series = _series(user.id, meeting.series_key, create=False)
    if series is not None:
        series.paused_at = None
        series.not_admitted_count = 0
        db.session.commit()
    return meeting


# --- The decision -----------------------------------------------------------------

def _series(user_id, key, create=True):
    series = CalendarSeries.query.filter_by(user_id=user_id, series_key=key).first()
    if series is None and create:
        series = CalendarSeries(user_id=user_id, series_key=key, not_admitted_count=0)
        db.session.add(series)
    return series


def decide(connection, meeting, series_paused):
    """(gets a bot, why): why is choice, mode, no_link,
    series_paused or not_accepted."""
    if meeting.platform is None:
        return False, 'no_link'
    if meeting.choice == 'on':
        return True, 'choice'
    if meeting.choice == 'off':
        return False, 'choice'
    if series_paused:
        return False, 'series_paused'
    mode = connection.mode
    if (mode == 'all' or (mode == 'keyword' and meeting.has_keyword)
            or (mode == 'internal_organizer' and meeting.organizer_internal)):
        # Anyone can send an invitation with a link and the keyword, and a
        # mail domain can be shared by strangers; an invitation must not bring
        # a bot to a meeting the user has not agreed to.
        if not (meeting.accepted or meeting.is_organizer):
            return False, 'not_accepted'
        return True, 'mode'
    if mode == 'organizer':
        return bool(meeting.is_organizer), 'mode'
    return False, 'mode'


def _meeting_dict(connection, meeting, paused_keys, over_limit=frozenset()):
    paused = meeting.series_key in paused_keys
    wanted, why = decide(connection, meeting, paused)
    return {
        'id': meeting.id,
        'title': meeting.title,
        'organizer': meeting.organizer_name,
        'attendees': meeting.attendees,
        'start_at': utc_iso(meeting.start_at),
        'end_at': utc_iso(meeting.end_at),
        'platform': meeting.platform,
        'is_organizer': bool(meeting.is_organizer),
        'choice': meeting.choice,
        'state': meeting.state,
        'reason': meeting.reason,
        'gets_bot': wanted,
        'decided_by': why,
        'series_paused': paused,
        'bot_id': meeting.bot_id,
        # Other meetings of the user at the same time may use up the limit
        'may_lack_bot': meeting.state == 'scheduled' and meeting.id in over_limit,
    }


def upcoming_for(user, now=None):
    """The user's meetings that have not ended, by start (at most UPCOMING_LIMIT)."""
    now = now or datetime.utcnow()
    connection = _connection(user)
    if connection is None:
        return []
    meetings = (CalendarMeeting.query
                .filter(CalendarMeeting.user_id == user.id,
                        CalendarMeeting.state != 'cancelled',
                        db.or_(CalendarMeeting.end_at >= now,
                               db.and_(CalendarMeeting.end_at.is_(None), CalendarMeeting.start_at >= now)))
                .order_by(CalendarMeeting.start_at, CalendarMeeting.id)
                .limit(UPCOMING_LIMIT).all())
    paused = {s.series_key for s in CalendarSeries.query.filter(
        CalendarSeries.user_id == user.id, CalendarSeries.paused_at.isnot(None)).all()}
    from src.services.meeting_calendar import capacity
    over_limit = capacity.over_limit(user.id, now)
    return [_meeting_dict(connection, m, paused, over_limit) for m in meetings]


# --- The sync -----------------------------------------------------------------------

def sync_once(now=None, client=None):
    """One pass over every connected calendar; returns the number of bots sent."""
    now = now or datetime.utcnow()
    # Old meetings go even while the feature is off
    purge(now)
    if not is_enabled():
        return 0
    client = client or GraphClient()
    sent = 0
    ids = [row.id for row in db.session.query(CalendarConnection.id)
           .filter(CalendarConnection.status != 'reauth_required').order_by(CalendarConnection.id).all()]
    for connection_id in ids:
        connection = db.session.get(CalendarConnection, connection_id)
        if connection is None:
            continue
        try:
            sent += sync_connection(connection, client, now)
            db.session.commit()
        except CalendarProviderError as e:
            db.session.rollback()
            _record_failure(connection, e)
        except Exception as e:
            db.session.rollback()
            logger.error(f"Calendar sync of connection {connection_id} failed ({type(e).__name__})")
    return sent


def _record_failure(connection, error):
    if error.code == 'changed':
        logger.info(f"Calendar sync ended: {error}")
        return
    connection = db.session.get(CalendarConnection, connection.id)
    if connection is None:
        return
    if error.code == 'reauth':
        logger.info(f"Calendar of user {connection.user_id} must be connected again: {error}")
        connection.status = 'reauth_required'
        connection.access_token = None
        connection.refresh_token = None
        connection.access_token_expires_at = None
        connection.last_error = 'reauth'
        from src.services import audit
        audit.record_in_tx('calendar.reauth_required', actor_kind='system', target_user_id=connection.user_id,
                           details={'provider': connection.provider})
    else:
        logger.warning(f"Calendar sync for user {connection.user_id} failed: {error}")
        connection.status = 'error'
        connection.last_error = error.code[:60]
    db.session.commit()


def _access_token(connection, client, now, force=False):
    token = None if force else crypto.decrypt(connection.access_token)
    if token and connection.access_token_expires_at and connection.access_token_expires_at - now > TOKEN_MARGIN:
        return token
    stored = connection.refresh_token
    refresh = crypto.decrypt(stored)
    if not refresh:
        raise CalendarProviderError('reauth', 'the stored refresh token cannot be read')
    # The calendar can be disconnected or connected again while Microsoft
    # answers, and SQLite gives the id of a removed row to the next one. The
    # answer belongs only to the connection the token was read from.
    same = CalendarConnection.query.filter_by(id=connection.id, user_id=connection.user_id, refresh_token=stored)
    try:
        tokens = client.refresh(refresh)
    except CalendarProviderError:
        if same.count() == 0:
            raise CalendarProviderError('changed', 'the connection was changed meanwhile') from None
        raise
    values = {'access_token': crypto.encrypt(tokens.access_token), 'access_token_expires_at': tokens.expires_at}
    if tokens.refresh_token:
        values['refresh_token'] = crypto.encrypt(tokens.refresh_token)
    if same.update(values, synchronize_session=False) == 0:
        raise CalendarProviderError('changed', 'the connection was changed meanwhile')
    # A new refresh token is kept even when the rest of the pass fails.
    db.session.commit()
    return tokens.access_token


def _events(connection, client, now, start, end):
    token = _access_token(connection, client, now)
    try:
        return client.events(token, start, end)
    except CalendarProviderError as e:
        if e.code != 'expired':
            raise
    return client.events(_access_token(connection, client, now, force=True), start, end)


def _meeting_link(event):
    """The first link of the event that the meeting bot accepts, and its platform."""
    from src.services.meeting_bots import service as bots
    for url in event.link_candidates:
        try:
            return url, bots.detect(url)
        except bots.MeetingBotRefused:
            continue
    return None, None


def sync_connection(connection, client, now):
    """Read one calendar, update its meetings and send the bots that are due; returns how many."""
    from src.services.meeting_bots import service as bots
    user = db.session.get(User, connection.user_id)
    if user is None or not bots.user_allowed(user):
        return 0
    settle_sent(connection.user_id, now)
    # Before Microsoft is asked: an open write would lock an SQLite database
    # for as long as the answer takes.
    db.session.commit()
    window_end = now + timedelta(hours=lookahead_hours())
    events, complete = _events(connection, client, now, now, window_end)
    keyword = (connection.keyword or DEFAULT_KEYWORD).strip().lower()
    domains = internal_domains(connection, user)
    links = {}
    seen = set()
    known = {m.event_id: m for m in CalendarMeeting.query.filter_by(user_id=user.id).all()}
    for event in events:
        if event.is_all_day:
            continue
        meeting = known.get(event.event_id)
        declined = (event.response or '').lower() == 'declined'
        if meeting is None:
            if declined or event.is_cancelled:
                continue
            meeting = CalendarMeeting(user_id=user.id, event_id=event.event_id, choice='auto',
                                      state='scheduled', created_at=now, start_at=event.start_at)
            db.session.add(meeting)
            known[event.event_id] = meeting
        url, platform = _meeting_link(event)
        _update_meeting(meeting, event, platform, keyword, domains, now)
        _identify(meeting, event, url)
        if event.is_cancelled or declined:
            if meeting.state == 'scheduled':
                meeting.state = 'cancelled'
                meeting.reason = 'declined' if declined and not event.is_cancelled else 'cancelled'
            continue
        if meeting.state == 'cancelled':
            meeting.state, meeting.reason = 'scheduled', None
        seen.add(event.event_id)
        if url:
            links[event.event_id] = url
    if complete:
        _cancel_removed(user.id, seen, now, window_end)
    connection.status = 'connected'
    connection.last_error = None
    connection.last_sync_at = now
    # The meetings are kept before any bot is sent: a refused bot rolls back
    # only what its own attempt wrote.
    db.session.commit()
    return _send_due(connection, user, links, now)


def _identify(meeting, event, url):
    """What the event has in common with a bot and with the event of another
    user (src/services/meeting_bots/invitation.py), as keyed hashes."""
    from src.services.meeting_bots import invitation, service as bots
    meeting.meeting_key = bots.meeting_key(url) if url else None
    meeting.invitation_hash = invitation.invitation_hash(event.invitation)
    meeting.organizer_hash = invitation.address_hash(event.organizer_email)
    meeting.hosts_meeting = bool(url and event.is_organizer and meeting.meeting_key in
                                 invitation.keys_of(event.online_links))


def _update_meeting(meeting, event, platform, keyword, domains, now):
    moved = meeting.start_at != event.start_at
    meeting.series_key = event.series_key
    meeting.title = event.title
    meeting.organizer_name = event.organizer_name
    meeting.attendees = event.attendees
    meeting.start_at = event.start_at
    meeting.end_at = event.end_at
    meeting.platform = platform
    meeting.is_organizer = event.is_organizer
    organizer_domain = event.organizer_email.rsplit('@', 1)[1] if event.organizer_email and '@' in event.organizer_email else ''
    meeting.organizer_internal = bool(event.is_organizer or (organizer_domain and organizer_domain in domains))
    meeting.has_keyword = bool(keyword) and keyword in event.text.lower()
    meeting.accepted = bool(event.is_organizer or (event.response or '').lower() in ACCEPTED_RESPONSES)
    meeting.last_seen_at = now
    if moved and meeting.state in _HANDLED_STATES and meeting.handled_for_start != event.start_at \
            and event.start_at > now:
        # Moved after it was handled: planned again for the new start.
        meeting.state, meeting.reason, meeting.bot_id = 'scheduled', None, None


def _cancel_removed(user_id, seen, now, window_end):
    """Scheduled meetings in the window that the calendar no longer has."""
    rows = (CalendarMeeting.query
            .filter(CalendarMeeting.user_id == user_id, CalendarMeeting.state == 'scheduled',
                    CalendarMeeting.start_at < window_end,
                    db.or_(CalendarMeeting.end_at >= now, CalendarMeeting.start_at >= now))
            .all())
    for meeting in rows:
        if meeting.event_id not in seen:
            meeting.state, meeting.reason = 'cancelled', 'removed'


def _send_due(connection, user, links, now):
    from src.services.meeting_bots import service as bots
    lead = timedelta(seconds=lead_seconds())
    rows = (CalendarMeeting.query
            .filter(CalendarMeeting.user_id == user.id, CalendarMeeting.state == 'scheduled',
                    CalendarMeeting.start_at <= now + lead)
            .order_by(CalendarMeeting.start_at, CalendarMeeting.id).all())
    paused = {s.series_key for s in CalendarSeries.query.filter(
        CalendarSeries.user_id == user.id, CalendarSeries.paused_at.isnot(None)).all()}
    sent = 0
    for meeting in rows:
        wanted, why = decide(connection, meeting, meeting.series_key in paused)
        give_up = _join_until(meeting)
        if not wanted:
            if now >= give_up:
                # Not for a bot: the row stays as it is and ends with the meeting.
                continue
            if why == 'series_paused':
                meeting.reason = 'series_paused'
            continue
        if now >= give_up:
            _handled(meeting, 'missed', meeting.reason or 'late')
            continue
        url = links.get(meeting.event_id)
        if not url:
            continue
        # The outcomes of the meetings before this one: no write is left open
        # while the bot service answers, and a refusal does not undo them.
        db.session.commit()
        try:
            bot = bots.create(user, {'url': url, 'title': meeting.title}, origin='calendar',
                              occurrence=meeting.start_at)
        except bots.MeetingBotRefused as e:
            db.session.rollback()
            meeting = db.session.get(CalendarMeeting, meeting.id)
            if e.code in _RETRY_CODES:
                meeting.reason = e.code
            else:
                _handled(meeting, 'missed', e.code)
            db.session.commit()
            logger.info(f"Calendar meeting {meeting.id} of user {user.id}: no bot ({e.code})")
            continue
        meeting = db.session.get(CalendarMeeting, meeting.id)
        meeting.bot_id = bot.id
        _handled(meeting, 'sent', None)
        db.session.commit()
        sent += 1
        logger.info(f"Calendar meeting {meeting.id} of user {user.id}: bot {bot.id} sent")
    return sent


def _handled(meeting, state, reason):
    meeting.state = state
    meeting.reason = reason
    meeting.handled_for_start = meeting.start_at


def _join_until(meeting):
    """Until when a bot is still sent to the meeting."""
    late = meeting.start_at + timedelta(minutes=JOIN_LATE_MINUTES)
    return late if meeting.end_at is None else min(late, meeting.end_at)


def _follow_question(meeting, state, now):
    """The row of a user who asked for the recording of a bot somebody else sent
    (state: asked, declined, withdrawn or unanswered). When that bot is out of the
    meeting without having accepted the user, or a bot is there that the user
    joins without a question, the calendar tries again while there is time."""
    from src.services.meeting_bots import service as bots
    meeting.reason = f"request_{'waiting' if state == 'asked' else state}"
    busy, own = bots.in_meeting(meeting.user, meeting.meeting_key)
    held = bots.request_of(meeting.user_id, own.id) if own is not None else None
    if held is not None and held.status == 'accepted':
        # A bot the user sent by hand meanwhile
        meeting.bot_id, meeting.reason = own.id, None
        return
    if now < _join_until(meeting):
        if own is not None or not busy:
            meeting.state, meeting.bot_id, meeting.handled_for_start = 'scheduled', None, None
    elif state != 'asked':
        meeting.state = 'missed'


def settle_sent(user_id, now=None):
    """The outcome of the bots sent from the calendar: recorded, not admitted
    (counted per series) or failed."""
    from src.models.meeting_bot import ENDED_STATES
    from src.services.meeting_bots import service as bots
    now = now or datetime.utcnow()
    rows = CalendarMeeting.query.filter_by(user_id=user_id, state='sent').all()
    for meeting in rows:
        request = bots.request_of(user_id, meeting.bot_id)
        if request is None:
            meeting.state, meeting.reason = 'failed', 'bot_removed'
            continue
        if request.bot.state == 'failed' and request.bot.provider_handle is None:
            # The bot was never sent (the user had joined the request of
            # someone else): tried again, as after a refusal of the provider
            meeting.state, meeting.reason = 'scheduled', 'provider_error'
            meeting.bot_id = meeting.handled_for_start = None
            continue
        waiting = bots.question_state(request)
        if waiting is not None:
            _follow_question(meeting, waiting, now)
            continue
        meeting.reason = None
        state = request.state
        if state not in ENDED_STATES and state != 'processing':
            continue
        series = _series(user_id, meeting.series_key)
        if state == 'failed' and request.failure_reason == 'not_admitted':
            meeting.state, meeting.reason = 'not_admitted', 'not_admitted'
            series.not_admitted_count = (series.not_admitted_count or 0) + 1
            if series.not_admitted_count >= SERIES_PAUSE_AFTER and series.paused_at is None:
                series.paused_at = datetime.utcnow()
                db.session.flush()
                from src.services import audit
                audit.record_in_tx('calendar.series_paused', actor_kind='system', target_user_id=user_id,
                                   details={'series_id': series.id, 'count': series.not_admitted_count})
                logger.info(f"Calendar series {series.id} of user {user_id} paused after "
                            f"{series.not_admitted_count} bots were not admitted")
        elif state == 'failed':
            meeting.state, meeting.reason = 'failed', request.failure_reason
        else:
            meeting.state, meeting.reason = 'recorded', None
            series.not_admitted_count = 0


def purge(now=None):
    """Remove the meetings that ended more than KEEP_DAYS ago; returns how many."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=KEEP_DAYS)
    removed = (CalendarMeeting.query
               .filter(db.or_(CalendarMeeting.end_at < cutoff,
                              db.and_(CalendarMeeting.end_at.is_(None), CalendarMeeting.start_at < cutoff)))
               .delete(synchronize_session=False))
    db.session.commit()
    return removed
