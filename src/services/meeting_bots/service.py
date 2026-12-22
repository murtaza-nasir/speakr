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
- The states (src/models/meeting_bot.py) move forward only. Each change is
  written with a conditional update, so a webhook and the poll that report
  the same change apply it once, and the notices of a change are sent once:
  meeting_bot.started, .recording, .ended and .failed to the user's
  webhooks, meeting_bot.created, .left and .failed to the audit log.
- The audio: when the provider has it ready, a placeholder recording is
  created through recording_create.new_recording (source meeting_bot,
  STITCHING, meeting date = when the bot started recording) and a
  meeting_bot_fetch job (Conversion and trim queue) downloads the audio at
  once and fills the placeholder through the upload pipeline. From there
  the normal path applies. The placeholder is linked to the bot in the
  same transaction that claims it, so a replayed webhook creates nothing.
- Privacy: the meeting URL is cleared when the bot ends, and neither it nor
  the provider handle is logged, returned or sent in a webhook. Ended bots
  are removed after RETENTION_DAYS.
- The poll (poll_once, every MEETING_BOT_POLL_INTERVAL_SECONDS on one
  process) reads the state of every bot that has not ended, for installs the
  provider's webhooks cannot reach, makes a bot leave after
  meeting_bot_max_minutes, posts the Vexa chat notice, and requeues or
  settles the fetch.
"""

import logging
import os
import threading
import uuid
from datetime import datetime, timedelta

from src.database import db
from src.models import Folder, MeetingBot, Recording, Tag, User
from src.models.meeting_bot import ACTIVE_STATES, ENDED_STATES, LIVE_STATES, RETENTION_DAYS, STATES
from src.services.meeting_bots import branding
from src.utils.secret_env import secret_from_env
from src.services.meeting_bots.attendee import AttendeeAdapter
from src.services.meeting_bots.base import NotReady, ProviderError, validate_api_url
from src.services.meeting_bots.platforms import MeetingUrlError, PLATFORMS
from src.services.meeting_bots.vexa import VexaAdapter
from src.utils import system_settings
from src.utils.dates import utc_iso
from src.utils.localization import api_error

logger = logging.getLogger(__name__)

PROVIDERS = {'attendee': AttendeeAdapter, 'vexa': VexaAdapter}
PLATFORM_LABELS = {'teams': 'Teams', 'zoom': 'Zoom', 'google_meet': 'Google Meet', 'webex': 'Webex'}
_RANK = {state: index for index, state in enumerate(STATES)}
# A bot that ended but whose audio is not ready after this long has failed.
PROCESSING_GIVE_UP = timedelta(hours=24)
DEFAULT_POLL_INTERVAL_SECONDS = 30

# Serialises the limit check and the insert of a new bot in this process.
_create_lock = threading.Lock()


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
    return bool(user is not None and getattr(user, 'can_use_meeting_bot', False))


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
    }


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


def _active_count(user_id=None):
    query = MeetingBot.query.filter(MeetingBot.state.in_(ACTIVE_STATES))
    if user_id is not None:
        query = query.filter(MeetingBot.user_id == user_id)
    return query.count()


def create(user, data):
    """Send a bot for user; returns the MeetingBot. MeetingBotRefused for every refusal."""
    if not user_allowed(user):
        raise MeetingBotRefused('not_allowed', 403)
    adapter = get_adapter()
    platform = detect(data.get('url'))
    url = data['url'].strip()
    name = data.get('bot_name')
    if name is None or (isinstance(name, str) and not name.strip()):
        name = default_bot_name(user)
    if branding.name_error(name, platform):
        raise MeetingBotRefused('invalid_name')
    name = branding.clean_name(name)
    title = data.get('title')
    title = title.strip()[:200] if isinstance(title, str) and title.strip() else None
    notice_wanted = data.get('notice', notice_default(user))
    notice_wanted = notice_wanted if isinstance(notice_wanted, bool) else notice_default(user)
    notice_wanted = notice_wanted and platform in adapter.notice_platforms
    tag_ids = _usable_tag_ids(user, data.get('tag_ids') or [])
    folder_id = _usable_folder_id(user, data.get('folder_id'))
    _check_room(user)

    image = branding.picture_bytes() if adapter.supports_image and system_settings.get('meeting_bot_image') else None
    notice = branding.notice_text(user) if notice_wanted else None
    with _create_lock:
        db.session.expire_all()
        per_user = max(1, int(system_settings.get('meeting_bot_max_per_user') or 1))
        per_instance = max(1, int(system_settings.get('meeting_bot_max_concurrent') or 2))
        if _active_count(user.id) >= per_user:
            raise MeetingBotRefused('limit_user', 429)
        if _active_count() >= per_instance:
            raise MeetingBotRefused('limit_instance', 429)
        try:
            created = adapter.create_bot(url, platform, name,
                                         notice if adapter.notice_on_create else None,
                                         image=image, max_seconds=max_minutes() * 60)
        except ProviderError as e:
            logger.warning(f"Meeting bot for user {user.id} could not be created: {e}")
            raise MeetingBotRefused('provider_error', 502)
        now = datetime.utcnow()
        initial = created.status.state if created.status.state in ('joining', 'waiting_room') else 'joining'
        bot = MeetingBot(
            user_id=user.id,
            provider=provider_name(),
            provider_handle=created.handle,
            platform=platform,
            meeting_url=url,
            bot_name=name,
            title=title,
            tag_ids=_json(tag_ids),
            folder_id=folder_id,
            notice_pending=bool(notice_wanted and not adapter.notice_on_create),
            state=initial,
            started_at=now,
            created_at=now,
        )
        db.session.add(bot)
        db.session.flush()
        from src.services import audit
        audit.record_in_tx('meeting_bot.created', target_user_id=user.id,
                           details={'bot_id': bot.id, 'platform': platform, 'provider': bot.provider})
        db.session.commit()
    logger.info(f"Meeting bot {bot.id} sent for user {user.id} ({platform}, {bot.provider})")
    _emit(bot, 'meeting_bot.started')
    return bot


def _json(value):
    import json
    return json.dumps(value, separators=(',', ':'))


def bots_for(user, now=None):
    """The user's bots that have not ended, and those ended in the last RETENTION_DAYS, newest first."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    return (MeetingBot.query
            .filter(MeetingBot.user_id == user.id,
                    db.or_(MeetingBot.state.in_(LIVE_STATES), MeetingBot.ended_at >= cutoff))
            .order_by(MeetingBot.created_at.desc(), MeetingBot.id.desc())
            .all())


