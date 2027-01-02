"""Webhook dispatch service (#275).

Two responsibilities:

1. ``emit_webhook_event(user_id, event_type, data, *, app=None)`` — the
   call-site API. Cheap and synchronous: looks up the user's subscribed
   webhooks, creates a ``WebhookDelivery`` row per match, and returns.
   Safe to call from request handlers and from the job_queue worker.
2. ``run_dispatcher_pass(app)`` — the background sweep. Picks up
   ``pending`` deliveries plus ``failed`` deliveries whose
   ``next_retry_at`` has elapsed, POSTs them with the HMAC signature,
   and updates the row. Auto-pauses the parent webhook after N
   consecutive failures.

The dispatcher is launched from ``src/config/startup.py`` as a daemon
thread, matching the pattern used by the recording-session cleanup
sweep.

Security:

- HMAC-SHA256 signature in ``Speakr-Signature`` (``sha256=<hex>``).
- ``Speakr-Delivery-Id`` and ``Speakr-Event`` headers for idempotency
  and cheap routing.
- ``Speakr-Timestamp`` so receivers can reject stale deliveries.
- SSRF guard: outbound URLs are resolved and validated against a
  private-network blocklist, and the delivery connects only to the
  addresses that were validated (no second DNS lookup, #694).
  ``allow_http`` only opens the http:// scheme; private hosts still
  require the admin allowlist.
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
from socket import timeout as SocketTimeout
import threading
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.poolmanager import PoolManager
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from src.database import db
from src.models import Webhook, WebhookDelivery, WEBHOOK_EVENT_TYPES


logger = logging.getLogger(__name__)


# ---- Config knobs (read fresh each call so tests can patch env) ------------

def _delivery_timeout() -> float:
    try:
        return float(os.environ.get('WEBHOOK_DELIVERY_TIMEOUT_SECONDS', '10'))
    except (TypeError, ValueError):
        return 10.0


def _delivery_deadline() -> float:
    """Total seconds for one delivery attempt: connecting, sending and
    reading the response (#752). The timeout above bounds each socket
    operation only, so a receiver that sends a byte now and then could
    otherwise hold the dispatcher for as long as it likes."""
    try:
        return float(os.environ.get('WEBHOOK_DELIVERY_DEADLINE_SECONDS', '30'))
    except (TypeError, ValueError):
        return 30.0


# Bytes of the response body that are read: enough for the stored preview of
# 2,000 characters in any UTF-8 text. The rest is never read (#752).
_RESPONSE_READ_LIMIT = 8192


def _max_attempts() -> int:
    try:
        return max(1, int(os.environ.get('WEBHOOK_MAX_ATTEMPTS', '5')))
    except (TypeError, ValueError):
        return 5


def _autopause_failures() -> int:
    try:
        return max(1, int(os.environ.get('WEBHOOK_AUTOPAUSE_FAILURES', '10')))
    except (TypeError, ValueError):
        return 10


# With trials switched off, how long a delivery of an auto-paused webhook
# waits before the dispatcher looks at it again.
PAUSED_RECHECK_SECONDS = 300


def _trial_interval_seconds() -> int:
    """How often an auto-paused webhook gets a trial-fire delivery.

    Defaults to one hour: long enough that a flapping endpoint doesn't
    flood the receiver, short enough that a recovered endpoint resumes
    within a working day. Set 0 to disable trial-fires entirely (the
    webhook then stays paused until the user manually re-enables).
    """
    try:
        return max(0, int(os.environ.get('WEBHOOK_TRIAL_INTERVAL_SECONDS', '3600')))
    except (TypeError, ValueError):
        return 3600


def _dispatcher_interval() -> int:
    try:
        return max(1, int(os.environ.get('WEBHOOK_DISPATCHER_INTERVAL_SECONDS', '5')))
    except (TypeError, ValueError):
        return 5


def _max_per_user() -> int:
    try:
        return max(1, int(os.environ.get('WEBHOOK_MAX_PER_USER', '10')))
    except (TypeError, ValueError):
        return 10


def _global_enabled() -> bool:
    return os.environ.get('WEBHOOK_GLOBAL_ENABLED', 'true').lower() != 'false'


def delivery_retention_days() -> int:
    """webhook_delivery_retention_days; 0 (or less) keeps delivery records without limit."""
    from src.utils import system_settings
    return max(0, system_settings.get('webhook_delivery_retention_days'))


def omit_titles() -> bool:
    """webhook_omit_titles: leave the title and the original filename out of payloads."""
    from src.utils import system_settings
    return bool(system_settings.get('webhook_omit_titles'))


# The payload fields that name a recording in the words of its owner.
TITLE_FIELDS = ('title', 'original_filename')


def _intranet_host_allowlist():
    """Return a compiled regex matching admin-allowlisted intranet hosts.

    Off by default: the env var is empty so the regex matches nothing,
    meaning private IPs are blocked. Operators who genuinely want to
    POST to internal services set ``WEBHOOK_INTRANET_HOST_ALLOWLIST`` to
    a regex like ``^(home\\.lan|192\\.168\\.1\\.\\d+)$``.
    """
    raw = os.environ.get('WEBHOOK_INTRANET_HOST_ALLOWLIST', '')
    if not raw:
        return None
    try:
        return re.compile(raw)
    except re.error as e:
        logger.warning(f"Invalid WEBHOOK_INTRANET_HOST_ALLOWLIST regex {raw!r}: {e}")
        return None


# Retry delays in seconds for attempts 1, 2, 3, 4, 5+.
_RETRY_DELAYS = [0, 30, 120, 600, 3600]


def _delay_for_attempt(attempt_count: int) -> int:
    """Return the delay (seconds) BEFORE this attempt. attempt_count is
    1-indexed: 1 = first attempt (immediate)."""
    if attempt_count <= 0:
        return 0
    if attempt_count - 1 < len(_RETRY_DELAYS):
        return _RETRY_DELAYS[attempt_count - 1]
    return _RETRY_DELAYS[-1]


# ---- URL safety / SSRF guard ----------------------------------------------

# The platform service of Azure virtual machines: a public address by its
# number, answered by the host of the virtual machine.
_AZURE_PLATFORM = ipaddress.ip_address('168.63.129.16')
_NAT64_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _is_blocked_ip(ip_str) -> bool:
    """True unless ``ip_str`` is an address on the public internet.

    Fails closed: an unparseable value is treated as blocked. Shared by the
    URL validation (below) and the connect-time peer check (SSRFGuardAdapter)
    so the two can never disagree.
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip == _AZURE_PLATFORM:
        return True
    if ip.version == 6 and (ip.sixtofour is not None or ip.teredo is not None
                            or any(ip in net for net in _NAT64_NETWORKS)):
        # A 6to4 (2002::/16), Teredo (2001::/32) or NAT64 address names an
        # IPv4 host that a relay or gateway would reach, a private one
        # included. Whether is_private covers these ranges depends on the
        # Python version, so they are refused here by name
        # (GHSA-qgv9-7c2w-4cpj).
        return True
    # is_global is the rule: a range missing from the other properties is
    # refused too, such as 100.64.0.0/10 (carrier-grade NAT, Tailscale and the
    # metadata service of Alibaba Cloud), which is_private leaves out.
    return (
        not ip.is_global
        or ip.is_loopback or ip.is_private or ip.is_link_local
        or ip.is_reserved or ip.is_multicast or ip.is_unspecified
        or (ip.version == 6 and ip.is_site_local)
    )


class _WebhookSSRFError(Exception):
    """Raised at connect time when a webhook connection would reach an address
    that was not validated, or a blocked one."""


def _normalize_host(host) -> str:
    """Lower-cased host without IPv6 brackets or a trailing dot, so the URL
    host and the connection host compare equal."""
    return (host or '').strip('[]').rstrip('.').lower()


def _guard_peer(conn) -> None:
    """Abort the connection unless its actual peer IP is acceptable.

    Runs after ``connect()`` (TCP + TLS) but before any HTTP request bytes are
    sent, so an unexpected peer is dropped before it can receive the payload or
    leak a response (GHSA-2m89-mxcv-gv93). A pinned connection (#694) must end
    at one of the addresses validated for its host; any connection to a blocked
    address is refused unless the host is on the intranet allowlist.
    """
    try:
        peer_ip = conn.sock.getpeername()[0]
    except Exception as e:  # pragma: no cover - defensive
        _quiet_close(conn)
        raise _WebhookSSRFError(f'could not determine peer address: {e}')
    pins = getattr(conn, '_ssrf_pins', None)
    if pins is not None:
        allowed = pins.get(_normalize_host(conn.host), ())
        if not any(_same_ip(peer_ip, ip) for ip in allowed):
            _quiet_close(conn)
            raise _WebhookSSRFError(f'connection reached an unvalidated address ({peer_ip})')
    if _is_blocked_ip(peer_ip) and not getattr(conn, '_ssrf_allow_private', False):
        _quiet_close(conn)
        raise _WebhookSSRFError(f'connection resolved to a blocked address ({peer_ip})')


def _same_ip(a, b) -> bool:
    try:
        return ipaddress.ip_address(a) == ipaddress.ip_address(b)
    except ValueError:
        return False


def _quiet_close(conn) -> None:
    try:
        conn.close()
    except Exception:  # pragma: no cover
        pass


def _open_pinned_socket(ip, port, timeout, source_address=None, socket_options=None):
    """A TCP socket connected to the literal address ``ip``.

    No name resolution takes place here: the address is the one validated
    before the request, so a DNS change between validation and connection
    cannot retarget it (#694).
    """
    family = socket.AF_INET6 if ':' in ip else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        for opt in socket_options or ():
            sock.setsockopt(*opt)
        if isinstance(timeout, (int, float)):
            sock.settimeout(timeout)
        if source_address:
            sock.bind(source_address)
        sock.connect((ip, port))
        return sock
    except BaseException:
        sock.close()
        raise


class _WebhookDeadlineError(requests.ConnectionError):
    """The delivery attempt ran past its total deadline: a network error,
    retried like one."""


# The deadline of the delivery running on this thread (see _Deadline).
_active_deadline = threading.local()


class _Deadline:
    """Shuts down the sockets of one delivery attempt when its total time is
    up, so a read that is blocked or keeps receiving a byte at a time ends
    (#752). Connections register their sockets as they open them."""

    def __init__(self, seconds):
        self.expired = False
        self._socks = []
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(seconds, 0), self._expire)
        self._timer.daemon = True

    def __enter__(self):
        _active_deadline.current = self
        self._timer.start()
        return self

    def __exit__(self, *exc):
        self._timer.cancel()
        _active_deadline.current = None
        return False

    @staticmethod
    def _shut(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def add(self, sock):
        with self._lock:
            self._socks.append(sock)
            if self.expired:
                self._shut(sock)

    def _expire(self):
        with self._lock:
            self.expired = True
            for sock in self._socks:
                self._shut(sock)


def _track_socket(sock):
    deadline = getattr(_active_deadline, 'current', None)
    if deadline is not None and sock is not None:
        deadline.add(sock)


class _PinnedConnectionMixin:
    """Connect to the validated addresses of the host instead of resolving it
    again. The URL host stays the HTTP Host header, the TLS SNI name and the
    name the certificate is verified against; only the TCP target is pinned.

    ``_ssrf_pins`` maps a normalized host to its validated addresses; None
    keeps the default resolution (the peer is still checked after connect).
    A host that is not pinned, such as a redirect target, fails closed.
    """
    _ssrf_pins = None
    _ssrf_allow_private = False

    def _new_conn(self):
        sock = self._open_conn()
        _track_socket(sock)
        return sock

    def _open_conn(self):
        if self._ssrf_pins is None:
            return super()._new_conn()
        host = _normalize_host(self.host)
        if host not in self._ssrf_pins:
            raise _WebhookSSRFError(f'no validated address for host {self.host}')
        addresses = self._ssrf_pins[host]
        if not addresses:
            # The host did not resolve at validation: a normal, retryable
            # network error, never a fresh lookup.
            raise NewConnectionError(self, f'Failed to resolve {self.host}')
        error = None
        for ip in addresses:
            try:
                sock = _open_pinned_socket(
                    ip, self.port, self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except SocketTimeout as e:
                error = ConnectTimeoutError(
                    self, f'Connection to {self.host} ({ip}) timed out. (connect timeout={self.timeout})')
                error.__cause__ = e
            except OSError as e:
                error = NewConnectionError(self, f'Failed to establish a new connection to {ip}: {e}')
                error.__cause__ = e
            else:
                return sock
        raise error


class _GuardedHTTPConnection(_PinnedConnectionMixin, HTTPConnection):
    def connect(self):
        super().connect()
        _track_socket(self.sock)
        _guard_peer(self)


class _GuardedHTTPSConnection(_PinnedConnectionMixin, HTTPSConnection):
    def connect(self):
        super().connect()
        _track_socket(self.sock)
        _guard_peer(self)


class _GuardedHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection


class _GuardedHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection


class _SSRFGuardPoolManager(PoolManager):
    def __init__(self, *args, pins=None, allow_private=False, **kwargs):
        super().__init__(*args, **kwargs)
        if pins is None and not allow_private:
            http_pool, https_pool = _GuardedHTTPConnectionPool, _GuardedHTTPSConnectionPool
        else:
            settings = {'_ssrf_pins': pins, '_ssrf_allow_private': allow_private}
            http_conn = type('_PinnedHTTPConnection', (_GuardedHTTPConnection,), settings)
            https_conn = type('_PinnedHTTPSConnection', (_GuardedHTTPSConnection,), settings)
            http_pool = type('_PinnedHTTPConnectionPool', (HTTPConnectionPool,), {'ConnectionCls': http_conn})
            https_pool = type('_PinnedHTTPSConnectionPool', (HTTPSConnectionPool,), {'ConnectionCls': https_conn})
        self.pool_classes_by_scheme = {'http': http_pool, 'https': https_pool}


class SSRFGuardAdapter(HTTPAdapter):
    """requests adapter whose connections go to pinned, validated addresses
    (when ``pins`` is given) and whose real peer IP is verified after connect
    (see _guard_peer)."""

    def __init__(self, *args, pins=None, allow_private=False, **kwargs):
        self._ssrf_pins = pins
        self._ssrf_allow_private = allow_private
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        self.poolmanager = _SSRFGuardPoolManager(
            num_pools=connections, maxsize=maxsize, block=block,
            pins=getattr(self, '_ssrf_pins', None),
            allow_private=getattr(self, '_ssrf_allow_private', False),
            **pool_kwargs
        )


def ssrf_guarded_session(pins=None, allow_private=False) -> requests.Session:
    """A requests Session whose connections are peer-IP-verified. Retries are
    disabled so a blocked connection fails fast rather than re-resolving.

    ``pins`` ({host: [validated IPs]}) makes every connection go to those
    addresses only (#694); ``allow_private`` relaxes the blocked-address check
    for an allowlisted intranet host, never the pinning.
    """
    session = requests.Session()
    # A proxy from HTTP(S)_PROXY would make the connection in place of the
    # guarded adapter, to an address that nobody validated, and .netrc would
    # add credentials. The CA bundle variables are kept.
    session.trust_env = False
    session.verify = os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE') or True
    adapter = SSRFGuardAdapter(max_retries=0, pins=pins, allow_private=allow_private)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session


def _host_is_allowlisted(url: str) -> bool:
    """True if the URL's host matches WEBHOOK_INTRANET_HOST_ALLOWLIST — an
    operator opt-in that intentionally permits an internal host, so the
    blocked-address check is relaxed for it (matching is_url_safe_for_webhook).
    Pinning to the validated addresses still applies."""
    try:
        host = (urlparse(url).hostname or '').lower()
    except Exception:
        return False
    allowlist = _intranet_host_allowlist()
    return bool(host and allowlist and allowlist.search(host))


def _http_post(url, pinned_ips=None, **kwargs):
    """The single outbound-POST seam for webhook delivery.

    The request connects only to ``pinned_ips``, the addresses validated for
    the URL host by resolve_webhook_target(); without them the URL is resolved
    and validated here, once. No second DNS lookup takes place, so a rebound
    hostname cannot retarget the request (#694). Allowlisted intranet hosts get
    the same pinning; only the private-address check is relaxed for them.
    Redirects are never followed. Tests patch this function.

    Every call is bounded: a caller that passes no timeout (or None) gets the
    delivery timeout, so a slow destination cannot hold a worker (#568). The
    whole attempt also has a total deadline, and only the first
    _RESPONSE_READ_LIMIT bytes of the response are read; ``resp.text`` holds
    that part (#752).
    """
    timeout = kwargs.pop('timeout', None)
    if timeout is None:
        timeout = _delivery_timeout()
    kwargs['allow_redirects'] = False
    if pinned_ips is None:
        problem, pinned_ips = resolve_webhook_target(url, allow_http=True)
        if problem and problem[0] == 'webhook_url_private_address':
            raise _WebhookSSRFError(f"URL resolves to a blocked address ({problem[1]['ip']})")
    host = _normalize_host(urlparse(url).hostname)
    session = ssrf_guarded_session(
        pins={host: list(pinned_ips)},
        allow_private=_host_is_allowlisted(url),
    )
    with _Deadline(_delivery_deadline()) as deadline:
        late = f'no response within the delivery deadline of {_delivery_deadline():g} seconds'
        try:
            resp = session.post(url, timeout=timeout, stream=True, **kwargs)
        except requests.RequestException as e:
            if deadline.expired:
                raise _WebhookDeadlineError(late) from e
            raise
        if deadline.expired:
            # Headers cut off by the deadline read as complete ones
            resp.close()
            raise _WebhookDeadlineError(late)
        try:
            resp._content = _read_limited(resp, deadline)
        finally:
            resp.close()
    return resp


def _read_limited(resp, deadline):
    """The first _RESPONSE_READ_LIMIT bytes of the body, or what arrived of
    them before the deadline. The status is known by then, so a body cut short
    leaves the attempt as it is."""
    body = bytearray()
    try:
        for chunk in resp.iter_content(chunk_size=1024):
            body += chunk
            if len(body) >= _RESPONSE_READ_LIMIT or deadline.expired:
                break
    except requests.RequestException:
        if not deadline.expired:
            raise
    return bytes(body[:_RESPONSE_READ_LIMIT])


def is_url_safe_for_webhook(url: str, allow_http: bool = False, language=None) -> tuple:
    """Validate a webhook URL.

    Returns ``(ok: bool, reason: str)``. ``ok`` is False when the URL
    points at a private/loopback/link-local IP (unless the
    ``WEBHOOK_INTRANET_HOST_ALLOWLIST`` regex matches the hostname), or
    uses an unsupported scheme. ``reason`` is in ``language``, else the
    interface language of the current request (#477).
    """
    problem = webhook_url_problem(url, allow_http)
    if problem is None:
        return True, ''
    from src.utils.localization import translate
    code, params = problem
    return False, translate(f'server.apiError.{code}', language, **params)


def webhook_url_problem(url: str, allow_http: bool = False):
    """The check behind is_url_safe_for_webhook: None for a safe URL, else
    (server.apiError code, placeholder values)."""
    return resolve_webhook_target(url, allow_http)[0]


def resolve_webhook_target(url: str, allow_http: bool = False):
    """Resolve the URL host once and validate every address it maps to.

    Returns ``(problem, addresses)``: ``problem`` is None for a safe URL, else
    (server.apiError code, placeholder values); ``addresses`` lists the
    validated IPs in resolution order, empty when there is a problem. Delivery
    connects to exactly these addresses (#694).
    """
    if not url:
        return ('url_required', {}), []
    try:
        parsed = urlparse(url)
    except Exception:
        return ('webhook_url_unparseable', {}), []

    scheme = (parsed.scheme or '').lower()
    if scheme not in ('http', 'https'):
        return ('webhook_url_bad_scheme', {}), []
    if scheme == 'http' and not allow_http:
        return ('webhook_url_http_not_allowed', {}), []

    host = parsed.hostname
    if not host:
        return ('webhook_url_missing_host', {}), []

    # Always resolve and inspect every address the hostname maps to,
    # THEN decide whether the allowlist permits a private/loopback IP.
    # Old behaviour returned early on an allowlist hostname match,
    # which (a) skipped DNS resolution entirely and (b) let a careless
    # regex like `^localhost` match `localhost.evil.com`. Now the
    # allowlist only relaxes the private-IP check; the resolution runs
    # unconditionally, and the allowlist is matched against the lower-
    # cased host so case quirks don't help an attacker.
    try:
        addrinfos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return ('webhook_dns_failed', {'host': host}), []

    allowlist = _intranet_host_allowlist()
    host_lower = host.lower()
    allowlist_matches = bool(allowlist and allowlist.search(host_lower))

    addresses = []
    for _af, _stype, _proto, _name, sockaddr in addrinfos:
        ip_str = sockaddr[0]
        try:
            ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_blocked_ip(ip_str) and not allowlist_matches:
            return ('webhook_url_private_address', {'ip': ip_str}), []
        if ip_str not in addresses:
            addresses.append(ip_str)

    return None, addresses


# ---- Signing & headers -----------------------------------------------------

def sign_payload(secret: str, body: bytes) -> str:
    """Compute the Speakr-Signature header value for ``body``."""
    mac = hmac.new(secret.encode('utf-8'), body, hashlib.sha256)
    return f'sha256={mac.hexdigest()}'


def sign_payload_v2(secret: str, t: int, body: bytes) -> str:
    """One v1= value of Speakr-Signature-V2: HMAC-SHA256 over "<t>." + body.

    The send time t is inside the signature, so a receiver can check
    freshness on every attempt while the body stays byte-identical.
    """
    mac = hmac.new(secret.encode('utf-8'), f'{t}.'.encode('utf-8') + body, hashlib.sha256)
    return mac.hexdigest()


def signature_v2_header(webhook, t: int, body: bytes) -> str:
    """t=<unix seconds>,v1=<new secret>[,v1=<previous secret during the rotation grace>]."""
    parts = [f't={t}', f'v1={sign_payload_v2(webhook.secret, t, body)}']
    previous = getattr(webhook, 'previous_secret', None)
    expires = getattr(webhook, 'previous_secret_expires_at', None)
    if isinstance(previous, str) and previous and isinstance(expires, datetime) and expires > datetime.utcnow():
        parts.append(f'v1={sign_payload_v2(previous, t, body)}')
    return ','.join(parts)


def _build_envelope(event_id: str, event_type: str, user_id: int, data: dict):
    now = datetime.utcnow().isoformat() + 'Z'
    return {
        'id': event_id,
        'type': event_type,
        'timestamp': now,
        'occurred_at': now,
        'user_id': user_id,
        'data': data or {},
    }


def serialize_envelope(envelope: dict) -> str:
    """Canonical JSON serialization for webhook payloads.

    Compact form (no whitespace after ``,`` or ``:``) so receivers
    debugging with tools like webhook.site can copy-paste the displayed
    body and compute a matching HMAC without canonicalisation pitfalls.
    The wire format is also what other webhook providers (Stripe,
    GitHub, Mux) use, which means common signature-verification
    libraries Just Work.

    All three webhook payload producers (emit_webhook_event,
    test_fire, replay_delivery) MUST go through this function so the
    bytes signed are always the bytes sent.
    """
    return json.dumps(envelope, separators=(',', ':'), ensure_ascii=False)


# ---- Public entry point: enqueue ------------------------------------------

def emit_webhook_event(user_id: int, event_type: str, data: dict, *, app=None) -> int:
    """Enqueue a webhook delivery for each subscribed endpoint.

    Returns the count of WebhookDelivery rows created (0 if no enabled
    webhooks are subscribed). Safe to call from request handlers; the
    actual HTTP POST happens off-request in the dispatcher loop.
    """
    if not _global_enabled():
        return 0
    if event_type not in WEBHOOK_EVENT_TYPES:
        logger.warning(f"emit_webhook_event called with unknown type {event_type!r}; dropping")
        return 0

    def _do_enqueue():
        return enqueue_event(db.session, user_id, event_type, data)

    if app is not None:
        with app.app_context():
            return _do_enqueue()
    return _do_enqueue()


def _with_updated_at(session, event_type, data, user_id=None):
    """data of a recording.* event carries the recording's updated_at (spec W4)."""
    data = dict(data or {})
    if event_type.startswith('recording.') and 'updated_at' not in data and data.get('recording_id'):
        from src.models import Recording
        rec = session.get(Recording, data['recording_id'])
        if rec is not None:
            data['updated_at'] = rec.updated_at_z()
    if event_type.startswith('recording.') and event_type != 'recording.deleted' and data.get('recording_id') \
            and 'external_refs' not in data:
        from src.models import RecordingExternalRef
        data['external_refs'] = [r.to_dict() for r in session.query(RecordingExternalRef).filter_by(
            recording_id=data['recording_id'], user_id=user_id).order_by(RecordingExternalRef.id)]
    return data


def _merge_pending_update(session, webhook_id, data):
    """Fold a recording.updated into a not-yet-attempted delivery for the same
    recording and fields (autosave bursts give one delivery). Returns True when
    merged."""
    candidates = (session.query(WebhookDelivery)
                  .filter_by(webhook_id=webhook_id, event_type='recording.updated',
                             status='pending', attempt_count=0)
                  .order_by(WebhookDelivery.id.desc()).limit(20).all())
    for delivery in candidates:
        try:
            envelope = json.loads(delivery.payload)
        except (TypeError, ValueError):
            continue
        old = envelope.get('data') or {}
        if (old.get('recording_id') == data.get('recording_id')
                and sorted(old.get('fields_changed') or []) == sorted(data.get('fields_changed') or [])):
            envelope['data'] = data
            delivery.payload = serialize_envelope(envelope)
            return True
    return False


# What recording.updated names that belongs to the owner alone: the owner's
# notes, flags, folder and references, and settings only the owner sees.
OWNER_ONLY_FIELDS = frozenset({
    'notes', 'is_inbox', 'is_highlighted', 'is_archived', 'folder_id', 'deletion_exempt',
    'prompt_variables', 'external_refs',
})


def _recipient_data(event_type, data):
    """data of a recording.* event for a recipient of the recording, or None
    when the event is the owner's alone, as a public link created or revoked
    is. Owner-only fields are left out of fields_changed."""
    if event_type.startswith('recording.share.'):
        return None
    if event_type != 'recording.updated' or 'fields_changed' not in data:
        return data
    return dict(data, fields_changed=[field for field in data['fields_changed'] if field not in OWNER_ONLY_FIELDS])


def _viewer_fields(data, viewer, tag_owners):
    """data with 'tags' in fields_changed also for a viewer whose personal
    tags changed, or None when nothing the viewer sees changed."""
    if 'fields_changed' not in data:
        return data
    fields = list(data['fields_changed'])
    if viewer in tag_owners and 'tags' not in fields:
        fields = sorted([*fields, 'tags'])
    return dict(data, fields_changed=fields) if fields else None


def _shared_targets(session, event_type, data):
    """(webhook, recipient id) for recipients of a shared recording whose
    webhook asks for shared recordings (spec W6)."""
    rid = data.get('recording_id') if isinstance(data, dict) else None
    if not event_type.startswith('recording.') or not rid:
        return []
    from src.models import Recording
    from src.services.recording_access import recipient_ids, sharing_enabled
    if not sharing_enabled():
        return []
    # Recipients' webhooks hear of a recording once it is completed (spec W6)
    recording = session.get(Recording, rid)
    if recording is None or recording.status != 'COMPLETED':
        return []
    recipients = recipient_ids(rid, session)
    if not recipients:
        return []
    hooks = (session.query(Webhook)
             .filter(Webhook.user_id.in_(recipients), Webhook.enabled.is_(True), Webhook.include_shared.is_(True))
             .all())
    return [(wh, wh.user_id) for wh in hooks if event_type in wh.event_list]


def enqueue_event(session, user_id, event_type, data, tag_owners=frozenset()):
    """Write one pending delivery per subscribed webhook through ``session``
    and commit it: the owner's webhooks, and recipients' webhooks that ask for
    shared recordings. Returns the number of deliveries written or merged.
    tag_owners: the users whose personal tags on the recording changed."""
    subscriptions = session.query(Webhook).filter_by(user_id=user_id, enabled=True).all()
    targets = [(w, user_id) for w in subscriptions if event_type in w.event_list]
    recipient_data = _recipient_data(event_type, data) if isinstance(data, dict) else None
    if recipient_data is not None:
        targets += _shared_targets(session, event_type, recipient_data)
    # Nothing is sent for an account that the LDAP directory check turned off
    from src.models import User
    off = {viewer for viewer in {v for _w, v in targets}
           if getattr(session.get(User, viewer), 'directory_disabled', False)}
    targets = [(w, viewer) for w, viewer in targets if viewer not in off]
    if not targets:
        return 0
    # Applies to every delivery of the event, the recipients' webhooks
    # included (#745). The receiver identifies the recording by recording_id.
    if isinstance(data, dict) and any(field in data for field in TITLE_FIELDS) and omit_titles():
        data = {key: value for key, value in data.items() if key not in TITLE_FIELDS}
        if recipient_data is not None:
            recipient_data = {key: value for key, value in recipient_data.items() if key not in TITLE_FIELDS}
    event_id = str(uuid.uuid4())
    first_attempt_at = datetime.utcnow()
    created = 0
    per_user = {}
    for wh, viewer in targets:
        if viewer not in per_user:
            if viewer == user_id:
                viewer_data = _with_updated_at(session, event_type, data, viewer)
            else:
                viewer_data = dict(_with_updated_at(session, event_type, recipient_data, viewer),
                                   owner_user_id=user_id)
            per_user[viewer] = _viewer_fields(viewer_data, viewer, tag_owners)
        if per_user[viewer] is None:
            continue
        if _deliver_one(session, wh, viewer, event_type, per_user[viewer], event_id, first_attempt_at):
            created += 1
    if created:
        session.commit()
    return created


def _deliver_one(session, wh, viewer, event_type, data, event_id, first_attempt_at):
    """Queue (or merge) one delivery; True when a delivery was written or merged."""
    if event_type == 'recording.updated' and _merge_pending_update(session, wh.id, data):
        return True
    envelope = _build_envelope(event_id, event_type, viewer, data)
    session.add(WebhookDelivery(
        webhook_id=wh.id,
        event_id=event_id,
        event_type=event_type,
        payload=serialize_envelope(envelope),
        status='pending',
        next_retry_at=first_attempt_at,
    ))
    return True


# ---- Dispatcher: one pass over due deliveries -----------------------------

def _post_delivery(delivery: WebhookDelivery, webhook: Webhook) -> tuple:
    """Run one HTTP attempt. Returns (response_status, body_preview, error).

    On network/timeout error, response_status is None and error is set.
    """
    body_bytes = (delivery.payload or '').encode('utf-8')

    # Re-validate the URL at SEND time, not just at create/update, and keep
    # the validated addresses: the POST connects to exactly those (no second,
    # independent DNS lookup), so a domain repointed at 127.0.0.1 /
    # 169.254.169.254 / an internal host after validation is never reached
    # (#694). This applies to allowlisted intranet hosts too. (The stored
    # response preview is readable back via the deliveries API, so an internal
    # target would otherwise be an exfiltration channel.) A transient DNS
    # failure is NOT treated as a block: no address is pinned, so the POST
    # fails as a normal, retryable network error.
    # English: the reason goes into the stored delivery log.
    problem, addresses = resolve_webhook_target(webhook.url, allow_http=bool(webhook.allow_http))
    if problem and problem[0] == 'webhook_url_private_address':
        from src.utils.localization import translate
        reason = translate(f'server.apiError.{problem[0]}', 'en', **problem[1])
        return None, None, f'blocked at delivery: {reason}'[:500]

    signature = sign_payload(webhook.secret, body_bytes)
    import time as _time
    sent_at = int(_time.time())
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': f'Speakr-Webhook/1.0',
        'Speakr-Signature': signature,
        'Speakr-Signature-V2': signature_v2_header(webhook, sent_at, body_bytes),
        'Speakr-Attempt': str((delivery.attempt_count or 0) + 1),
        'Speakr-Delivery-Id': delivery.event_id,
        'Speakr-Event': delivery.event_type,
        'Speakr-Timestamp': datetime.utcnow().isoformat() + 'Z',
    }
    # Delivery goes through _http_post, which connects only to the validated
    # addresses and then verifies the ACTUAL connected peer IP before any byte
    # of the request is sent.
    try:
        resp = _http_post(
            webhook.url,
            pinned_ips=addresses,
            data=body_bytes,
            headers=headers,
            timeout=_delivery_timeout(),
            allow_redirects=False,
        )
        preview = (resp.text or '')[:2000]
        return resp.status_code, preview, None
    except _WebhookSSRFError as e:
        return None, None, f'blocked at delivery: {e}'[:500]
    except requests.RequestException as e:
        # urllib3 may surface the connect-time abort wrapped as a ConnectionError.
        msg = str(e)
        if 'blocked address' in msg or 'peer address' in msg or 'unvalidated address' in msg:
            return None, None, f'blocked at delivery: {msg}'[:500]
        return None, None, msg[:500]


DIRECTORY_DISABLED_ERROR = 'refused: the account is turned off by the LDAP directory check'


def _account_directory_disabled(user_id) -> bool:
    """Whether the user is turned off by the LDAP directory check, with the
    same semantics as enqueue_event (User.directory_disabled)."""
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        return False
    from src.models import User
    return bool(getattr(db.session.get(User, user_id), 'directory_disabled', False))


def refuse_directory_disabled(delivery: WebhookDelivery, webhook: Webhook) -> bool:
    """End a delivery as refused when the account it is for is turned off by
    the LDAP directory check. Returns True when it did.

    Asked before every attempt and at a replay, like refuse_without_access:
    the directory check can turn an account off while a delivery waits. The
    webhook belongs to the account the event is for (owner of its own
    recording, recipient of a shared one); envelope user_id names the same
    account. The webhook stays enabled, so it works again after the account
    is turned on. The caller commits.
    """
    try:
        envelope = json.loads(delivery.payload)
    except (TypeError, ValueError):
        envelope = None
    user_ids = [webhook.user_id]
    if isinstance(envelope, dict):
        user_ids.append(envelope.get('user_id'))
    if not any(_account_directory_disabled(user_id) for user_id in user_ids):
        return False
    delivery.status = 'refused'
    delivery.next_retry_at = None
    delivery.error_message = DIRECTORY_DISABLED_ERROR
    return True


def refuse_without_access(delivery: WebhookDelivery, webhook: Webhook) -> bool:
    """End a delivery as refused when it names a recording of someone else
    that the webhook's user may no longer see. Returns True when it did.

    Asked before every attempt and at a replay: a share can end while a
    delivery waits or long after it was sent. The events of a recipient have
    data.owner_user_id; the events of the user's own recordings do not and are
    always sent, those of a deleted recording included. The caller commits.
    """
    from src.models import Recording, User
    from src.services.recording_access import VIEW, can
    try:
        data = json.loads(delivery.payload).get('data') or {}
        owner_id, recording_id = data.get('owner_user_id'), data.get('recording_id')
    except (TypeError, ValueError, AttributeError):
        return False
    if owner_id is None or recording_id is None:
        return False
    recording = db.session.get(Recording, recording_id)
    user = db.session.get(User, webhook.user_id)
    # Another owner: the id was given to a later recording
    if recording is not None and recording.user_id == owner_id and user is not None and can(user, recording, VIEW):
        return False
    delivery.status = 'refused'
    delivery.next_retry_at = None
    delivery.error_message = 'refused: the recording is no longer shared with the user of this webhook'
    return True


def _is_retryable_status(status_code) -> bool:
    if status_code is None:
        return True  # network error
    if 200 <= status_code < 300:
        return False
    if status_code in (408, 429):
        return True
    if 500 <= status_code < 600:
        return True
    # 3xx redirects (we disabled allow_redirects), 4xx others = permanent
    return False


def _apply_attempt_result(delivery: WebhookDelivery, status_code, body_preview, error):
    """Mutate the delivery row based on the HTTP outcome. Returns the
    new status string."""
    delivery.attempt_count = (delivery.attempt_count or 0) + 1
    delivery.response_status = status_code
    delivery.response_body_preview = body_preview
    delivery.error_message = error

    if status_code is not None and 200 <= status_code < 300:
        delivery.status = 'success'
        delivery.delivered_at = datetime.utcnow()
        delivery.next_retry_at = None
        return 'success'

    if not _is_retryable_status(status_code) or delivery.attempt_count >= _max_attempts():
        delivery.status = 'permanent_failure'
        delivery.next_retry_at = None
        return 'permanent_failure'

    delivery.status = 'failed'
    delay = _delay_for_attempt(delivery.attempt_count + 1)
    delivery.next_retry_at = datetime.utcnow() + timedelta(seconds=delay)
    return 'failed'


def _due_deliveries(now: datetime, limit: int = 100):
    """Find deliveries that should be attempted now: pending OR failed
    with elapsed next_retry_at."""
    return (
        WebhookDelivery.query
        .filter(
            WebhookDelivery.status.in_(('pending', 'failed')),
            (WebhookDelivery.next_retry_at == None) | (WebhookDelivery.next_retry_at <= now),  # noqa: E711
        )
        .order_by(WebhookDelivery.created_at.asc())
        .limit(limit)
        .all()
    )


def run_dispatcher_pass(app=None, limit: int = 100) -> dict:
    """Run one sweep of the dispatcher. Returns a counters dict.

    Safe to call from tests; for production use, the background thread
    started in startup.py invokes this on a fixed interval.
    """
    if not _global_enabled():
        return {'attempted': 0, 'success': 0, 'failed': 0, 'permanent_failure': 0}

    def _run_one():
        now = datetime.utcnow()
        due = _due_deliveries(now, limit=limit)
        attempted = 0
        outcomes = {'success': 0, 'failed': 0, 'permanent_failure': 0}
        autopause_thresh = _autopause_failures()
        trial_interval_s = _trial_interval_seconds()
        # Track which auto-paused webhooks have already been trialed
        # this pass so we attempt at most one delivery per webhook per
        # interval (the rest of their queue waits for the trial result).
        trialed_this_pass = set()
        for delivery in due:
            webhook = delivery.webhook
            if webhook is None:
                delivery.status = 'permanent_failure'
                delivery.next_retry_at = None
                continue
            if refuse_without_access(delivery, webhook):
                continue  # neither an attempt nor a failure of the endpoint
            if refuse_directory_disabled(delivery, webhook):
                continue  # no POST while the account is turned off by the directory
            if not webhook.enabled:
                if not webhook.auto_paused:
                    # User explicitly disabled; abandon queued rows.
                    delivery.status = 'permanent_failure'
                    delivery.next_retry_at = None
                    continue
                # Auto-paused webhook. Try at most ONE delivery per
                # pass as a trial. Subsequent queued deliveries for the
                # same webhook are pushed past the trial interval so
                # we recheck them after the next trial window.
                if trial_interval_s == 0:
                    # Trials are switched off: the webhook stays paused
                    # until its owner enables it, and the delivery is
                    # looked at again later so that it does not fill
                    # every batch.
                    delivery.next_retry_at = now + timedelta(seconds=PAUSED_RECHECK_SECONDS)
                    delivery.status = 'failed'
                    continue
                if webhook.id in trialed_this_pass:
                    delivery.next_retry_at = now + timedelta(seconds=trial_interval_s)
                    delivery.status = 'failed'
                    continue
                trialed_this_pass.add(webhook.id)
            status_code, body_preview, error = _post_delivery(delivery, webhook)
            outcome = _apply_attempt_result(delivery, status_code, body_preview, error)
            attempted += 1
            outcomes[outcome] = outcomes.get(outcome, 0) + 1

            # Update the parent webhook's health counters.
            webhook.last_delivery_at = datetime.utcnow()
            if outcome == 'success':
                # Successful delivery resets failure counter AND
                # unpauses an auto-paused webhook so its remaining
                # queue can flush on subsequent passes.
                webhook.consecutive_failures = 0
                if webhook.auto_paused:
                    webhook.enabled = True
                    webhook.auto_paused = False
            else:
                if outcome == 'permanent_failure':
                    webhook.consecutive_failures = (webhook.consecutive_failures or 0) + 1
                    if webhook.consecutive_failures >= autopause_thresh and not webhook.auto_paused:
                        # First time crossing the threshold: pause and
                        # schedule the next trial 1h out (configurable
                        # via WEBHOOK_TRIAL_INTERVAL_SECONDS).
                        webhook.enabled = False
                        webhook.auto_paused = True
                        delivery.status = 'failed'
                        delivery.next_retry_at = now + timedelta(seconds=trial_interval_s)
                elif webhook.auto_paused:
                    # Failed trial of an already-paused webhook: push
                    # next trial forward by the interval.
                    delivery.next_retry_at = now + timedelta(seconds=trial_interval_s)

        # Also without an attempt: an abandoned or postponed delivery is
        # stored, or it would be read again on every pass.
        if due:
            db.session.commit()
        return {'attempted': attempted, **outcomes}

    if app is not None:
        with app.app_context():
            return _run_one()
    return _run_one()


# ---- Pruning of delivery records -------------------------------------------

def prune_deliveries(now=None, batch_size: int = 1000) -> int:
    """Remove delivery records older than webhook_delivery_retention_days.

    A delivery record holds the payload that was sent (recording id, title,
    original filename, error text) and the start of the receiver's answer.
    Records are removed by age whatever their state: a delivery succeeds or
    fails for good within about an hour, and one still waiting after the
    retention period belongs to a paused endpoint. With the setting at 0
    nothing is removed. Deleted in batches so that a first run over a large
    table does not hold a long write lock. Returns the number removed.
    """
    days = delivery_retention_days()
    if days <= 0:
        return 0
    horizon = (now or datetime.utcnow()) - timedelta(days=days)
    removed = 0
    while True:
        ids = [row_id for (row_id,) in db.session.query(WebhookDelivery.id)
               .filter(WebhookDelivery.created_at < horizon)
               .order_by(WebhookDelivery.id).limit(batch_size)]
        if not ids:
            break
        removed += (WebhookDelivery.query.filter(WebhookDelivery.id.in_(ids))
                    .delete(synchronize_session=False))
        db.session.commit()
        if len(ids) < batch_size:
            break
    return removed


# ---- Background dispatcher thread -----------------------------------------

_dispatcher_thread_started = False
_dispatcher_thread_lock = threading.Lock()


def _recover_stuck_pending_deliveries(app, stale_after_seconds: int = 300):
    """On dispatcher startup, reset deliveries that look orphaned.

    If the dispatcher died between fetching a delivery and committing
    its outcome, the row stays ``status='pending'`` with attempts > 0
    and ``next_retry_at`` either None or in the past. Without
    intervention the next dispatcher pass would already pick those up
    (status='pending' qualifies), but the ``created_at`` ordering means
    if the worker died on a specific row mid-update, the stale
    in-memory state can leave the row neither picked up nor cleaned.
    Scan once at startup and forcibly schedule them for immediate retry.
    """
    with app.app_context():
        try:
            cutoff = datetime.utcnow() - timedelta(seconds=stale_after_seconds)
            stuck = WebhookDelivery.query.filter(
                WebhookDelivery.status == 'pending',
                WebhookDelivery.attempt_count > 0,
                WebhookDelivery.created_at < cutoff,
            ).all()
            if not stuck:
                return 0
            now = datetime.utcnow()
            for d in stuck:
                d.next_retry_at = now
            db.session.commit()
            app.logger.info(
                f"Webhook dispatcher: reset {len(stuck)} stuck pending deliveries at startup"
            )
            return len(stuck)
        except Exception as e:
            app.logger.warning(f"Webhook stuck-delivery recovery failed: {e}", exc_info=True)
            return 0


def start_dispatcher_thread(app):
    """Spawn the daemon dispatcher thread (idempotent)."""
    global _dispatcher_thread_started
    with _dispatcher_thread_lock:
        if _dispatcher_thread_started:
            return

        # Recover any deliveries left in a half-processed pending state
        # by a previous dispatcher that died mid-pass.
        _recover_stuck_pending_deliveries(app)

        interval = _dispatcher_interval()

        def _loop():
            app.logger.info(f"Webhook dispatcher started (interval={interval}s)")
            while True:
                try:
                    time.sleep(interval)
                    if not _global_enabled():
                        continue
                    counters = run_dispatcher_pass(app=app)
                    if counters.get('attempted'):
                        app.logger.info(
                            f"Webhook dispatcher pass: attempted={counters['attempted']} "
                            f"success={counters.get('success', 0)} "
                            f"failed={counters.get('failed', 0)} "
                            f"permanent_failure={counters.get('permanent_failure', 0)}"
                        )
                except Exception as e:
                    app.logger.error(f"Webhook dispatcher error: {e}", exc_info=True)
                    time.sleep(min(60, interval * 2))

        t = threading.Thread(target=_loop, daemon=True, name="WebhookDispatcher")
        t.start()
        _dispatcher_thread_started = True
        app.logger.info("✅ Webhook dispatcher thread initialized")


def emit_recording_created(recording):
    """recording.created, from every path that creates a recording (#412 audit P11).

    Upload, upload join, API v1 and integration uploads, the share target, the
    watch folder, merges and recording-session finalize all call this, so a
    subscriber hears about every new recording. Best-effort: never raises.
    """
    try:
        emit_webhook_event(
            user_id=recording.user_id,
            event_type='recording.created',
            data={
                'recording_id': recording.id,
                'title': recording.title,
                'file_size': recording.file_size,
                'original_filename': recording.original_filename,
            },
        )
    except Exception as e:
        logger.warning(f"Webhook emit (recording.created) failed for {getattr(recording, 'id', None)}: {e}")


def emit_summary_result(recording, ok, error=None):
    """recording.summary.completed / .failed from the summary step itself (#412 audit P12).

    The job queue used to infer these from the job type: the first summary of
    an upload (run inside the transcription job) never fired, a summary that
    failed inside its job fired "completed", and "failed" never fired.
    A failed summary step raises SummaryStepFailed and does not call this
    (#583): the job queue sends "failed" once the failure is final, and the
    auto-summary inside transcription calls this itself.
    Best-effort: never raises.
    """
    try:
        if ok:
            data = {
                'recording_id': recording.id,
                'title': recording.title,
                'language': recording.transcription_language,
                'audio_duration_seconds': recording.audio_duration_seconds,
                'transcription_duration_seconds': recording.transcription_duration_seconds,
                'summarization_duration_seconds': recording.summarization_duration_seconds,
            }
            emit_webhook_event(user_id=recording.user_id, event_type='recording.summary.completed',
                               data={k: v for k, v in data.items() if v is not None})
        else:
            emit_webhook_event(user_id=recording.user_id, event_type='recording.summary.failed',
                               data={'recording_id': recording.id, 'title': recording.title,
                                     'error': (error or '')[:500]})
    except Exception as e:
        logger.warning(f"Webhook emit (summary result) failed for {getattr(recording, 'id', None)}: {e}")
