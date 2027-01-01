"""Meeting bots: the one owner of a bot's life, from the link to the recording.

A user pastes a meeting link; a bot of the administrator's meeting-bot
service (Attendee or Vexa, src/services/meeting_bots/) joins under a visible
name, records the audio and leaves. The rules held here:

- Who may send one: a user with can_use_meeting_bot, on an instance with a
  provider configured (MEETING_BOT_PROVIDER, MEETING_BOT_API_URL,
  MEETING_BOT_API_KEY). The storage quota, the transcription budget and the
  limits meeting_bot_max_per_user and meeting_bot_max_concurrent are checked
  before the provider is called.
- The link: a known platform host only (platforms.py); the bot name: a
  recorder word, and the Teams character rule (branding.py).
- One bot per meeting. The meeting of a link is recognized by a keyed hash
  (meeting_key.py) that is unique among the bots in a meeting. The row with
  the key is committed before the provider is called (_claim), so of two
  users who ask at the same time, in any process, one sends the bot and the
  other finds it. The other user learns that a bot is there, not who asked.
- Who gets the recording: the user who sent the bot, and a user whose calendar
  has the same invitation (invitation.py), who joins the request by hand
  (ask with join) or from the calendar. A joined request counts toward the
  limit per user, not toward the limit of the instance. The link alone never
  gives the recording, since the host admitted the bot for somebody else:
  every other user asks (status asked), and until the answer gets nothing,
  does not hold the bot and is told nothing about it. The answer comes from
  the user who sent the bot, or from the others who hold it when that user has
  left it; once the recordings exist, from the owner of the recording
  (may_answer, answer). A user who was declined cannot ask again for this bot,
  and nobody asks more than MAX_QUESTIONS times.
- Nobody is kept from recording by a bot somebody else sent: a user who waits,
  was declined or took the question back can send a separate bot (ask with
  separate). It has a key of its own, so nobody finds it by the link; users with
  the same invitation as its sender join it (_bot_for).
- A claim whose answer was lost (the process ended) is settled after
  CLAIM_SECONDS: the provider is asked for the bot, and without one the claim
  ends. A bot that is answered after that is told to leave.
- Leaving releases one user. The bot is told to leave when nobody holds it
  any more. The state leaving is committed before the provider is called,
  so nobody can join a bot that is on its way out.
- Every change of who asked (join, release, the recordings) first locks the
  row of the bot with an update that names the state it needs (_lock).
  Requests for a bot are counted and stored one after the other in the whole
  instance (_one_at_a_time), so the limits hold across processes.
- The states (src/models/meeting_bot.py) move forward only. Each change is
  written with a conditional update, so a webhook and the poll that report
  the same change apply it once, and the notices of a change are sent once
  to each user who asked: meeting_bot.started, .recording, .ended and .failed
  to the user's webhooks, meeting_bot.created or .joined, .released or .left,
  and .failed to the audit log.
- The audio: when the provider has it ready, a placeholder recording is
  created through recording_create.new_recording (source meeting_bot,
  STITCHING, meeting date = when the bot started recording) and a
  meeting_bot_fetch job (Conversion and trim queue) downloads the audio at
  once and fills the placeholder through the upload pipeline. From there
  the normal path applies. Who owns the recording and what the other users
  get is decided in the same transaction (delivery.py), once per bot, so a
  replayed webhook creates nothing.
- Privacy: the meeting URL is cleared when the bot ends, and neither it nor
  the provider handle is logged, returned or sent in a webhook. Ended bots
  are removed after RETENTION_DAYS.
- The poll (poll_once, every MEETING_BOT_POLL_INTERVAL_SECONDS on one
  process) reads the state of every bot that has not ended, for installs the
  provider's webhooks cannot reach, makes a bot leave after
  meeting_bot_max_minutes, posts the Vexa chat notice, and requeues or
  settles the fetch.
"""

import hashlib
import logging
import os
import uuid
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.database import db
from src.models import Folder, MeetingBot, MeetingBotRequest, Recording, Tag, User
from src.models.meeting_bot import (
    ACTIVE_STATES, ENDED_STATES, LIVE_STATES, ORIGINS, RETENTION_DAYS, STATES)
from src.services.meeting_bots import branding, delivery, invitation
from src.utils.secret_env import secret_from_env
from src.services.meeting_bots.attendee import AttendeeAdapter
from src.services.meeting_bots.base import NotReady, ProviderError, validate_api_url
from src.services.meeting_bots.meeting_key import meeting_key, separate_key
from src.services.meeting_bots.platforms import MeetingUrlError, PLATFORMS
from src.services.meeting_bots.vexa import VexaAdapter
from src.services import notice_conditions, recording_access
from src.utils import system_settings
from src.utils.dates import utc_iso
from src.utils.localization import api_error

logger = logging.getLogger(__name__)

PROVIDERS = {'attendee': AttendeeAdapter, 'vexa': VexaAdapter}
_RANK = {state: index for index, state in enumerate(STATES)}
# A bot that ended but whose audio is not ready after this long has failed.
PROCESSING_GIVE_UP = timedelta(hours=24)
DEFAULT_POLL_INTERVAL_SECONDS = 30

# The bot is on its way to the meeting or in it, and stays.
JOINABLE_STATES = ('joining', 'waiting_room', 'recording')
# A call to the provider is answered or given up within a minute (API_TIMEOUT
# in base.py). A bot without an answer after CLAIM_SECONDS is looked for at
# the provider; while the provider cannot be asked, until CLAIM_GIVE_UP.
CLAIM_SECONDS = 120
CLAIM_GIVE_UP = timedelta(minutes=10)
# A user who chose to join a bot, or to ask for its recording, does so also
# when the meeting ended while the user was choosing.
JOIN_AFTER_END = timedelta(minutes=10)
# Rounds of finding a bot or sending one, when other requests come between.
ASK_ROUNDS = 5
# Questions of one user for the recording of one bot
MAX_QUESTIONS = 2
# Refusals recorded in the audit log, with their outcome there
AUDITED_REFUSALS = {'limit_user': 'denied', 'limit_instance': 'denied', 'quota': 'denied', 'budget': 'denied',
                    'provider_error': 'failed', 'provider_one_bot': 'failed'}
# Refusals of the same kind for one meeting are one row within this time
REFUSAL_WINDOW_SECONDS = 3600
# The PostgreSQL advisory lock of _one_at_a_time: a fixed number of its own.
_PG_REQUEST_LOCK_KEY = int.from_bytes(hashlib.sha256(b'speakr.meeting_bot_requests').digest()[:4], 'big')


# The audio of the meeting is on its way, or recordings were made from it
_HAS_AUDIO = db.or_(MeetingBot.state == 'processing',
                    db.and_(MeetingBot.state == 'done', MeetingBot.audio_ready_at.isnot(None)))


class MeetingBotRefused(Exception):
    """A request refused with an api_error code and an HTTP status."""

    def __init__(self, code, status=400, body=None):
        super().__init__(code)
        self.code = code
        self.status = status
        # The answer, when the caller built it (codes without an underscore
        # are named in an api_error call so the locale check finds them).
        self.body = body


class MeetingBotFetchError(Exception):
    """The fetch job cannot go on; permanent ones are not retried."""

    def __init__(self, message, permanent=False):
        super().__init__(message)
        self.permanent = permanent


class MeetingBotTargetMismatch(MeetingBotFetchError):
    """A fetch job whose recording is not the bot's: it fails without touching either."""

    def __init__(self, message):
        super().__init__(message, permanent=True)


# --- Configuration -----------------------------------------------------------

def provider_name():
    """The configured provider (attendee or vexa), or '' when meeting bots are off."""
    name = (os.environ.get('MEETING_BOT_PROVIDER') or '').strip().lower()
    return name if name in PROVIDERS else ''


# The reasons a refused MEETING_BOT_API_URL was logged for in this process.
_logged_url_refusals = set()


