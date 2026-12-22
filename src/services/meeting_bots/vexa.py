"""Vexa (github.com/Vexa-ai/vexa), checked against the docs of v0.13.4.

- POST /bots with ``X-API-Key``: meeting_url, platform (google_meet, zoom,
  teams), bot_name, transcribe_enabled false, recording_enabled true. The
  answer is the meeting row: an integer id, platform, native_meeting_id and
  status. Vexa records audio only and keeps the camera off.
- GET /meetings/{id}: status (requested, joining, awaiting_admission,
  needs_help, active, stopping, completed, failed) and completion_reason.
  After the end also retained_context, in the versions that record it: the
  participants and when the platform highlighted each. Its times are UTC;
  capture_started_at_ms of the audio file (GET /recordings) is the moment the
  audio begins.
- DELETE /bots/{platform}/{native_meeting_id}: the bot leaves.
- POST /bots/google_meet/{native_meeting_id}/chat {"text"}: chat, on Meet
  only and only while the bot is active.
- GET /recordings?meeting_id=, GET /recordings/{id}/master?type=audio, then
  GET /recordings/{id}/media/{media_file_id}/raw?type=audio&download=1.
- Webhooks (meeting.completed, bot.failed, meeting.status_change) are set
  per Vexa user or as the operator's system webhook; they are signed in
  X-Webhook-Signature as ``sha256=<hex>``, the HMAC-SHA256 of
  ``<X-Webhook-Timestamp>.<raw body>``. Vexa has no per-bot webhook and no
  working per-bot time limit, so Speakr polls and makes the bot leave after
  meeting_bot_max_minutes itself.

The stored handle is JSON: the meeting id, the Vexa platform and the native
meeting id, which leaving and chat need.
"""

import hashlib
import hmac
import json
import time
from datetime import datetime
from urllib.parse import quote

from src.services.meeting_bots.base import (
    BotStatus, CreatedBot, MeetingBotAdapter, NotReady, ProviderError, parse_time,
)

_VEXA_PLATFORMS = {'teams': 'teams', 'zoom': 'zoom', 'google_meet': 'google_meet'}

_STATES = {
    'idle': 'joining',
    'scheduled': 'joining',
    'requested': 'joining',
    'joining': 'joining',
    'awaiting_admission': 'waiting_room',
    'needs_help': 'waiting_room',
    'active': 'recording',
    'stopping': 'leaving',
    'completed': 'processing',
    'failed': 'failed',
}

_REASONS = {
    'awaiting_admission_timeout': 'not_admitted',
    'awaiting_admission_rejected': 'not_admitted',
    'startup_alone': 'not_admitted',
    'evicted': 'removed',
    'platform_join_refused': 'blocked_by_policy',
    'auth_session_missing': 'blocked_by_policy',
    'validation_error': 'invalid_url',
    'join_failure': 'join_failed',
}

_RETAINED_CONTEXT_VERSION = 1

# Seconds a signed webhook may be old.
WEBHOOK_TOLERANCE_SECONDS = 300


