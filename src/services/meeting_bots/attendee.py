"""Attendee (github.com/attendee-labs/attendee), checked against v1.111.0.

- POST /api/v1/bots with ``Authorization: Token <key>``: meeting_url,
  bot_name, recording_settings.format "mp3" (audio only),
  transcription_settings {"enabled": false} (leaving it out turns the
  meeting's captions on), bot_chat_message {"to", "message"}, bot_image
  {"type", "data" (base64)}, automatic_leave_settings.max_uptime_seconds,
  and per-bot webhooks when Speakr knows its own address.
- GET /api/v1/bots/{id}: state and events; POST /api/v1/bots/{id}/leave.
- GET /api/v1/bots/{id}/recording: {"url", "start_timestamp_ms"}; the URL
  expires soon, so the audio is downloaded at once.
- Webhooks: trigger bot.state_change with data.new_state and
  data.event_type (post_processing_completed when the audio is ready),
  signed in X-Webhook-Signature: base64 HMAC-SHA256 of the payload as
  canonical JSON (sorted keys, no spaces), keyed with the project's
  webhook secret decoded from base64. The signed payload also carries the
  delivery's idempotency_key and its event time (data.created_at): both
  are required, and the time must be fresh, as Vexa's window, so a
  captured delivery cannot be replayed.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote

from src.services.meeting_bots.base import (
    BotStatus, CreatedBot, MeetingBotAdapter, NotReady, ProviderError, parse_time,
)

_PLATFORM_STATES = {
    'ready': 'joining',
    'scheduled': 'joining',
    'staged': 'joining',
    'joining': 'joining',
    'connecting': 'joining',
    'connected': 'joining',
    'waiting_room': 'waiting_room',
    'joined_not_recording': 'joining',
    'joined_recording': 'recording',
    'joined_recording_paused': 'recording',
    'joining_breakout_room': 'recording',
    'leaving_breakout_room': 'recording',
    'joined_recording_permission_denied': 'failed',
    'leaving': 'leaving',
    'disconnecting': 'leaving',
    'post_processing': 'processing',
    'ended': 'processing',
    'fatal_error': 'failed',
    'data_deleted': 'failed',
}

# A bot id is one path segment: alphanumerics, dot, underscore and hyphen,
# at most 255 characters. Anything else (a slash, a query mark, a space)
# is refused at ingestion and percent-encoded at every use site below, so a
# provider answer cannot steer a request to another path on its own host.
_HANDLE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,254}')

# Event sub types that name why a bot did not get in or was put out.
_FAILURE_SUB_TYPES = {
    'request_to_join_denied': 'not_admitted',
    'waiting_room_timeout_exceeded': 'not_admitted',
    'meeting_not_started_waiting_for_host': 'not_admitted',
    'host_denied_permission': 'blocked_by_policy',
    'host_client_cannot_grant_permission': 'blocked_by_policy',
    'login_required': 'blocked_by_policy',
    'blocked_by_captcha': 'blocked_by_policy',
    'zoom_app_cannot_join_anonymously': 'blocked_by_policy',
    'webinar_attendee_needs_panelist_promotion': 'blocked_by_policy',
    'meeting_not_found': 'invalid_url',
    'unable_to_connect_to_meeting': 'invalid_url',
    'meeting_ended_before_bot_joined': 'not_admitted',
}

# Seconds a signed webhook's event time may differ from now: the same
# window Vexa's signed timestamp gets (vexa.WEBHOOK_TOLERANCE_SECONDS).
WEBHOOK_TOLERANCE_SECONDS = 300


class AttendeeAdapter(MeetingBotAdapter):
    name = 'Attendee'
    platforms = ('teams', 'zoom', 'google_meet', 'webex')
    notice_platforms = ('teams', 'zoom', 'google_meet', 'webex')
    notice_on_create = True
    supports_image = True

    def _headers(self):
        return {'Authorization': f'Token {self.api_key}', 'Content-Type': 'application/json'}

    def create_bot(self, url, platform, name, notice, *, image=None, max_seconds=None):
        body = {
            'meeting_url': url,
            'bot_name': name,
            'recording_settings': {'format': 'mp3'},
            'transcription_settings': {'enabled': False},
        }
        if notice:
            body['bot_chat_message'] = {'to': 'everyone', 'message': notice}
        if image:
            body['bot_image'] = {'type': 'image/png', 'data': base64.b64encode(image).decode('ascii')}
        if max_seconds:
            body['automatic_leave_settings'] = {'max_uptime_seconds': int(max_seconds)}
        if self.callback_url:
            body['webhooks'] = [{'url': self.callback_url, 'triggers': ['bot.state_change']}]
        answer = self._call('POST', '/api/v1/bots', json=body, expect=(200, 201))
        handle = answer.get('id') if isinstance(answer, dict) else None
        if not isinstance(handle, str) or _HANDLE.fullmatch(handle) is None:
            raise ProviderError('Attendee answered without a bot id')
        return CreatedBot(handle, self._status_of_bot(answer))

    def bot_state(self, handle):
        answer = self._call('GET', f"/api/v1/bots/{quote(str(handle), safe='')}")
        return self._status_of_bot(answer)

    def leave(self, handle):
        try:
            self._call('POST', f"/api/v1/bots/{quote(str(handle), safe='')}/leave")
        except ProviderError as e:
            # 400: the bot is in a state that cannot leave (it left already).
            if e.status != 400:
                raise

    def fetch_audio(self, handle, dest_path):
        try:
            answer = self._call('GET', f"/api/v1/bots/{quote(str(handle), safe='')}/recording")
        except ProviderError as e:
            if e.status == 404:
                raise NotReady('Attendee has no recording for the bot yet', status=404)
            raise
        url = answer.get('url') if isinstance(answer, dict) else None
        if not isinstance(url, str) or not url:
            raise NotReady('Attendee has no recording download for the bot yet')
        # _download validates the provider-supplied URL (HTTPS to a public
        # host, redirects re-validated) before fetching anything.
        self._download(url, dest_path)
        return '.mp3'

    def recording_started_at(self, handle):
        """The time the recording started, from the recording endpoint, or None."""
        try:
            answer = self._call('GET', f"/api/v1/bots/{quote(str(handle), safe='')}/recording")
        except ProviderError:
            return None
        return parse_time(answer.get('start_timestamp_ms')) if isinstance(answer, dict) else None

    def verify_webhook(self, headers, body):
        signature = headers.get('X-Webhook-Signature') or ''
        if not self.webhook_secret or not signature:
            return False
        try:
            payload = json.loads(body)
        except (TypeError, ValueError):
            return False
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        key = self._secret_key()
        if key is None:
            return False
        expected = base64.b64encode(hmac.new(key, canonical, hashlib.sha256).digest()).decode('ascii')
        if not hmac.compare_digest(expected, signature.strip()):
            return False
        # Replay protection, as Vexa's timestamp window: the signed payload
        # must name its delivery (the service deduplicates on it, see
        # webhook_delivery_id) and its event time must be fresh, so a
        # captured, validly signed delivery ages out at once instead of
        # being accepted whenever it is sent again. A delivery delayed
        # past the window is lost as a webhook, not as a bot: the poll
        # (service.poll_once) reads the same state.
        if self.webhook_delivery_id(payload) is None:
            return False
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        created_at = parse_time(data.get('created_at'))
        if created_at is None:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return abs((now - created_at).total_seconds()) <= WEBHOOK_TOLERANCE_SECONDS

    def webhook_delivery_id(self, payload):
        if not isinstance(payload, dict):
            return None
        delivery_id = payload.get('idempotency_key')
        return delivery_id if isinstance(delivery_id, str) and delivery_id else None

    def _secret_key(self):
        # The secret is the base64 form Attendee issues. Anything else fails
        # closed here instead of being keyed with its raw bytes, so the two
        # forms can never both verify.
        try:
            key = base64.b64decode(self.webhook_secret, validate=True)
        except (binascii.Error, TypeError, ValueError):
            return None
        return key or None

    def parse_webhook(self, payload):
        if not isinstance(payload, dict) or payload.get('trigger') != 'bot.state_change':
            return None
        handle = payload.get('bot_id')
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        if not isinstance(handle, str) or not handle:
            return None
        events = [{'type': data.get('event_type'), 'sub_type': data.get('event_sub_type'),
                   'created_at': data.get('created_at')}]
        return handle, self._status(data.get('new_state'), events)

    def check_connection(self):
        self._call('GET', '/api/v1/bots', params={'page_size': 1})

    # --- states ---------------------------------------------------------------

    def _status_of_bot(self, bot):
        if not isinstance(bot, dict):
            raise ProviderError('Attendee answered with something that is not a bot')
        events = bot.get('events') if isinstance(bot.get('events'), list) else []
        return self._status(bot.get('state'), events)

    def _status(self, provider_state, events):
        """BotStatus for an Attendee state and the events known with it.

        A bot that ended without ever recording is told apart by the caller,
        which knows whether the bot recorded (a webhook carries one event only).
        """
        state = _PLATFORM_STATES.get(provider_state) if isinstance(provider_state, str) else None
        events = [e for e in events if isinstance(e, dict)]
        types = [e.get('type') for e in events]
        sub_types = [e.get('sub_type') for e in events]
        status = BotStatus(state=state)
        if state == 'recording':
            for event in events:
                if event.get('type') in ('recording_permission_granted', 'joined_meeting'):
                    status.recording_started_at = parse_time(event.get('created_at'))
        if provider_state == 'ended' and 'post_processing_completed' in types:
            status.recording_ready = True
        status.failure_reason = next((_FAILURE_SUB_TYPES[s] for s in sub_types if s in _FAILURE_SUB_TYPES), None)
        if state == 'failed':
            if status.failure_reason is None:
                if provider_state == 'joined_recording_permission_denied':
                    status.failure_reason = 'blocked_by_policy'
                elif 'could_not_join_meeting' in types:
                    status.failure_reason = 'not_admitted'
                else:
                    status.failure_reason = 'provider_error'
        return status