def own_bot(user, bot_id):
    bot = db.session.get(MeetingBot, bot_id)
    if bot is None or bot.user_id != user.id:
        raise MeetingBotRefused('meeting_bot_not_found', 404)
    return bot


# Characters of the notes of one meeting
NOTES_MAX_LENGTH = 100_000


def save_notes(user, bot_id, notes):
    """Store the user's notes of a meeting; they go into the recording when it
    is created. Refused once the recording holds them."""
    bot = own_bot(user, bot_id)
    if not isinstance(notes, str):
        raise MeetingBotRefused('notes_field_required', 400)
    if len(notes) > NOTES_MAX_LENGTH:
        raise MeetingBotRefused('field_too_long', 400,
                                body=api_error('field_too_long', field='notes', max=NOTES_MAX_LENGTH))
    recording = db.session.get(Recording, bot.recording_id) if bot.recording_id else None
    if recording is not None and recording.status != 'STITCHING':
        raise MeetingBotRefused('meeting_notes_closed', 409)
    bot.notes = notes
    db.session.commit()
    return bot


def leave(user, bot_id):
    """Make the user's bot leave; the audio recorded up to then is kept."""
    bot = own_bot(user, bot_id)
    if bot.state not in ACTIVE_STATES:
        return bot
    adapter = get_adapter() if bot.provider == provider_name() else None
    if adapter is None:
        raise MeetingBotRefused('not_configured', 503)
    try:
        adapter.leave(bot.provider_handle)
    except ProviderError as e:
        logger.warning(f"Meeting bot {bot.id} could not be told to leave: {e}")
        raise MeetingBotRefused('provider_error', 502)
    from src.services import audit
    audit.record_in_tx('meeting_bot.left', target_user_id=user.id,
                       details={'bot_id': bot.id, 'platform': bot.platform})
    events = []
    if bot.state != 'leaving':
        _transition(bot, 'leaving', events)
    db.session.commit()
    _send(bot, events)
    return bot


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
        from src.services import audit
        audit.record_in_tx('meeting_bot.failed', actor_kind='system', target_user_id=bot.user_id,
                           details={'bot_id': bot.id, 'platform': bot.platform,
                                    'reason': values.get('failure_reason')})
    elif new_state == 'processing' or (new_state == 'done' and old in ACTIVE_STATES):
        events.append('meeting_bot.ended')
    return True