def api_url_refusal():
    """Why MEETING_BOT_API_URL is refused, or None when it is accepted or
    meeting bots are off (no provider). The reason never repeats any part of
    the address."""
    if not provider_name():
        return None
    try:
        validate_api_url(os.environ.get('MEETING_BOT_API_URL', ''))
    except ValueError as e:
        return str(e)
    return None


def is_configured():
    """Whether a provider is named and its address is accepted. A provider
    with a refused address is logged once per process and reason, so that
    meeting bots never go off without a line in the log."""
    if not provider_name():
        return False
    reason = api_url_refusal()
    if reason is None:
        return True
    if reason not in _logged_url_refusals:
        _logged_url_refusals.add(reason)
        logger.warning(f"MEETING_BOT_API_URL was refused: {reason}. Meeting bots are off until the setting "
                       f"is corrected (MEETING_BOT_PROVIDER is {provider_name()}).")
    return False


def webhook_ready(provider):
    """Whether `provider` is the configured provider and its address is
    accepted: the route checks this before reading a webhook body, and
    handle_webhook checks it again for direct callers."""
    return bool(provider) and provider == provider_name() and is_configured()


def poll_interval_seconds():
    try:
        return max(5, int(os.environ.get('MEETING_BOT_POLL_INTERVAL_SECONDS', str(DEFAULT_POLL_INTERVAL_SECONDS))))
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL_SECONDS


def webhook_path(provider):
    return f'/api/meeting-bots/webhook/{provider}'


# A safety bound on unauthenticated webhook bodies. The recorded provider
# samples in tests/fixtures/meeting_bots are under 500 bytes each. This cap is
# independent of the global upload limit, which can be raised in admin settings.
WEBHOOK_MAX_BODY_BYTES = 256 * 1024
_WEBHOOK_READ_CHUNK_BYTES = 64 * 1024