class VexaAdapter(MeetingBotAdapter):
    name = 'Vexa'
    platforms = ('teams', 'zoom', 'google_meet')
    notice_platforms = ('google_meet',)
    supports_image = False

    def _headers(self):
        return {'X-API-Key': self.api_key, 'Content-Type': 'application/json'}

    @staticmethod
    def _handle(handle):
        try:
            value = json.loads(handle)
        except (TypeError, ValueError):
            raise ProviderError('Vexa bot handle cannot be read', permanent=True)
        if not isinstance(value, dict) or not isinstance(value.get('id'), int):
            raise ProviderError('Vexa bot handle cannot be read', permanent=True)
        return value

    def handle_key(self, handle):
        try:
            return str(self._handle(handle)['id'])
        except ProviderError:
            return None

    def create_bot(self, url, platform, name, notice, *, image=None, max_seconds=None):
        body = {
            'meeting_url': url,
            'platform': _VEXA_PLATFORMS[platform],
            'bot_name': name,
            'transcribe_enabled': False,
            'recording_enabled': True,
        }
        answer = self._call('POST', '/bots', json=body, expect=(200, 201))
        if not isinstance(answer, dict) or not isinstance(answer.get('id'), int):
            raise ProviderError('Vexa answered without a meeting id')
        answered_platform = answer.get('platform')
        if answered_platform:
            if not isinstance(answered_platform, str) or answered_platform not in _VEXA_PLATFORMS:
                raise ProviderError('Vexa answered with an unknown platform', permanent=True)
            platform_value = answered_platform
        else:
            platform_value = body['platform']
        handle = json.dumps({'id': answer['id'], 'platform': platform_value,
                             'native': answer.get('native_meeting_id')}, separators=(',', ':'))
        return CreatedBot(handle, self._status_of_meeting(answer))

    def bot_state(self, handle):
        info = self._handle(handle)
        meeting = self._call('GET', f"/meetings/{info['id']}")
        status = self._status_of_meeting(meeting)
        if status.state == 'processing':
            status.recording_ready = self._recording(info['id']) is not None
        return status

    def leave(self, handle):
        info = self._handle(handle)
        if not info.get('native'):
            raise ProviderError('Vexa bot handle has no meeting id', permanent=True)
        try:
            self._call('DELETE', f"/bots/{quote(info['platform'], safe='')}/{quote(str(info['native']), safe='')}",
                       expect=(200, 202, 204))
        except ProviderError as e:
            if e.status not in (404, 409):
                raise

    def post_notice(self, handle, notice):
        info = self._handle(handle)
        if info.get('platform') != 'google_meet' or not info.get('native') or not notice:
            return False
        self._call('POST', f"/bots/google_meet/{quote(str(info['native']), safe='')}/chat",
                   json={'text': notice[:2000]}, expect=(200, 201, 202, 204))
        return True

    def _recording(self, meeting_id):
        """The newest recording of the meeting that has media, or None."""
        answer = self._call('GET', '/recordings', params={'meeting_id': meeting_id, 'limit': 10})
        rows = answer.get('recordings') if isinstance(answer, dict) else None
        for row in rows or []:
            if isinstance(row, dict) and row.get('media_files') and row.get('status') in (None, 'completed'):
                return row
        return None

    def fetch_audio(self, handle, dest_path):
        info = self._handle(handle)
        recording = self._recording(info['id'])
        if recording is None:
            raise NotReady('Vexa has no recording for the bot yet')
        rid = recording.get('id')
        master = self._call('GET', f"/recordings/{quote(str(rid), safe='')}/master", params={'type': 'audio'})
        media_id = master.get('media_file_id') if isinstance(master, dict) else None
        if media_id is None:
            raise NotReady('Vexa has no audio file for the recording yet')
        fmt = 'wav'
        for media in recording.get('media_files') or []:
            if isinstance(media, dict) and str(media.get('id')) == str(media_id) and media.get('format'):
                fmt = str(media['format']).lower()
        url = self._url(f"/recordings/{quote(str(rid), safe='')}/media/{quote(str(media_id), safe='')}/raw"
                        f"?type=audio&download=1")
        self._download(url, dest_path, headers={'X-API-Key': self.api_key})
        return '.' + (fmt if fmt in ('wav', 'webm', 'ogg', 'mp3', 'm4a', 'flac') else 'wav')

    def speaker_activity(self, handle):
        info = self._handle(handle)
        meeting = self._call('GET', f"/meetings/{info['id']}")
        context = meeting.get('retained_context') if isinstance(meeting, dict) else None
        if not isinstance(context, dict) or context.get('schema_version') != _RETAINED_CONTEXT_VERSION:
            return None
        return _speaker_timeline(context, self._capture_start(self._recording(info['id'])))

    @staticmethod
    def _capture_start(recording):
        """When the recording's audio begins, or None when Vexa names no
        moment or more than one."""
        starts = {media.get('capture_started_at_ms') for media in (recording or {}).get('media_files') or []
                  if isinstance(media, dict) and media.get('type') in (None, 'audio')}
        starts.discard(None)
        value = starts.pop() if len(starts) == 1 else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return None
        return parse_time(value)

    def verify_webhook(self, headers, body):
        signature = (headers.get('X-Webhook-Signature') or '').strip()
        timestamp = (headers.get('X-Webhook-Timestamp') or '').strip()
        if not self.webhook_secret or not signature.startswith('sha256=') or not timestamp.isdigit():
            return False
        if abs(time.time() - int(timestamp)) > WEBHOOK_TOLERANCE_SECONDS:
            return False
        if isinstance(body, str):
            body = body.encode('utf-8')
        mac = hmac.new(self.webhook_secret.encode('utf-8'), timestamp.encode('ascii') + b'.' + body, hashlib.sha256)
        return hmac.compare_digest('sha256=' + mac.hexdigest(), signature)

    def parse_webhook(self, payload):
        if not isinstance(payload, dict):
            return None
        event = payload.get('event_type')
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        meeting = data.get('meeting') if isinstance(data.get('meeting'), dict) else None
        if event not in ('meeting.completed', 'bot.failed', 'meeting.status_change', 'meeting.started') \
                or meeting is None or not isinstance(meeting.get('id'), int):
            return None
        meeting = dict(meeting)
        change = data.get('status_change') if isinstance(data.get('status_change'), dict) else {}
        new_status = change.get('new_status') or change.get('to')
        if isinstance(new_status, str):
            meeting['status'] = new_status
        if event == 'bot.failed':
            meeting['status'] = 'failed'
        elif event == 'meeting.completed' and meeting.get('status') != 'failed':
            meeting['status'] = 'completed'
        return str(meeting['id']), self._status_of_meeting(meeting)

    def check_connection(self):
        self._call('GET', '/bots/status')

    def _status_of_meeting(self, meeting):
        if not isinstance(meeting, dict):
            raise ProviderError('Vexa answered with something that is not a meeting')
        provider_state = meeting.get('status')
        state = _STATES.get(provider_state) if isinstance(provider_state, str) else None
        status = BotStatus(state=state)
        if state in ('recording', 'leaving', 'processing'):
            status.recording_started_at = parse_time(meeting.get('start_time'))
        reason = meeting.get('completion_reason')
        if state == 'failed':
            status.failure_reason = _REASONS.get(reason, 'provider_error')
        elif isinstance(reason, str) and reason in _REASONS:
            status.failure_reason = _REASONS[reason]
        return status


