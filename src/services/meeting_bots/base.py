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
from urllib.parse import unquote, urljoin, urlparse, urlsplit, urlunsplit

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


def _effective_port(parsed):
    """The port ``parsed`` names, or the scheme default; None when invalid."""
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None:
        return port
    return 443 if (parsed.scheme or '').lower() == 'https' else 80


# Cloud instance-metadata endpoints are never a meeting-bot provider and
# never hold a recording. The addresses: AWS, Azure, Google and others
# (169.254.169.254, which the link-local rule below covers too), AWS over
# IPv6, Google over IPv6, Alibaba and Oracle.
_CLOUD_METADATA_HOSTS = {'metadata.google.internal'}
_CLOUD_METADATA_IPS = {ipaddress.ip_address('169.254.169.254'),
                       ipaddress.ip_address('fd00:ec2::254'),
                       ipaddress.ip_address('fd20:ce::254'),
                       ipaddress.ip_address('100.100.100.200'),
                       ipaddress.ip_address('192.0.0.192')}
_NAT64_NETWORKS = (ipaddress.ip_network('64:ff9b::/96'), ipaddress.ip_network('64:ff9b:1::/48'))


def _is_refused_address(text):
    """Whether ``text`` is an address literal no request may go to: a cloud
    metadata address or any link-local address (169.254.0.0/16, fe80::/10),
    also when an IPv6 form holds the IPv4 address (mapped, 6to4, Teredo,
    NAT64). Private, Docker-network and loopback addresses are not refused:
    a self-hosted provider and its storage are on them. Text that is not an
    address literal is not refused here."""
    try:
        address = ipaddress.ip_address(str(text).split('%', 1)[0])
    except ValueError:
        return False
    candidates = [address]
    if address.version == 6:
        if address.ipv4_mapped is not None:
            candidates.append(address.ipv4_mapped)
        if address.sixtofour is not None:
            candidates.append(address.sixtofour)
        if address.teredo is not None:
            candidates.extend(address.teredo)
        if any(address in network for network in _NAT64_NETWORKS):
            candidates.append(ipaddress.ip_address(int(address) & 0xFFFFFFFF))
    return any(candidate.is_link_local or candidate in _CLOUD_METADATA_IPS for candidate in candidates)


def _is_refused_host(host):
    """Whether a URL's host is a cloud metadata name or a refused address literal."""
    name = (host or '').lower().rstrip('.')
    return name in _CLOUD_METADATA_HOSTS or _is_refused_address(name)


def _resolved_addresses(host):
    """Every address ``host`` resolves to, in resolution order."""
    addresses = []
    for _family, _type, _proto, _name, sockaddr in socket.getaddrinfo(host, None):
        if sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    return addresses


def split_api_url(api_url):
    """(address, credentials) for the configured provider address, or ValueError.

    The address is set by the administrator and the documented setups reach
    it over a LAN or Docker-network address, so private, loopback and
    single-label service names stay accepted, over HTTP too. A user name and
    password in the address (a provider behind a proxy that asks for them)
    are taken out of the address and returned apart as (user, password), so
    that they are sent only to the provider's own origin and are never part
    of a URL that is built, compared or followed; without both, credentials
    is None. What refuses is an address calls cannot be built on (no http(s)
    scheme or host, a query string, a fragment, an invalid port, a space or
    control character) and a cloud metadata or link-local address. The
    ValueError names the reason and never repeats any part of the address.
    """
    if not isinstance(api_url, str) or not api_url.strip():
        raise ValueError('the address is empty')
    value = api_url.strip()
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError('the address has a space or a control character')
    try:
        parts = urlsplit(value)
        _ = parts.port  # an invalid port raises here
        host = (parts.hostname or '').lower().rstrip('.')
        username, password = parts.username, parts.password
    except ValueError:
        raise ValueError('the address has an invalid host or port') from None
    if parts.scheme.lower() not in ('http', 'https'):
        raise ValueError('the address does not start with http:// or https://')
    if not host:
        raise ValueError('the address has no host')
    if parts.query or '?' in value:
        raise ValueError('the address has a query string (the part from "?")')
    if parts.fragment or '#' in value:
        raise ValueError('the address has a fragment (the part from "#")')
    if _is_refused_host(host):
        raise ValueError('the address is a cloud metadata or link-local address')
    credentials = None
    if username is not None or password is not None:
        # As the requests library reads them: both parts, percent-decoded;
        # a user name without a password sends nothing.
        if username is not None and password is not None:
            credentials = (unquote(username), unquote(password))
        value = urlunsplit((parts.scheme, parts.netloc.rpartition('@')[2], parts.path, '', ''))
    return value.rstrip('/'), credentials