def read_webhook_body(stream, limit=WEBHOOK_MAX_BODY_BYTES):
    """Read a webhook body of at most `limit` bytes: (body, False), or
    (None, True) when the stream holds more. At most limit + 1 bytes are read,
    so a body without a Content-Length (chunked) is bounded too."""
    chunks = []
    remaining = limit + 1
    while remaining > 0:
        chunk = stream.read(min(_WEBHOOK_READ_CHUNK_BYTES, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    body = b''.join(chunks)
    if len(body) > limit:
        return None, True
    return body, False


def get_adapter():
    """The adapter of the configured provider; MeetingBotRefused('not_configured') without one."""
    name = provider_name()
    if not is_configured():
        raise MeetingBotRefused('not_configured', 503)
    secret = secret_from_env('MEETING_BOT_WEBHOOK_SECRET').strip()
    callback = None
    from src.services.email import get_app_base_url
    base = get_app_base_url()
    if base and secret:
        callback = base + webhook_path(name)
    try:
        return PROVIDERS[name](os.environ.get('MEETING_BOT_API_URL', '').strip(),
                               secret_from_env('MEETING_BOT_API_KEY').strip(),
                               webhook_secret=secret, callback_url=callback)
    except ValueError:
        # is_configured() accepted the same address above, so this is not
        # reached; it stays so that a refused address can never raise past here.
        raise MeetingBotRefused('not_configured', 503) from None


def max_minutes():
    return max(1, int(system_settings.get('meeting_bot_max_minutes') or 180))


def default_bot_name(user=None):
    own = getattr(user, 'meeting_bot_name', None) if user is not None else None
    return own or system_settings.get('meeting_bot_default_name') or 'Speakr recorder'


def notice_default(user):
    return getattr(user, 'meeting_bot_notice', None) is not False


def user_allowed(user):
    """The permission of the account; never for an account that the LDAP
    directory check turned off (src/auth/ldap_sync.py)."""
    return bool(user is not None and getattr(user, 'can_use_meeting_bot', False)
                and not getattr(user, 'directory_disabled', False))


def config_for(user):
    """GET /api/meeting-bots/config: what the form needs; enabled only with the
    permission and a configured provider."""
    name = provider_name() if is_configured() else ''
    adapter_class = PROVIDERS.get(name)
    platforms = list(adapter_class.platforms) if adapter_class else []
    enabled = bool(adapter_class) and user_allowed(user)
    return {
        'enabled': enabled,
        # Site admins see the provider without the permission, for the
        # permission switch and the Test connection button.
        'provider': (name or None) if enabled or getattr(user, 'is_admin', False) else None,
        'platforms': platforms,
        'default_name': default_bot_name(user),
        'notice_supported': {p: bool(adapter_class) and p in adapter_class.notice_platforms for p in PLATFORMS},
        'notice_default': notice_default(user),
        'notice_text': branding.notice_text(user),
        'max_minutes': max_minutes(),
        # The rule of the bot name: a word of any of these lists (branding.py).
        'recorder_words': {lang: list(words) for lang, words in branding.recorder_words().items()},
        'name_max_length': branding.MAX_NAME_LENGTH,
        **({'forecast': _forecast()} if getattr(user, 'is_admin', False) else {}),
    }


def _forecast():
    """For site admins: whether the calendars need more bots than allowed."""
    from src.services.meeting_calendar import capacity
    return capacity.forecast()


def set_preferences(user, name, notice):
    """Store the user's default bot name (empty: the instance default) and
    notice choice; the caller commits. MeetingBotRefused('invalid_name') for a
    name outside the rule."""
    if name is not None:
        if not name.strip():
            user.meeting_bot_name = None
        elif branding.name_error(name, None):
            raise MeetingBotRefused('invalid_name')
        else:
            user.meeting_bot_name = branding.clean_name(name)
    if notice is not None:
        user.meeting_bot_notice = bool(notice)


def save_preferences(user, data):
    """PUT /api/meeting-bots/preferences: {bot_name, notice}, either may be left out."""
    name = data.get('bot_name') if 'bot_name' in data else None
    if 'bot_name' in data and name is None:
        name = ''
    if name is not None and not isinstance(name, str):
        raise MeetingBotRefused('invalid_name')
    notice = data.get('notice') if 'notice' in data else None
    if 'notice' in data and not isinstance(notice, bool):
        raise MeetingBotRefused('invalid_notice')
    set_preferences(user, name, notice)
    db.session.commit()


def detect(url):
    """The platform of a link the configured provider can join."""
    from src.services.meeting_bots.platforms import detect_platform
    try:
        platform = detect_platform(url)
    except MeetingUrlError as e:
        raise MeetingBotRefused(e.code)
    adapter_class = PROVIDERS.get(provider_name())
    if adapter_class is not None and platform not in adapter_class.platforms:
        raise MeetingBotRefused('unsupported_host')
    return platform


# --- Sending a bot -------------------------------------------------------------

def _int_or_none(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _usable_tag_ids(user, tag_ids):
    from src.services.tag_apply import tag_use_error
    if not isinstance(tag_ids, list):
        return []
    kept = []
    for raw in tag_ids[:50]:
        tag_id = _int_or_none(raw)
        if tag_id is None or tag_id in kept:
            continue
        tag = db.session.get(Tag, tag_id)
        if tag is not None and not tag_use_error(user.id, tag):
            kept.append(tag_id)
    return kept


def _usable_folder_id(user, folder_id):
    from src.services.folder_assign import placement_error
    folder_id = _int_or_none(folder_id)
    if folder_id is None:
        return None
    folder = db.session.get(Folder, folder_id)
    if folder is None or placement_error(user.id, folder, user, 'folder_access_denied'):
        return None
    return folder_id


def _check_room(user):
    from src.services import budget
    from src.services.storage_quota import StorageQuotaExceeded, check_room
    try:
        check_room(user, 0)
    except StorageQuotaExceeded:
        raise MeetingBotRefused('quota', 507, body=api_error('quota'))
    if budget.budget_level(user, budget.TRANSCRIPTION) == budget.LEVEL_EXCEEDED:
        raise MeetingBotRefused('budget', 403, body=api_error('budget'))


def _one_at_a_time():
    """Let one request for a bot at a time count the bots and store its own
    row, in all processes, until the commit or rollback."""
    db.session.expire_all()
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': _PG_REQUEST_LOCK_KEY})
    else:
        # A write that changes no row takes SQLite's one write lock.
        MeetingBot.query.filter(MeetingBot.id == -1).update({'state': MeetingBot.state}, synchronize_session=False)


def _lock(bot_id, *conditions):
    """Lock the row of a bot until the commit or rollback, if it still meets
    conditions. Returns the bot as it is now, or None."""
    rows = (MeetingBot.query.filter(MeetingBot.id == bot_id, *conditions)
            .update({'provider': MeetingBot.provider}, synchronize_session=False))
    if not rows:
        return None
    return MeetingBot.query.filter_by(id=bot_id).populate_existing().one()


def _request_of(bot_id, user_id):
    return MeetingBotRequest.query.filter_by(bot_id=bot_id, user_id=user_id).populate_existing().first()


def _holders(bot_id, but=None):
    """How many users hold the bot: they asked for it and have not left.
    but: the id of a user who is not counted."""
    query = MeetingBotRequest.query.filter(MeetingBotRequest.bot_id == bot_id, MeetingBotRequest.status == 'accepted',
                                           MeetingBotRequest.released_at.is_(None))
    if but is not None:
        query = query.filter(MeetingBotRequest.user_id != but)
    return query.count()


def _check_user_limit(user, but=None):
    """Refuse a user who holds as many bots as allowed. but: the id of a bot that is not counted."""
    held = (MeetingBotRequest.query.join(MeetingBot, MeetingBot.id == MeetingBotRequest.bot_id)
            .filter(MeetingBotRequest.user_id == user.id, MeetingBotRequest.status == 'accepted',
                    MeetingBotRequest.released_at.is_(None), MeetingBot.state.in_(ACTIVE_STATES)))
    if but is not None:
        held = held.filter(MeetingBot.id != but)
    if held.count() >= max(1, int(system_settings.get('meeting_bot_max_per_user') or 1)):
        raise MeetingBotRefused('limit_user', 429)


def create(user, data, origin='web', occurrence=None):
    """The bot that ask() sent, joined or asked for."""
    return ask(user, data, origin, occurrence)[0]


def ask(user, data, origin='web', occurrence=None):
    """Send a bot for user, join the request for the bot that is in the
    meeting, or ask for its recording. Returns (MeetingBot, joined), where
    joined is False for a question; MeetingBotRefused for every refusal.

    A request by hand joins or asks only with join in data: without it the
    refusal is bot_in_meeting (the user can join) or bot_ask_first (the user
    can ask), and the page offers the choice. origin names who asked, for the
    audit log: the web interface or the user's calendar
    (src/services/meeting_calendar/), with occurrence, the start of the
    meeting. Both go through the same checks. With separate in data, a user who
    was not accepted for the bot in the meeting sends another one.
    """
    try:
        return _ask(user, data, origin)
    except MeetingBotRefused as e:
        # No lock is kept by a refusal
        db.session.rollback()
        _audit_refusal(user, data, origin, occurrence, e.code)
        raise


def _audit_refusal(user, data, origin, occurrence, code):
    """One row for a user who got no bot, per meeting and reason: a calendar tries
    again every minute. Never the link or the title."""
    if code not in AUDITED_REFUSALS:
        return
    from src.services import audit
    which = meeting_key(data['url'])[:16] + (f'{occurrence:%Y%m%d%H%M}' if occurrence is not None else '')
    audit.record('meeting_bot.refused', target_user_id=user.id, outcome=AUDITED_REFUSALS[code],
                 details={'reason': code, 'origin': origin, 'platform': detect(data['url'])},
                 dedup=audit.DEDUP_ONCE if occurrence is not None else REFUSAL_WINDOW_SECONDS,
                 dedup_extra=f'{code}:{origin}:{which}')


def _ask(user, data, origin):
    if origin not in ORIGINS:
        raise ValueError(f'Unknown meeting bot origin {origin!r}')
    if not user_allowed(user):
        raise MeetingBotRefused('not_allowed', 403)
    adapter = get_adapter()
    platform = detect(data.get('url'))
    url = data['url'].strip()
    title = data.get('title')
    title = title.strip()[:200] if isinstance(title, str) and title.strip() else None
    own = {'title': title, 'tag_ids': _json(_usable_tag_ids(user, data.get('tag_ids') or [])),
           'folder_id': _usable_folder_id(user, data.get('folder_id')), 'origin': origin}
    _check_room(user)
    meeting = meeting_key(url)
    chosen = data.get('join') is True
    joins = chosen or origin == 'calendar'
    separate = origin == 'web' and data.get('separate') is True
    # The bot of this meeting under a link with another id (see below)
    found = None
    for _ in range(ASK_ROUNDS):
        settle_claims(adapter)
        bot = found or _bot_for(user, meeting)
        alone = separate and bot is not None and _may_send_separate(user, bot)
        if bot is None and chosen:
            bot = _just_ended(user, meeting)
            chosen = False
        if bot is not None and not alone:
            found = None
            status = _join(user, bot, own, joins)
            if status is not None:
                return bot, status == 'accepted'
            continue
        bot, notice, image = _claim(user, adapter, data, url, platform, meeting, own, alone)
        if bot is None:
            continue
        bot, found = _send_bot(user, adapter, bot, url, notice, image, alone)
        if bot is not None:
            return bot, False
        if alone:
            raise MeetingBotRefused('provider_one_bot', 409)
    raise MeetingBotRefused('provider_error', 502)


def _for_user(user, bots):
    """The bot among bots that the user has a part in: one the user holds or
    held, else one of somebody with the same invitation, or None."""
    for bot in bots:
        request = _request_of(bot.id, user.id)
        if request is not None and request.status == 'accepted':
            return bot
    return next((bot for bot in bots
                 if invitation.proof(user.id, bot, delivery.requests_of(bot.id))[0] is not None), None)


def _active_in(meeting):
    return (MeetingBot.query.filter(MeetingBot.meeting_hash == meeting, MeetingBot.state.in_(ACTIVE_STATES))
            .order_by(MeetingBot.id).populate_existing().all())


def _bot_for(user, meeting):
    """The bot in this meeting that a request of the user is about: one the user
    has a part in, else the first one. A separate bot is found only by those
    who have a part in it."""
    bots = _active_in(meeting)
    return _for_user(user, bots) or next((bot for bot in bots if bot.meeting_key == meeting), None)


def in_meeting(user, meeting):
    """(busy, bot): whether a bot is in this meeting, and one there that the user
    holds or can join without a question, or None."""
    bots = _active_in(meeting) if meeting else []
    return bool(bots), _for_user(user, bots)


def _may_send_separate(user, bot):
    """Whether the user asked for this bot, was not accepted, so far or at all, and
    has no bot in the meeting. The state of this bot is left out: it would
    tell the user that the meeting has ended."""
    request = _request_of(bot.id, user.id)
    if request is None or request.status == 'accepted' or bot.meeting_hash is None:
        return False
    return (MeetingBotRequest.query.join(MeetingBot, MeetingBot.id == MeetingBotRequest.bot_id)
            .filter(MeetingBotRequest.user_id == user.id, MeetingBotRequest.status == 'accepted',
                    MeetingBot.meeting_hash == bot.meeting_hash,
                    MeetingBot.state.in_(ACTIVE_STATES)).first() is None)


def _just_ended(user, meeting):
    """The bot that left this meeting moments ago, whose audio is on its way."""
    bots = (MeetingBot.query
            .filter(MeetingBot.meeting_hash == meeting, _HAS_AUDIO,
                    MeetingBot.ended_at >= datetime.utcnow() - JOIN_AFTER_END)
            .order_by(MeetingBot.id.desc()).populate_existing().all())
    return _for_user(user, bots) or next(iter(bots), None)


def _join(user, bot, own, joins):
    """Add the user to those who asked for bot, as accepted or as asked: the
    status, or None when the bot cannot be joined any more and the meeting
    needs a new one."""
    _one_at_a_time()
    bot = _lock(bot.id, db.or_(MeetingBot.state.in_(ACTIVE_STATES), _HAS_AUDIO))
    if bot is None:
        db.session.rollback()
        return None
    request = _request_of(bot.id, user.id)
    status = request.status if request is not None else None
    shared, organizer = invitation.proof(user.id, bot, delivery.requests_of(bot.id))
    if status == 'accepted' and own['origin'] == 'calendar':
        # Asked by hand before the calendar did, and perhaps left since
        if user.id == bot.user_id:
            shared, organizer = invitation.own(user.id, bot.meeting_hash, bot.created_at)
        request.invitation_hash = request.invitation_hash or shared
        request.is_organizer = request.is_organizer or organizer
        db.session.commit()
        return status
    if bot.state == 'leaving':
        raise MeetingBotRefused('bot_leaving', 409)
    if status == 'accepted' and request.released_at is None:
        raise MeetingBotRefused('bot_already_sent', 409)
    # The user had joined and left, or has the invitation of somebody who holds the bot
    admitted = status == 'accepted' or shared is not None
    if status == 'declined':
        admitted = False
    if status is not None and not admitted:
        if own['origin'] == 'calendar':
            # The calendar follows what the user asked by hand (settle_sent)
            db.session.rollback()
            return status
        if status == 'declined':
            raise MeetingBotRefused('bot_request_declined', 409)
        if status == 'asked':
            raise MeetingBotRefused('bot_request_waiting', 409)
        if request.questions >= MAX_QUESTIONS:
            raise MeetingBotRefused('bot_request_limit', 409)
    if not joins:
        raise MeetingBotRefused('bot_in_meeting' if admitted else 'bot_ask_first', 409)
    if bot.state not in ACTIVE_STATES and not _holders(bot.id):
        # Everybody had left it, so the meeting may well go on
        db.session.rollback()
        return None
    if bot.audio_ready_at is not None and _recording_of(bot) is None \
            and (request is None or request.delivery is None):
        # The owner deleted the recording: the audio is not fetched again
        raise MeetingBotRefused('bot_recording_gone', 409)
    _check_user_limit(user, but=bot.id)
    if request is None:
        request = MeetingBotRequest(bot_id=bot.id, user_id=user.id, created_at=datetime.utcnow())
        db.session.add(request)
    request.released_at = None
    request.set_status('accepted' if admitted else 'asked')
    if not admitted:
        request.questions = (request.questions or 0) + 1
    request.is_organizer = organizer
    request.invitation_hash = request.invitation_hash or shared
    for name, value in own.items():
        setattr(request, name, value)
    from src.services import audit
    audit.record_in_tx('meeting_bot.joined' if admitted else 'meeting_bot.asked', target_user_id=user.id,
                       details={'bot_id': bot.id, 'platform': bot.platform, 'provider': bot.provider,
                                'origin': request.origin})
    try:
        db.session.flush()
        late = admitted and _give_late(bot, request)
        if status == 'asked':
            notice_conditions.question_ended(request.id)
        elif not admitted:
            notice_conditions.raise_questions(bot, asked_id=request.id)
        db.session.commit()
    except IntegrityError:
        # The same user joined in another tab
        db.session.rollback()
        return None
    logger.info(f"User {user.id} {'joined' if admitted else 'asked for the recording of'} meeting bot {bot.id} "
                f"({request.origin})")
    if admitted:
        _emit(bot, 'meeting_bot.started', user_id=user.id)
    if late:
        _settle(bot)
    return request.status


def _give_late(bot, request):
    """Give the recording to a user who was added after the recordings were
    created. True when _settle has to follow the commit."""
    if bot.audio_ready_at is None or request.delivery is not None:
        return False
    delivery.give(bot, request)
    if bot.state == 'done':
        # Followed again until this user has the recording too; the others
        # keep their outcome
        bot.state = 'processing'
    return True


def _claim(user, adapter, data, url, platform, meeting, own, separate=False):
    """Store the row of a new bot before the provider is called. Returns (bot,
    notice, image), or (None, None, None) when the meeting got a bot meanwhile."""
    name = data.get('bot_name')
    if name is None or (isinstance(name, str) and not name.strip()):
        name = default_bot_name(user)
    if branding.name_error(name, platform):
        raise MeetingBotRefused('invalid_name')
    notice_wanted = data.get('notice', notice_default(user))
    notice_wanted = notice_wanted if isinstance(notice_wanted, bool) else notice_default(user)
    notice_wanted = notice_wanted and platform in adapter.notice_platforms
    notice = branding.notice_text(user) if notice_wanted else None
    image = branding.picture_bytes() if adapter.supports_image and system_settings.get('meeting_bot_image') else None

    key = separate_key(meeting, user.id) if separate else meeting
    _one_at_a_time()
    if MeetingBot.query.filter_by(meeting_key=key).first() is not None:
        db.session.rollback()
        return None, None, None
    _check_user_limit(user)
    active = MeetingBot.query.filter(MeetingBot.state.in_(ACTIVE_STATES)).count()
    if active >= max(1, int(system_settings.get('meeting_bot_max_concurrent') or 2)):
        raise MeetingBotRefused('limit_instance', 429)
    now = datetime.utcnow()
    invited, organizer = invitation.own(user.id, meeting, now)
    bot = MeetingBot(
        user_id=user.id,
        provider=provider_name(),
        platform=platform,
        meeting_url=url,
        meeting_key=key,
        meeting_hash=meeting,
        bot_name=branding.clean_name(name),
        notice_pending=bool(notice_wanted and not adapter.notice_on_create),
        state='joining',
        started_at=now,
        created_at=now,
    )
    bot.requests.append(MeetingBotRequest(user_id=user.id, created_at=now,
                                          is_organizer=organizer, invitation_hash=invited, **own))
    db.session.add(bot)
    try:
        db.session.commit()
    except IntegrityError:
        # The unique meeting_key: another process was first
        db.session.rollback()
        return None, None, None
    return bot, notice, image


def _request_id(bot):
    """The text that names the request for bot at the provider."""
    return f'speakr-{bot.id}-{bot.created_at:%Y%m%d%H%M%S%f}'


def _known_keys(adapter):
    """The handle keys of every bot stored for the provider."""
    rows = db.session.query(MeetingBot.provider_handle).filter(
        MeetingBot.provider == provider_name(), MeetingBot.provider_handle.isnot(None))
    return {adapter.handle_key(handle) for (handle,) in rows}


def _find_lost(adapter, bot):
    """The bot of a call without an answer, as the provider has it, or None."""
    if bot is None or bot.meeting_url is None:
        return None
    return adapter.find_bot(bot.meeting_url, bot.platform, request_id=_request_id(bot), known=_known_keys(adapter))


def _send_bot(user, adapter, bot, url, notice, image, separate=False):
    """Call the provider for a claimed bot. Returns (bot, None), or (None,
    other) when the provider has a bot in that meeting already, other being it."""
    bot_id, platform, name = bot.id, bot.platform, bot.bot_name
    request_id = _request_id(bot)
    # No transaction is open while the provider answers
    db.session.commit()
    try:
        try:
            created = adapter.create_bot(url, platform, name, notice if adapter.notice_on_create else None,
                                         image=image, max_seconds=max_minutes() * 60, request_id=request_id)
        except ProviderError as e:
            # Without a status the answer was lost, and the bot may be there
            created = _find_lost(adapter, db.session.get(MeetingBot, bot_id)) if e.status is None else None
            if created is None:
                raise
    except Exception as e:
        _drop_claim(bot_id, user.id)
        if not isinstance(e, ProviderError):
            raise
        if e.status == 409 and separate:
            # Vexa has one bot in a meeting at a time
            return None, None
        if e.status == 409:
            # Two links that do not show it can lead to the same meeting
            for other in MeetingBot.query.filter(MeetingBot.state.in_(ACTIVE_STATES),
                                                 MeetingBot.provider == provider_name(),
                                                 MeetingBot.provider_handle.isnot(None)):
                if adapter.in_meeting_of(other.provider_handle, url, platform):
                    return None, other
        logger.warning(f"Meeting bot for user {user.id} could not be created: {e}")
        raise MeetingBotRefused('provider_error', 502)
    if not _attach(adapter, bot_id, created):
        raise MeetingBotRefused('provider_error', 502)
    return db.session.get(MeetingBot, bot_id), None


def _attach(adapter, bot_id, created, **actor):
    """Store the provider's answer on a claimed bot. False when the claim has
    ended meanwhile; the bot is then told to leave. actor: actor_kind for the
    audit log, where it is not the caller."""
    bot = _lock(bot_id, MeetingBot.provider_handle.is_(None), MeetingBot.state.in_(ACTIVE_STATES))
    if bot is None:
        db.session.rollback()
        bot = db.session.get(MeetingBot, bot_id)
        if bot is not None and bot.provider_handle == created.handle:
            # settle_claims found the bot first
            return True
        logger.warning(f"The answer for meeting bot {bot_id} came after its request had ended; the bot leaves")
        _tell_to_leave(adapter, created.handle, bot_id)
        return False
    bot.provider_handle = created.handle
    bot.started_at = datetime.utcnow()
    if created.status.state == 'waiting_room' and bot.state == 'joining':
        bot.state = 'waiting_room'
    first = _request_of(bot.id, bot.user_id)
    from src.services import audit
    audit.record_in_tx('meeting_bot.created', target_user_id=bot.user_id,
                       details={'bot_id': bot.id, 'platform': bot.platform, 'provider': bot.provider,
                                'origin': first.origin if first is not None else 'web'}, **actor)
    db.session.commit()
    logger.info(f"Meeting bot {bot.id} sent for user {bot.user_id} ({bot.platform}, {bot.provider})")
    _emit(bot, 'meeting_bot.started', user_id=bot.user_id)
    if bot.state == 'leaving':
        # Everybody left it before the provider had answered
        _tell_to_leave(adapter, created.handle, bot.id)
    return True


def _tell_to_leave(adapter, handle, bot_id):
    try:
        adapter.leave(handle)
    except ProviderError as e:
        logger.warning(f"Meeting bot {bot_id} could not be told to leave: {e}")


def _drop_claim(bot_id, user_id):
    """The provider sent no bot: remove the request of the user who is told so
    now. The bot fails for those who joined meanwhile."""
    db.session.rollback()
    bot = _lock(bot_id, MeetingBot.provider_handle.is_(None), MeetingBot.state.in_(ACTIVE_STATES))
    if bot is None:
        db.session.rollback()
        return
    if not MeetingBotRequest.query.filter(MeetingBotRequest.bot_id == bot.id,
                                          MeetingBotRequest.user_id != user_id).count():
        db.session.delete(bot)
        db.session.commit()
        return
    others = [asked for asked in delivery.requests_of(bot.id) if asked.user_id != user_id]
    db.session.delete(_request_of(bot.id, user_id))
    if others:
        bot.user_id = others[0].user_id
    db.session.flush()
    events = []
    fail(bot, 'provider_error', events)
    db.session.commit()
    _send(bot, events)


def settle_claims(adapter, now=None):
    """End the claims whose call to the provider has no answer (the process
    that made it has ended): the bot is looked for at the provider, and
    without one the claim fails, so that the meeting can get a bot again."""
    now = now or datetime.utcnow()
    stale = db.session.query(MeetingBot.id, MeetingBot.created_at).filter(
        MeetingBot.provider_handle.is_(None), MeetingBot.state.in_(ACTIVE_STATES),
        MeetingBot.created_at < now - timedelta(seconds=CLAIM_SECONDS)).order_by(MeetingBot.id).all()
    for bot_id, created_at in stale:
        try:
            _settle_claim(adapter, bot_id, give_up=now - created_at >= CLAIM_GIVE_UP)
        except Exception as e:
            # One claim does not keep the others from their end
            db.session.rollback()
            logger.error(f"Meeting bot {bot_id}: the request could not be settled ({type(e).__name__})")


def _settle_claim(adapter, bot_id, give_up):
    # Whatever goes wrong with the question to the provider, also an answer of
    # another shape, ends this claim once it is old enough
    try:
        bot = db.session.get(MeetingBot, bot_id)
        created = _find_lost(adapter, bot) \
            if bot is not None and adapter is not None and bot.provider == provider_name() else None
        if created is not None:
            _attach(adapter, bot_id, created, actor_kind='system')
            return
    except Exception as e:
        db.session.rollback()
        logger.warning(f"Meeting bot {bot_id}: the provider could not be asked for it: "
                       f"{e if isinstance(e, ProviderError) else type(e).__name__}")
        if not give_up:
            return
    db.session.rollback()
    bot = _lock(bot_id, MeetingBot.provider_handle.is_(None), MeetingBot.state.in_(ACTIVE_STATES))
    events = []
    if bot is not None:
        logger.warning(f"Meeting bot {bot_id}: the provider never answered; the request has ended")
        fail(bot, 'provider_error', events)
    db.session.commit()
    if bot is not None:
        _send(bot, events)


def _json(value):
    import json
    return json.dumps(value, separators=(',', ':'))


def bots_for(user, now=None):
    """The user's requests for bots that have not ended, and for those ended in
    the last RETENTION_DAYS, newest first."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    return (MeetingBotRequest.query.join(MeetingBot, MeetingBot.id == MeetingBotRequest.bot_id)
            .filter(MeetingBotRequest.user_id == user.id, MeetingBotRequest.status != 'withdrawn',
                    db.or_(MeetingBot.state.in_(LIVE_STATES), MeetingBot.ended_at >= cutoff))
            .order_by(MeetingBotRequest.created_at.desc(), MeetingBotRequest.id.desc())
            .all())


def view(request, user):
    """A bot as the user of request sees it (the answers of the routes)."""
    waiting = question_state(request)
    if waiting is not None:
        return request.waiting_dict(waiting, _may_send_separate(user, request.bot))
    bot = request.bot
    answers = may_answer(user, bot)
    return request.to_dict(
        recording_id=delivery.visible_recording_id(request, user),
        held_by_others=bot.state in ACTIVE_STATES and _holders(bot.id, but=user.id) > 0,
        people=_people(user, bot, answers),
        can_answer=answers)


# --- Questions for the recording --------------------------------------------------

def _recording_of(bot):
    return db.session.get(Recording, bot.recording_id) if bot.recording_id is not None else None


def _open_to_answers(bot):
    """Whether there is, or can still be, a recording to give."""
    if bot.state == 'failed':
        return False
    return _recording_of(bot) is not None if bot.audio_ready_at is not None else bot.state != 'done'


def question_state(request):
    """None for an accepted request, else asked, declined, withdrawn, or
    unanswered: there is no recording any more that somebody could give."""
    if request.status == 'accepted':
        return None
    if request.status == 'asked' and not _open_to_answers(request.bot):
        return 'unanswered'
    return request.status


def may_answer(user, bot):
    """Whether the user answers those who ask for the recording of bot. Once the
    recordings exist, their owner does. Before that, the user who sent the bot
    does, and when that user has left the bot, also those who still hold it.
    A user who asked is not among them."""
    own = _request_of(bot.id, user.id)
    if own is None or own.status != 'accepted' or not _open_to_answers(bot):
        return False
    if bot.audio_ready_at is not None:
        return recording_access.is_owner(_recording_of(bot), user)
    if bot.user_id == user.id:
        return True
    sender = _request_of(bot.id, bot.user_id)
    return own.released_at is None and (sender is None or sender.released_at is not None)


def _people(user, bot, answers):
    """The other users of a bot, by the name the application shows for a user: all
    of them for the user who sent the bot and for the owner of the recording,
    the open questions for another user who answers, nobody for the rest."""
    recording = _recording_of(bot)
    sees_all = bot.user_id == user.id or (recording is not None and recording_access.is_owner(recording, user))
    if not sees_all and not answers:
        return []
    rows = (db.session.query(MeetingBotRequest, User).join(User, User.id == MeetingBotRequest.user_id)
            .filter(MeetingBotRequest.bot_id == bot.id, MeetingBotRequest.user_id != user.id,
                    MeetingBotRequest.status != 'withdrawn')
            .order_by(MeetingBotRequest.created_at, MeetingBotRequest.id).all())
    return [{'request_id': request.id, 'name': notice_conditions.person_name(person),
             'status': question_state(request) or 'accepted'}
            for request, person in rows if sees_all or request.status == 'asked']


def questions_for(user):
    """(request, user who asks) for every open question this user answers."""
    asked = db.aliased(MeetingBotRequest)
    own = db.aliased(MeetingBotRequest)
    rows = (db.session.query(asked, User).join(User, User.id == asked.user_id)
            .join(own, db.and_(own.bot_id == asked.bot_id, own.user_id == user.id, own.status == 'accepted'))
            .filter(asked.status == 'asked').order_by(asked.id).all())
    return [(request, person) for request, person in rows if may_answer(user, request.bot)]


def open_questions(bot):
    """(request, user who asks) of the open questions of bot."""
    return (db.session.query(MeetingBotRequest, User).join(User, User.id == MeetingBotRequest.user_id)
            .filter(MeetingBotRequest.bot_id == bot.id, MeetingBotRequest.status == 'asked')
            .order_by(MeetingBotRequest.id).all())


def answerers(bot):
    """The users who answer the questions of bot."""
    users = [db.session.get(User, request.user_id) for request in delivery.requests_of(bot.id)]
    return [user for user in users if user is not None and may_answer(user, bot)]


def answer(user, bot_id, request_id, accept):
    """Accept or decline the question of another user for the recording of a
    bot. Accepted before the recordings exist, the user has joined the request;
    afterwards the user gets the recording at once. The first answer counts.
    Returns the request of the user who answers."""
    if not isinstance(accept, bool):
        raise MeetingBotRefused('invalid_answer', 400)
    bot = _lock(bot_id)
    own = _request_of(bot_id, user.id) if bot is not None else None
    if own is None or own.status != 'accepted':
        db.session.rollback()
        raise MeetingBotRefused('meeting_bot_not_found', 404)
    request_id = _int_or_none(request_id)
    request = (MeetingBotRequest.query.filter_by(id=request_id, bot_id=bot_id).populate_existing().first()
               if request_id is not None else None)
    if request is None or request.status != 'asked' or not may_answer(user, bot):
        # Withdrawn, answered by somebody else, or no longer this user's to answer
        db.session.rollback()
        raise MeetingBotRefused('bot_request_answered', 409)
    asked_id = request.user_id
    request.set_status('accepted' if accept else 'declined')
    from src.services import audit
    audit.record_in_tx('meeting_bot.accepted' if accept else 'meeting_bot.declined', target_user_id=asked_id,
                       details={'bot_id': bot.id, 'platform': bot.platform})
    late = False
    if accept:
        # The user is not taken for the organizer: the recording stays with those
        # who had the bot. The invitation of the user admits nobody else: it was
        # not compared with that of the user who sent the bot.
        late = _give_late(bot, request)
    notice_conditions.question_answered(bot, request, accept)
    db.session.commit()
    logger.info(f"User {user.id} {'accepted' if accept else 'declined'} user {asked_id} for meeting bot {bot_id}")
    if accept and bot.state in ACTIVE_STATES:
        _emit(bot, 'meeting_bot.started', user_id=asked_id)
    if late:
        _settle(bot)
    return own_request(user, bot_id)


def _withdraw(user, bot_id):
    """Take back the question of a user, unless it was answered meanwhile. The
    row stays, so that MAX_QUESTIONS holds."""
    bot = _lock(bot_id)
    request = _request_of(bot_id, user.id) if bot is not None else None
    if request is None or request.status != 'asked':
        db.session.rollback()
        return own_request(user, bot_id)
    from src.services import audit
    audit.record_in_tx('meeting_bot.withdrawn', target_user_id=user.id,
                       details={'bot_id': bot.id, 'platform': bot.platform})
    notice_conditions.question_ended(request.id)
    request.set_status('withdrawn')
    db.session.commit()
    return None


def view_of(user, bot_id):
    return view(own_request(user, bot_id), user)


def request_of(user_id, bot_id):
    """The request of a user for a bot, or None."""
    return _request_of(bot_id, user_id) if bot_id is not None else None


def own_request(user, bot_id):
    request = _request_of(bot_id, user.id)
    if request is None or request.status == 'withdrawn':
        raise MeetingBotRefused('meeting_bot_not_found', 404)
    return request


def forget_user(user_id):
    """Before an account is deleted: a bot that others asked for too stays for
    them. The caller commits, or deletes the account in the same transaction."""
    for bot in MeetingBot.query.filter_by(user_id=user_id).all():
        other = next((asked for asked in delivery.requests_of(bot.id) if asked.user_id != user_id), None)
        if other is not None:
            bot.user_id = other.user_id
    db.session.flush()
    held = [asked.bot_id for asked in MeetingBotRequest.query.filter_by(user_id=user_id)]
    MeetingBotRequest.query.filter_by(user_id=user_id).delete(synchronize_session='fetch')
    for bot in MeetingBot.query.filter(MeetingBot.id.in_(held)).all():
        notice_conditions.raise_questions(bot)


# Characters of the notes of one meeting
NOTES_MAX_LENGTH = 100_000


def save_notes(user, bot_id, notes):
    """Store the user's notes of a meeting; they go into the recording when it
    is created, or become the user's own notes on a shared one. Refused once
    the recording holds them."""
    if own_request(user, bot_id).status != 'accepted':
        raise MeetingBotRefused('meeting_bot_not_found', 404)
    if not isinstance(notes, str):
        raise MeetingBotRefused('notes_field_required', 400)
    if len(notes) > NOTES_MAX_LENGTH:
        raise MeetingBotRefused('field_too_long', 400,
                                body=api_error('field_too_long', field='notes', max=NOTES_MAX_LENGTH))
    _lock(bot_id)
    request = own_request(user, bot_id)
    recording = db.session.get(Recording, request.recording_id) if request.recording_id else None
    if request.outcome is not None or (recording is not None and recording.status != 'STITCHING'):
        db.session.rollback()
        raise MeetingBotRefused('meeting_notes_closed', 409)
    request.notes = notes
    db.session.commit()
    return request


def leave(user, bot_id):
    """Release the bot for this user. When nobody else holds it, the bot
    leaves the meeting; the audio recorded up to then is kept. A user who
    asked for the recording withdraws the question: None."""
    request = own_request(user, bot_id)
    if request.status == 'asked':
        return _withdraw(user, bot_id)
    if request.status != 'accepted' or request.bot.state not in ACTIVE_STATES or request.released_at is not None:
        return request
    from src.services import audit
    bot = _lock(bot_id, MeetingBot.state.in_(ACTIVE_STATES))
    if bot is None:
        db.session.rollback()
        return own_request(user, bot_id)
    request = own_request(user, bot_id)
    details = {'bot_id': bot.id, 'platform': bot.platform}
    request.released_at = datetime.utcnow()
    db.session.flush()
    if _holders(bot.id):
        audit.record_in_tx('meeting_bot.released', target_user_id=user.id, details=details)
        # Without the user who sent the bot, the others answer the questions
        notice_conditions.raise_questions(bot)
        db.session.commit()
        return request
    before, handle = bot.state, bot.provider_handle
    adapter = get_adapter() if bot.provider == provider_name() else None
    if adapter is None:
        db.session.rollback()
        raise MeetingBotRefused('not_configured', 503)
    # Committed before the provider is called: from here on nobody can join.
    if before != 'leaving':
        _transition(bot, 'leaving', [])
    db.session.commit()
    if handle is not None:
        # Without a handle the call that sends the bot is still running;
        # _attach tells the bot to leave.
        try:
            adapter.leave(handle)
        except ProviderError as e:
            logger.warning(f"Meeting bot {bot_id} could not be told to leave: {e}")
            MeetingBot.query.filter(MeetingBot.id == bot_id, MeetingBot.state == 'leaving').update(
                {'state': before}, synchronize_session='fetch')
            own_request(user, bot_id).released_at = None
            db.session.commit()
            raise MeetingBotRefused('provider_error', 502)
    audit.record_in_tx('meeting_bot.left', target_user_id=user.id, details=details)
    db.session.commit()
    return own_request(user, bot_id)


# --- States ----------------------------------------------------------------

def _transition(bot, new_state, events, **values):
    """Move bot from its current state to new_state, once: a conditional
    update that another process may have made first. True when this call made it."""
    old = bot.state
    values['state'] = new_state
    rows = (MeetingBot.query.filter(MeetingBot.id == bot.id, MeetingBot.state == old)
            .update(values, synchronize_session='fetch'))
    if not rows:
        db.session.refresh(bot)
        return False
    if new_state == 'recording':
        events.append('meeting_bot.recording')
    elif new_state == 'failed':
        events.append('meeting_bot.failed')
        for request in delivery.requests_of(bot.id):
            _audit_failure(bot, request.user_id, values.get('failure_reason'))
    elif new_state == 'processing' or (new_state == 'done' and old in ACTIVE_STATES):
        events.append('meeting_bot.ended')
    return True


def _audit_failure(bot, user_id, reason):
    from src.services import audit
    audit.record_in_tx('meeting_bot.failed', actor_kind='system', target_user_id=user_id,
                       details={'bot_id': bot.id, 'platform': bot.platform, 'reason': reason})


def _end_values(**values):
    values.update(ended_at=datetime.utcnow(), meeting_url=None, meeting_key=None, notice_pending=False)
    return values


def fail(bot, reason, events):
    if bot.state in ENDED_STATES:
        return False
    if bot.state == 'processing' and bot.ended_at is not None:
        values = dict(failure_reason=reason, meeting_url=None, meeting_key=None, notice_pending=False)
    else:
        values = _end_values(failure_reason=reason)
    return _transition(bot, 'failed', events, **values)


def apply_status(bot, status, events):
    """Apply what the provider reported (a BotStatus) to bot. Notices to send
    after the commit are appended to events."""
    if bot.state in ENDED_STATES or status is None or status.state is None:
        return
    new = status.state
    if new == 'failed':
        fail(bot, status.failure_reason or 'provider_error', events)
        return
    if new == 'processing':
        if bot.state != 'processing':
            started = bot.recording_started_at or status.recording_started_at
            if started is None and bot.state != 'recording':
                if bot.state == 'leaving':
                    # The user made the bot leave before anything was recorded.
                    _transition(bot, 'done', events, **_end_values())
                else:
                    fail(bot, status.failure_reason or 'not_admitted', events)
                return
            if not _transition(bot, 'processing', events,
                               **_end_values(recording_started_at=started or datetime.utcnow())):
                return
        if status.recording_ready and bot.audio_ready_at is None:
            schedule_fetch(bot)
        return
    if _RANK[new] <= _RANK[bot.state]:
        return
    values = {}
    if new in ('recording', 'leaving') and bot.recording_started_at is None:
        if new == 'recording' or status.recording_started_at is not None:
            values['recording_started_at'] = status.recording_started_at or datetime.utcnow()
    _transition(bot, new, events, **values)


def _emit(bot, event, user_id):
    """A webhook of one user who asked for bot: never the URL, the provider
    handle or the other users."""
    try:
        from src.services.webhook_dispatch import emit_webhook_event
        request = _request_of(bot.id, user_id)
        if request is None or request.status != 'accepted':
            return
        data = {
            'bot_id': bot.id,
            'platform': bot.platform,
            'title': request.title,
            'state': request.state,
            'failure_reason': request.failure_reason,
            'recording_started_at': utc_iso(bot.recording_started_at),
            'ended_at': utc_iso(bot.ended_at),
            'recording_id': request.recording_id,
        }
        emit_webhook_event(user_id=user_id, event_type=event,
                           data={k: v for k, v in data.items() if v is not None})
    except Exception as e:
        logger.warning(f"Webhook emit ({event}) failed for meeting bot {bot.id}: {type(e).__name__}")


def _send(bot, events):
    """Send the notices of a change to everybody who asked for bot."""
    if not events:
        return
    user_ids = [request.user_id for request in delivery.requests_of(bot.id)]
    for event in events:
        for user_id in user_ids:
            _emit(bot, event, user_id)


# --- The audio ---------------------------------------------------------------

def schedule_fetch(bot):
    """Create the recordings of bot (delivery.py) and queue the jobs that fetch their audio, once."""
    rows = (MeetingBot.query.filter(MeetingBot.id == bot.id, MeetingBot.audio_ready_at.is_(None),
                                    MeetingBot.state == 'processing')
            .update({'audio_ready_at': datetime.utcnow()}, synchronize_session='fetch'))
    if not rows:
        # Another process was first
        db.session.refresh(bot)
        return
    recordings = delivery.decide(bot)
    db.session.flush()
    # From here on the owner of the recording answers the questions
    notice_conditions.raise_questions(bot)
    db.session.commit()
    logger.info(f"Meeting bot {bot.id}: audio ready, recordings created to receive it: "
                f"{', '.join(str(r.id) for r in recordings) or 'none'}")
    _enqueue_fetches(bot, recordings)


def _enqueue_fetches(bot, recordings):
    from src.services.job_queue import job_queue
    for user_id, recording_id in [(r.user_id, r.id) for r in recordings]:
        job_queue.enqueue(user_id=user_id, recording_id=recording_id, job_type='meeting_bot_fetch',
                          params={'meeting_bot_id': bot.id})


def run_fetch(recording, params):
    """The meeting_bot_fetch job: download the audio and fill the placeholder recording.

    The placeholder is filled through the upload pipeline (probe, conversion,
    storage, the transcription job, recording.created). A placeholder that
    is no longer STITCHING was filled already: a replay does nothing more.
    """
    bot_id = (params or {}).get('meeting_bot_id')
    bot = db.session.get(MeetingBot, bot_id) if isinstance(bot_id, int) else None
    request = _request_of(bot.id, recording.user_id) if bot is not None else None
    if request is None or request.recording_id != recording.id or request.user_id != recording.user_id:
        raise MeetingBotTargetMismatch(f"Meeting bot {bot_id} does not belong to recording {recording.id}")
    if recording.status != 'STITCHING':
        _settle(bot)
        return
    owner = db.session.get(User, request.user_id)
    if owner is None:
        raise MeetingBotFetchError(f"Owner of meeting bot {bot.id} no longer exists", permanent=True)
    if bot.provider != provider_name():
        raise MeetingBotFetchError("The meeting-bot provider of this bot is no longer configured", permanent=True)
    adapter = get_adapter()

    from src.api.recordings import ingest_uploaded_recording
    from src.services.recording_source import PathSource
    from src.services.storage import get_storage_service
    staging = get_storage_service().get_staging_dir()
    file_stem = delivery.file_stem(bot, owner)
    part = os.path.join(staging, f"meeting_bot_{bot.id}_{uuid.uuid4().hex}.part")
    path = None
    try:
        try:
            extension = adapter.fetch_audio(bot.provider_handle, part)
        except NotReady as e:
            raise MeetingBotFetchError(str(e))
        except ProviderError as e:
            raise MeetingBotFetchError(str(e), permanent=e.permanent)
        path = part[:-len('.part')] + extension
        os.replace(part, path)
        # The notes can have changed during the download
        request = _request_of(bot.id, owner.id)
        form = {'title': request.title or '', 'meeting_date': utc_iso(bot.recording_started_at) or ''}
        if request.notes:
            form['notes'] = request.notes
        for index, tag_id in enumerate(request.tag_id_list()):
            form[f'tag_ids[{index}]'] = str(tag_id)
        if request.folder_id:
            form['folder_id'] = str(request.folder_id)
        source = PathSource(path)
        try:
            result = ingest_uploaded_recording(
                owner=owner,
                source=source,
                form=form,
                original_filename=file_stem + extension,
                processing_source='meeting_bot',
                existing_recording=recording,
                # The quota was checked when the bot was sent; the meeting is
                # not lost at the end, as a recording made in the browser.
                recorded_in_app=True,
                enforce_upload_limits=False,
                # The audio fills the recording this bot already has.
                replay_duplicates=False,
            )
        finally:
            source.close()
    finally:
        for leftover in (part, path):
            if leftover and os.path.exists(leftover):
                try:
                    os.remove(leftover)
                except OSError:
                    pass
    response, status = result if isinstance(result, tuple) else (result, 200)
    if 200 <= status < 300:
        _settle(bot)
        return
    body = response.get_json(silent=True) or {}
    code = body.get('code') or f'HTTP {status}'
    raise MeetingBotFetchError(f"The meeting audio could not be stored ({code})", permanent=400 <= status < 500)


def _settle(bot):
    """Note which users have their recording (delivery.settle), fetch the audio
    that is still missing, and end the bot once every user has an outcome."""
    db.session.refresh(bot)
    if bot.state != 'processing':
        return
    bot_id = bot.id
    bot = _lock(bot_id, MeetingBot.state == 'processing')
    if bot is None:
        db.session.rollback()
        return
    waiting, failed = delivery.settle(bot)
    for request in failed:
        _audit_failure(bot, request.user_id, 'provider_error')
    failed_ids = [request.user_id for request in failed]
    if not waiting:
        db.session.flush()
        outcomes = {request.outcome for request in delivery.requests_of(bot_id)}
        bot.state = 'failed' if outcomes == {'failed'} else 'done'
        if bot.state == 'failed':
            bot.failure_reason = 'provider_error'
        bot.ended_at = bot.ended_at or datetime.utcnow()
        bot.meeting_url = bot.meeting_key = None
        bot.notice_pending = False
    db.session.commit()
    for user_id in failed_ids:
        _emit(bot, 'meeting_bot.failed', user_id)
    _enqueue_fetches(bot, waiting)


# --- Webhooks from the provider --------------------------------------------------

def handle_webhook(provider, headers, body):
    """A webhook of the provider: (HTTP status, api_error code or None)."""
    import json
    if not webhook_ready(provider):
        return 404, 'not_configured'
    adapter = get_adapter()
    if not adapter.verify_webhook(headers, body):
        return 401, 'invalid_signature'
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return 400, 'invalid_json'
    parsed = adapter.parse_webhook(payload)
    if parsed is None:
        return 200, None
    key, status = parsed
    bot = _bot_by_key(adapter, key)
    if bot is None:
        return 200, None
    events = []
    apply_status(bot, status, events)
    if bot.state == 'processing' and bot.audio_ready_at is None and not status.recording_ready:
        # The end of the meeting: ask once whether the audio is ready already.
        try:
            apply_status(bot, adapter.bot_state(bot.provider_handle), events)
        except ProviderError as e:
            logger.info(f"Meeting bot {bot.id}: state not read after the webhook: {e}")
    db.session.commit()
    _send(bot, events)
    return 200, None


def _bot_by_key(adapter, key):
    if not key:
        return None
    candidates = MeetingBot.query.filter(MeetingBot.provider == provider_name(),
                                         MeetingBot.state.in_(LIVE_STATES)).all()
    for bot in candidates:
        if bot.provider_handle and adapter.handle_key(bot.provider_handle) == key:
            return bot
    return None


# --- The poll ----------------------------------------------------------------------

def poll_once(now=None):
    """One pass over every bot that has not ended, then the removal of old rows."""
    now = now or datetime.utcnow()
    adapter = None
    if is_configured():
        try:
            adapter = get_adapter()
        except MeetingBotRefused:
            adapter = None
    settle_claims(adapter)
    bots = (MeetingBot.query
            .filter(MeetingBot.state.in_(LIVE_STATES),
                    db.or_(MeetingBot.provider_handle.isnot(None), MeetingBot.state == 'processing'))
            .order_by(MeetingBot.id).all())
    for bot in bots:
        events = []
        try:
            _poll_bot(bot, adapter, now, events)
            db.session.commit()
        except ProviderError as e:
            db.session.rollback()
            logger.warning(f"Meeting bot {bot.id}: poll failed: {e}")
            if e.permanent and e.status == 404:
                fail(bot, 'provider_error', events)
                db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.error(f"Meeting bot {bot.id}: poll failed ({type(e).__name__})")
            continue
        _send(bot, events)
    purge(now)


def _poll_bot(bot, adapter, now, events):
    if bot.state == 'processing' and bot.audio_ready_at is not None:
        _settle(bot)
        return
    if adapter is None or bot.provider != provider_name():
        # Not reachable any more: the bot cannot be followed.
        if bot.started_at and now - bot.started_at > PROCESSING_GIVE_UP:
            fail(bot, 'provider_error', events)
        return
    status = adapter.bot_state(bot.provider_handle)
    apply_status(bot, status, events)
    if bot.state == 'leaving' and status.state in JOINABLE_STATES:
        # The process that let it go ended before the provider was told
        adapter.leave(bot.provider_handle)
    elif bot.state in JOINABLE_STATES and _let_go(bot, events):
        adapter.leave(bot.provider_handle)
    elif bot.state in JOINABLE_STATES and bot.started_at \
            and now - bot.started_at >= timedelta(minutes=max_minutes()):
        logger.info(f"Meeting bot {bot.id} reached meeting_bot_max_minutes; it leaves")
        adapter.leave(bot.provider_handle)
        _transition(bot, 'leaving', events)
    if bot.notice_pending and bot.state == 'recording':
        owner = db.session.get(User, bot.user_id)
        if owner is not None and adapter.post_notice(bot.provider_handle, branding.notice_text(owner)):
            bot.notice_pending = False
    if bot.state == 'processing' and bot.audio_ready_at is None and bot.ended_at \
            and now - bot.ended_at > PROCESSING_GIVE_UP:
        fail(bot, 'provider_error', events)


def _let_go(bot, events):
    """Move a bot that nobody holds to leaving, and commit: the last user who
    held it was deleted. True when this call did."""
    if _holders(bot.id):
        return False
    locked = _lock(bot.id, MeetingBot.state == bot.state)
    if locked is None or _holders(bot.id):
        return False
    _transition(locked, 'leaving', events)
    db.session.commit()
    return True


def purge(now=None):
    """Remove the bots that ended more than RETENTION_DAYS ago; returns how many."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    old = db.session.query(MeetingBot.id).filter(MeetingBot.state.in_(ENDED_STATES), MeetingBot.ended_at < cutoff)
    MeetingBotRequest.query.filter(MeetingBotRequest.bot_id.in_(old.scalar_subquery())) \
        .delete(synchronize_session=False)
    removed = (MeetingBot.query
               .filter(MeetingBot.state.in_(ENDED_STATES), MeetingBot.ended_at < cutoff)
               .delete(synchronize_session=False))
    # An ended bot never keeps its link, whatever wrote the row.
    MeetingBot.query.filter(MeetingBot.state.in_(ENDED_STATES), MeetingBot.meeting_url.isnot(None)) \
        .update({'meeting_url': None}, synchronize_session=False)
    db.session.commit()
    return removed


def check_connection():
    """A read-only call to the provider, for the admin's Test connection button."""
    adapter = get_adapter()
    try:
        adapter.check_connection()
    except ProviderError as e:
        logger.warning(f"Meeting-bot connection test failed: {e}")
        raise MeetingBotRefused('provider_error', 502)
    return provider_name()


def active_bot_count():
    """Bots in meetings now, for the Conversion and trim card of the admin Jobs tab.

    The ids are read and counted here: there are only a few, and the Jobs tab
    keeps to one aggregate query (tests/test_admin_jobs.py).
    """
    return len(db.session.query(MeetingBot.id).filter(MeetingBot.state.in_(ACTIVE_STATES)).all())