def _speaker_timeline(context, audio_start):
    """retained_context as the value for Recording.meeting_speakers, or None.

    Without audio_start the names are kept and the times are not. Vexa numbers
    the events and drops some from the middle of a very long list: where seq
    jumps, the time between the two events is unknown. A turn without an end
    lasts until the participant was last seen.
    """
    from src.services.meeting_speaker_hints import build

    def seconds(value):
        at = parse_time(value) if isinstance(value, str) else None
        return (at - audio_start).total_seconds() if isinstance(at, datetime) else None

    people = {}
    for participant in context.get('participants') or []:
        if isinstance(participant, dict) and isinstance(participant.get('participant_key'), str):
            people[participant['participant_key']] = participant
    if audio_start is None:
        return build('vexa', [(p.get('display_name'), ()) for p in people.values()], timed=False)

    events = [e for e in context.get('speaker_events') or []
              if isinstance(e, dict) and type(e.get('seq')) is int and e.get('participant_key') in people]
    turns = {key: [] for key in people}
    unknown, speaking = [], {}
    last_seq, last_at, resumed_at = 0, 0.0, None
    for event in sorted(events, key=lambda e: e['seq']):
        at = seconds(event.get('at'))
        if at is None:
            continue
        if event['seq'] > last_seq + 1:
            unknown.append((last_at, at))
            for key, since in speaking.items():
                turns[key].append((since, last_at))
            speaking, resumed_at = {}, at
        key = event['participant_key']
        if event.get('kind') == 'started_speaking':
            speaking.setdefault(key, at)
        elif event.get('kind') == 'stopped_speaking':
            # After a jump, an end without a beginning belongs to a turn that
            # began in the unknown time.
            since = speaking.pop(key, resumed_at)
            if since is not None:
                turns[key].append((since, at))
        last_seq, last_at = event['seq'], at
    for key, since in speaking.items():
        end = seconds(people[key].get('last_seen_at'))
        if end is not None:
            turns[key].append((since, end))
    return build('vexa', [(p.get('display_name'), turns[key]) for key, p in people.items()], unknown)