def validate_api_url(api_url):
    """The provider address to build adapter calls on, without credentials,
    or ValueError (see split_api_url)."""
    return split_api_url(api_url)[0]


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
        # Credentials in the configured address are kept apart from it and
        # go only with requests to the provider's own origin.
        self.api_url, self._url_credentials = split_api_url(api_url)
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

    def create_bot(self, url, platform, name, notice, *, image=None, max_seconds=None, request_id=None):
        """Send a bot to the meeting; returns CreatedBot. request_id is a text
        of Speakr that names this one request, for find_bot."""
        raise NotImplementedError

    def find_bot(self, url, platform, *, request_id=None, known=frozenset()):
        """The bot of a create_bot call whose answer was lost, as a
        CreatedBot, or None. known holds the handle_key of every bot that
        Speakr knows already."""
        raise NotImplementedError

    def in_meeting_of(self, handle, url, platform):
        """Whether the provider counts the bot of handle and a link as the
        same meeting. Asked after the provider refused a second bot."""
        return False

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
                                            allow_redirects=False, **self._credentials())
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

    def _credentials(self):
        """The auth argument of a request to the provider's own origin: the
        user name and password of the configured address, when it has them."""
        return {'auth': self._url_credentials} if self._url_credentials else {}

    def _is_provider_url(self, url):
        """Whether url is on the configured provider's own origin (scheme,
        host and port).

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
            return ((parsed.scheme or '').lower(), parsed.hostname.lower().rstrip('.'), _effective_port(parsed)) == \
                ((origin_url.scheme or '').lower(), origin_url.hostname.lower().rstrip('.'),
                 _effective_port(origin_url))
        except ValueError:
            return False

    def _validate_download_url(self, url):
        """Refuse a download URL Speakr must not fetch (permanent ProviderError).

        Every URL actually fetched is checked here, the first one and each
        redirect target before it is requested: it must be an http(s) URL
        with a host and a valid port, without userinfo, and its host must
        not be a cloud metadata or link-local address, neither as written
        nor as the name resolves. LAN, Docker-network and loopback hosts are
        accepted, over HTTP too: the storage of a self-hosted provider is on
        them. A URL on the provider's own origin is not resolved: the
        administrator configured that origin and validate_api_url checked
        it. A name that does not resolve here is not refused: the request
        fails by itself, or a proxy resolves the name. The message never
        holds the URL.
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
        if _is_refused_host(host):
            raise refused
        try:
            addresses = _resolved_addresses(host)
        except (OSError, UnicodeError, ValueError):
            return
        if any(_is_refused_address(address) for address in addresses):
            raise refused

    def _download(self, url, dest_path, headers=None):
        """Stream url to dest_path. A short or oversized file raises ProviderError.

        Redirects are followed by hand (allow_redirects=False on every
        request) so each hop is validated by _validate_download_url before
        it is fetched, and the provider's headers and the credentials of
        the configured address are sent only while the download stays on
        the provider's own origin.
        """
        import requests
        current_url = url
        for hop in range(MAX_DOWNLOAD_REDIRECTS + 1):
            self._validate_download_url(current_url)
            on_provider = self._is_provider_url(current_url)
            hop_headers = headers if (headers and on_provider) else {}
            hop_credentials = self._credentials() if on_provider else {}
            try:
                with self.session.get(current_url, headers=hop_headers or {}, stream=True,
                                      timeout=DOWNLOAD_TIMEOUT, allow_redirects=False,
                                      **hop_credentials) as response:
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


def rows_of(answer, key):
    """The objects in the list key of a provider's answer; none for an answer of another shape."""
    rows = answer.get(key) if isinstance(answer, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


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
