"""The adapter interface of meeting-bot providers.

A provider is a self-hosted meeting-bot service run by the administrator
(Attendee or Vexa). Each adapter turns the provider's API into the calls
below and the provider's states into BotStatus, in the states users see
(src/models/meeting_bot.py). The rest of Speakr never reads a provider's
own state names, ids or URLs.

A provider handle is the text an adapter needs to find its bot again. It is
stored on the row and passed back to the adapter; it is never logged,
returned by a route or sent in a webhook. Errors carry no URL, handle or
response body in their message.
"""

import ipaddress
import socket
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin, urlparse, urlsplit

from src.services.meeting_bots.platforms import detect_platform as _detect_platform

# Seconds for one call to the provider's API.
API_TIMEOUT = (10, 30)
# Seconds between two reads of a recording download before it is given up.
DOWNLOAD_TIMEOUT = (10, 120)
# The largest recording that is downloaded: 4 GiB.
MAX_DOWNLOAD_BYTES = 4 * 1024 ** 3
# Redirects a recording download may follow, each one re-validated before it
# is fetched (see MeetingBotAdapter._validate_download_url).
MAX_DOWNLOAD_REDIRECTS = 5
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)


def _resolved_addresses(host):
    """Every address ``host`` resolves to, in resolution order."""
    addresses = []
    for _family, _type, _proto, _name, sockaddr in socket.getaddrinfo(host, None):
        if sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    return addresses


def _effective_port(parsed):
    """The port ``parsed`` names, or the scheme default; None when invalid."""
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None:
        return port
    return 443 if (parsed.scheme or '').lower() == 'https' else 80

# Cloud instance-metadata endpoints are never a meeting-bot provider.
_CLOUD_METADATA_HOSTS = {'metadata.google.internal'}
_CLOUD_METADATA_IPS = {ipaddress.ip_address('169.254.169.254'),
                       ipaddress.ip_address('fd00:ec2::254')}


def validate_api_url(api_url):
    """The provider address to build adapter calls on, or ValueError.

    The address is set by the administrator and the documented setups reach
    it over a LAN or Docker-network address, so private, loopback and
    single-label service names stay accepted. What refuses is an address
    calls cannot be built on: no http(s) scheme or host, credentials, a
    query or fragment, an invalid port, or a cloud metadata endpoint. The
    refusal never repeats the address.
    """
    if not isinstance(api_url, str) or not api_url.strip():
        raise ValueError('meeting bot provider URL is required')
    value = api_url.strip()
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError('meeting bot provider URL is invalid')
    try:
        parts = urlsplit(value)
        _ = parts.port  # an invalid port raises here
        host = (parts.hostname or '').lower().rstrip('.')
    except ValueError:
        raise ValueError('meeting bot provider URL is invalid') from None
    if parts.scheme.lower() not in ('http', 'https') or not host:
        raise ValueError('meeting bot provider URL is invalid')
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError('meeting bot provider URL is invalid')
    if host in _CLOUD_METADATA_HOSTS:
        raise ValueError('meeting bot provider URL is invalid')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and address in _CLOUD_METADATA_IPS:
        raise ValueError('meeting bot provider URL is invalid')
    return value.rstrip('/')


class ProviderError(Exception):
    """A call to the provider failed.

    permanent marks a failure a retry cannot change (the provider refused the
    request), status the HTTP status when there was one. The message is safe
    to log: it never holds the URL, the handle or the provider's answer.
    """

    def __init__(self, message, *, permanent=False, status=None, reason=None):
        super().__init__(message)
        self.permanent = permanent
        self.status = status
        # A failure reason of FAILURE_REASONS when the refusal names one.
        self.reason = reason


class NotReady(ProviderError):
    """The recording is not ready to download yet."""


@dataclass
class BotStatus:
    """What the provider says about a bot, in Speakr's terms.

    state: one of STATES (src/models/meeting_bot.py), or None when the
    provider's state says nothing new. failure_reason: one of
    FAILURE_REASONS for a failed bot. recording_ready: the audio can be
    downloaded now.
    """
    state: Optional[str] = None
    failure_reason: Optional[str] = None
    recording_started_at: Optional[datetime] = None
    recording_ready: bool = False


@dataclass
class CreatedBot:
    """The answer to create_bot."""
    handle: str
    status: BotStatus