def _end_values(**values):
    values.update(ended_at=datetime.utcnow(), meeting_url=None, notice_pending=False)
    return values


def fail(bot, reason, events):
    if bot.state in ENDED_STATES:
        return False
    if bot.state == 'processing' and bot.ended_at is not None:
        values = dict(failure_reason=reason, meeting_url=None, notice_pending=False)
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
        if status.recording_ready and bot.recording_id is None:
            schedule_fetch(bot)
        return
    if _RANK[new] <= _RANK[bot.state]:
        return
    values = {}
    if new in ('recording', 'leaving') and bot.recording_started_at is None:
        if new == 'recording' or status.recording_started_at is not None:
            values['recording_started_at'] = status.recording_started_at or datetime.utcnow()
    _transition(bot, new, events, **values)


def _emit(bot, event, extra=None):
    """A user webhook about bot: never the URL or the provider handle."""
    try:
        from src.services.webhook_dispatch import emit_webhook_event
        data = {
            'bot_id': bot.id,
            'platform': bot.platform,
            'title': bot.title,
            'state': bot.state,
            'failure_reason': bot.failure_reason,
            'recording_started_at': utc_iso(bot.recording_started_at),
            'ended_at': utc_iso(bot.ended_at),
            'recording_id': bot.recording_id,
        }
        data.update(extra or {})
        emit_webhook_event(user_id=bot.user_id, event_type=event,
                           data={k: v for k, v in data.items() if v is not None})
    except Exception as e:
        logger.warning(f"Webhook emit ({event}) failed for meeting bot {bot.id}: {type(e).__name__}")


def _send(bot, events):
    for event in events:
        _emit(bot, event)


# --- The audio ---------------------------------------------------------------

def _file_stem(bot, owner):
    """The name of the meeting's audio: "<Platform> meeting <date time>", in the owner's time."""
    from src.utils.timezones import to_user_local
    moment = to_user_local(bot.recording_started_at or bot.started_at or bot.created_at, owner)
    return f"{PLATFORM_LABELS.get(bot.platform, 'Online')} meeting {moment:%Y-%m-%d %H-%M}"


def schedule_fetch(bot):
    """Create the placeholder recording of bot and queue its meeting_bot_fetch job, once."""
    if bot.recording_id is not None:
        _enqueue_fetch(bot)
        return
    owner = db.session.get(User, bot.user_id)
    if owner is None:
        return
    from src.services.recording_create import new_recording
    recording = new_recording(owner.id, source='meeting_bot', status='STITCHING',
                              original_filename=_file_stem(bot, owner) + '.mp3',
                              meeting_date=bot.recording_started_at, title=bot.title)
    db.session.flush()
    rows = (MeetingBot.query.filter(MeetingBot.id == bot.id, MeetingBot.recording_id.is_(None))
            .update({'recording_id': recording.id}, synchronize_session='fetch'))
    if not rows:
        # Another process claimed the audio first: nothing of this call is kept.
        db.session.rollback()
        db.session.refresh(bot)
        return
    db.session.commit()
    logger.info(f"Meeting bot {bot.id}: audio ready, recording {recording.id} created to receive it")
    _enqueue_fetch(bot)


def _enqueue_fetch(bot):
    from src.services.job_queue import job_queue
    job_queue.enqueue(user_id=bot.user_id, recording_id=bot.recording_id, job_type='meeting_bot_fetch',
                      params={'meeting_bot_id': bot.id})


def run_fetch(recording, params):
    """The meeting_bot_fetch job: download the audio and fill the placeholder recording.

    The placeholder is filled through the upload pipeline (probe, conversion,
    storage, the transcription job, recording.created). A placeholder that
    is no longer STITCHING was filled already: a replay does nothing more.
    """
    bot_id = (params or {}).get('meeting_bot_id')
    bot = db.session.get(MeetingBot, bot_id) if isinstance(bot_id, int) else None
    if bot is None or bot.recording_id != recording.id or bot.user_id != recording.user_id:
        raise MeetingBotTargetMismatch(f"Meeting bot {bot_id} does not belong to recording {recording.id}")
    if recording.status != 'STITCHING':
        _settle_done(bot)
        return
    owner = db.session.get(User, bot.user_id)
    if owner is None:
        raise MeetingBotFetchError(f"Owner of meeting bot {bot.id} no longer exists", permanent=True)
    if bot.provider != provider_name():
        raise MeetingBotFetchError("The meeting-bot provider of this bot is no longer configured", permanent=True)
    adapter = get_adapter()

    from src.api.recordings import get_storage_service, ingest_uploaded_recording
    from src.services.recording_source import PathSource
    staging = get_storage_service().get_staging_dir()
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
        _store_speaker_activity(adapter, bot, recording)
        form = {'title': bot.title or '', 'meeting_date': utc_iso(bot.recording_started_at) or ''}
        if bot.notes:
            form['notes'] = bot.notes
        for index, tag_id in enumerate(bot.tag_id_list()):
            form[f'tag_ids[{index}]'] = str(tag_id)
        if bot.folder_id:
            form['folder_id'] = str(bot.folder_id)
        source = PathSource(path)
        try:
            result = ingest_uploaded_recording(
                owner=owner,
                source=source,
                form=form,
                original_filename=_file_stem(bot, owner) + extension,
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
        _settle_done(bot)
        return
    body = response.get_json(silent=True) or {}
    code = body.get('code') or f'HTTP {status}'
    raise MeetingBotFetchError(f"The meeting audio could not be stored ({code})", permanent=400 <= status < 500)


def _store_speaker_activity(adapter, bot, recording):
    """Keep who the platform showed as speaking, for the naming of the voices.

    Stored before the audio is ingested, because that queues the transcription
    that reads it. It is a hint: without it the recording is complete, so no
    failure here stops the job.
    """
    try:
        activity = adapter.speaker_activity(bot.provider_handle)
        if activity:
            recording.meeting_speakers = activity
            db.session.commit()
    except ProviderError as e:
        logger.info(f"Meeting bot {bot.id}: participants not read: {e}")
    except Exception as e:
        db.session.rollback()
        logger.warning(f"Meeting bot {bot.id}: participants not stored ({type(e).__name__})")


def _settle_done(bot):
    db.session.refresh(bot)
    if bot.state in ENDED_STATES:
        return
    events = []
    values = {} if bot.ended_at else _end_values()
    _transition(bot, 'done', events, **values)
    db.session.commit()
    _send(bot, events)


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
    if bot.state == 'processing' and bot.recording_id is None and not status.recording_ready:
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
    bots = MeetingBot.query.filter(MeetingBot.state.in_(LIVE_STATES)).order_by(MeetingBot.id).all()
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
    if bot.state == 'processing' and bot.recording_id is not None:
        _check_fetch(bot, events)
        return
    if adapter is None or bot.provider != provider_name():
        # Not reachable any more: the bot cannot be followed.
        if bot.started_at and now - bot.started_at > PROCESSING_GIVE_UP:
            fail(bot, 'provider_error', events)
        return
    apply_status(bot, adapter.bot_state(bot.provider_handle), events)
    if bot.state in ACTIVE_STATES and bot.state != 'leaving' and bot.started_at \
            and now - bot.started_at >= timedelta(minutes=max_minutes()):
        logger.info(f"Meeting bot {bot.id} reached meeting_bot_max_minutes; it leaves")
        adapter.leave(bot.provider_handle)
        _transition(bot, 'leaving', events)
    if bot.notice_pending and bot.state == 'recording':
        owner = db.session.get(User, bot.user_id)
        if owner is not None and adapter.post_notice(bot.provider_handle, branding.notice_text(owner)):
            bot.notice_pending = False
    if bot.state == 'processing' and bot.recording_id is None and bot.ended_at \
            and now - bot.ended_at > PROCESSING_GIVE_UP:
        fail(bot, 'provider_error', events)


def _check_fetch(bot, events):
    recording = db.session.get(Recording, bot.recording_id)
    if recording is None:
        # The user deleted the recording before its audio arrived.
        _transition(bot, 'done', events)
    elif recording.status == 'STITCHING':
        _enqueue_fetch(bot)
    elif recording.status == 'FAILED' and not recording.audio_path:
        fail(bot, 'provider_error', events)
    else:
        _transition(bot, 'done', events)


def purge(now=None):
    """Remove the bots that ended more than RETENTION_DAYS ago; returns how many."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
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