class MeetingBotAdapter:
    """The calls every provider adapter answers."""

    name = ''
    # The platforms the provider can join.
    platforms = ()
    # The platforms on which the provider posts a chat notice.
    notice_platforms = ()
    # Whether the notice goes with the request that creates the bot; else it
    # is posted with post_notice once the bot is in the meeting.
    notice_on_create = False
    # Whether the provider shows a picture sent with the bot.
    supports_image = False

    def __init__(self, api_url, api_key, webhook_secret=None, callback_url=None, session=None):
        import requests
        self.api_url = validate_api_url(api_url)
        self.api_key = api_key or ''
        self.webhook_secret = webhook_secret or ''
        # The address of Speakr's webhook route for this provider, when the
        # provider takes one per bot; None otherwise.
        self.callback_url = callback_url
        self.session = session or requests.Session()

    def detect_platform(self, url):
        """The platform of url (MeetingUrlError when refused). The provider's
        own platforms are checked by the caller against self.platforms."""
        return _detect_platform(url)

    def create_bot(self, url, platform, name, notice, *, image=None, max_seconds=None):
        """Send a bot to the meeting; returns CreatedBot."""
        raise NotImplementedError

    def bot_state(self, handle):
        """The bot's BotStatus, read from the provider."""
        raise NotImplementedError

    def leave(self, handle):
        """Make the bot leave the meeting; the audio recorded so far is kept."""
        raise NotImplementedError

    def post_notice(self, handle, notice):
        """Post the chat notice after the bot joined, where the provider needs it
        sent separately. Returns True when posted."""
        return False

    def fetch_audio(self, handle, dest_path):
        """Download the bot's audio to dest_path; returns the file extension
        (with its dot). Raises NotReady while there is nothing to download."""
        raise NotImplementedError

    def verify_webhook(self, headers, body):
        """Whether a webhook request (its headers and raw body) is signed with
        the webhook secret. False without a secret."""
        raise NotImplementedError

    def webhook_delivery_id(self, payload):
        """The provider's identifier for this one delivery of a webhook
        payload, or None when the provider gives a payload none (the
        service then relies on the signed timestamp alone, as Vexa's)."""
        return None

    def parse_webhook(self, payload):
        """(handle key, BotStatus) for a webhook payload about a bot, else None."""
        raise NotImplementedError

    def handle_key(self, handle):
        """The text a webhook names the bot by, for a stored handle."""
        return handle

    def check_connection(self):
        """A read-only call to the provider; raises ProviderError when it fails."""
        raise NotImplementedError

    # --- helpers --------------------------------------------------------------

    def _url(self, path):
        return f"{self.api_url}{path}"

    def _call(self, method, path, *, json=None, params=None, expect=(200, 201)):
        """One API call; the JSON answer, or ProviderError."""
        import requests
        try:
            response = self.session.request(method, self._url(path), json=json, params=params,
                                            headers=self._headers(), timeout=API_TIMEOUT,
                                            allow_redirects=False)
        except requests.RequestException as e:
            raise ProviderError(f"{self.name} could not be reached ({type(e).__name__})")
        if response.status_code not in expect:
            raise self._error_for(response.status_code)
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise ProviderError(f"{self.name} answered with something that is not JSON")

    def _error_for(self, status):
        if status in (401, 403):
            return ProviderError(f"{self.name} refused the API key (HTTP {status})", permanent=True, status=status)
        if status == 404:
            return ProviderError(f"{self.name} does not know the bot (HTTP 404)", permanent=True, status=status)
        if status in (400, 409, 422):
            return ProviderError(f"{self.name} refused the request (HTTP {status})", permanent=True, status=status)
        return ProviderError(f"{self.name} failed (HTTP {status})", status=status)

    def _headers(self):
        return {}

    def _is_provider_url(self, url):
        """Whether url is on the configured provider's own origin.

        The provider address is set by the administrator and commonly sits on
        a private or loopback docker network over plain HTTP (a Vexa raw file
        is fetched from that very origin); a download URL on any other origin
        comes from the provider's answer and is treated as untrusted.
        """
        if not isinstance(url, str):
            return False
        try:
            origin_url = urlparse(self.api_url)
            parsed = urlparse(url)
            if not origin_url.hostname or not parsed.hostname:
                return False
            return (parsed.hostname.lower(), _effective_port(parsed)) == \
                (origin_url.hostname.lower(), _effective_port(origin_url))
        except ValueError:
            return False

    def _validate_download_url(self, url):
        """Refuse a download URL Speakr must not fetch (permanent ProviderError).

        Every URL actually fetched is checked here, the first one and each
        redirect target before it is requested: an external URL must be HTTPS
        without userinfo and resolve only to public addresses, under the same
        blocklist the webhook SSRF guard uses
        (src/services/webhook_dispatch.py), failing closed when the host
        cannot be resolved. A URL on the provider's own origin is exempt:
        the administrator configured that origin (see _is_provider_url).
        The message never holds the URL.
        """
        refused = ProviderError(f"{self.name} recording download URL was refused", permanent=True)
        if not isinstance(url, str) or not url:
            raise refused
        try:
            parsed = urlparse(url)
            scheme = (parsed.scheme or '').lower()
            host = parsed.hostname
            has_userinfo = bool(parsed.username or parsed.password)
            bad_port = _effective_port(parsed) is None
        except ValueError:
            raise refused
        if scheme not in ('http', 'https') or not host or has_userinfo or bad_port:
            raise refused
        if self._is_provider_url(url):
            return
        if scheme != 'https':
            raise refused
        try:
            addresses = _resolved_addresses(host)
        except (OSError, UnicodeError, ValueError):
            raise refused
        if not addresses:
            raise refused
        from src.services.webhook_dispatch import _is_blocked_ip
        if any(_is_blocked_ip(address) for address in addresses):
            raise refused

    def _download(self, url, dest_path, headers=None):
        """Stream url to dest_path. A short or oversized file raises ProviderError.

        Redirects are followed by hand (allow_redirects=False on every
        request) so each hop is validated by _validate_download_url before
        it is fetched, and the provider's headers are sent only while the
        download stays on the provider's own origin.
        """
        import requests
        current_url = url
        for hop in range(MAX_DOWNLOAD_REDIRECTS + 1):
            self._validate_download_url(current_url)
            hop_headers = headers if (headers and self._is_provider_url(current_url)) else {}
            try:
                with self.session.get(current_url, headers=hop_headers or {}, stream=True,
                                      timeout=DOWNLOAD_TIMEOUT, allow_redirects=False) as response:
                    if response.status_code in _REDIRECT_STATUSES:
                        location = response.headers.get('Location')
                        if not location:
                            raise ProviderError(
                                f"{self.name} recording download failed (HTTP {response.status_code})",
                                status=response.status_code)
                        if hop == MAX_DOWNLOAD_REDIRECTS:
                            raise ProviderError(f"{self.name} recording download redirected too many times",
                                                permanent=True)
                        current_url = urljoin(current_url, location)
                        continue
                    if response.status_code in (403, 404, 410):
                        # An expired download link: a new one is asked for on the next attempt.
                        raise ProviderError(f"{self.name} recording download was refused (HTTP {response.status_code})",
                                            status=response.status_code)
                    if response.status_code != 200 and response.status_code != 206:
                        raise ProviderError(f"{self.name} recording download failed (HTTP {response.status_code})",
                                            status=response.status_code)
                    expected = response.headers.get('Content-Length')
                    written = 0
                    with open(dest_path, 'wb') as fh:
                        for chunk in response.iter_content(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            written += len(chunk)
                            if written > MAX_DOWNLOAD_BYTES:
                                raise ProviderError(f"{self.name} recording is larger than the download limit",
                                                    permanent=True)
                            fh.write(chunk)
            except requests.RequestException as e:
                raise ProviderError(f"{self.name} recording download broke off ({type(e).__name__})")
            if expected is not None and expected.isdigit() and int(expected) != written:
                raise ProviderError(f"{self.name} recording download is incomplete ({written} of {expected} bytes)")
            if written == 0:
                raise ProviderError(f"{self.name} recording is empty", permanent=True)
            return written
        raise ProviderError(f"{self.name} recording download redirected too many times", permanent=True)


def parse_time(value):
    """A provider's timestamp (ISO text, or milliseconds since the epoch) as naive UTC, or None."""
    from datetime import timezone
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed
