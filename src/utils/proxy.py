"""Which peers may set X-Forwarded-* headers (#498, #501).

ProxyFix trusts TRUSTED_PROXY_HOPS forwarded headers from whoever connects.
With no reverse proxy in front of Speakr, that is the client itself, which can
then choose its own address for rate limits and the scheme and host the app
sees. The headers are therefore read only when the TCP peer is one of
TRUSTED_PROXIES (comma-separated addresses or CIDR ranges). When it is unset,
that is any address of a private network, where a proxy on the same host, in
the same Docker network or on the same LAN connects from. A proxy with a
public address has to be listed. A client on the private network can still
set the headers then; only a list excludes it.
"""

import ipaddress
import logging
import os

from werkzeug.middleware.proxy_fix import ProxyFix

logger = logging.getLogger(__name__)


# The peers trusted while TRUSTED_PROXIES is unset: loopback, private and
# link-local ranges, and 100.64.0.0/10 (carrier-grade NAT, used by Tailscale).
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    '127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '100.64.0.0/10',
    '::1/128', 'fc00::/7', 'fe80::/10'))

_warned_public_peer = False


def _warn_public_peer(peer):
    """Once per process: a public address sent the headers and was not believed."""
    global _warned_public_peer
    if _warned_public_peer:
        return
    _warned_public_peer = True
    logger.warning("X-Forwarded-* headers from %s were ignored: it is a public address and TRUSTED_PROXIES "
                   "is unset. If it is your reverse proxy, add it to TRUSTED_PROXIES.", peer)


def parse_trusted_proxies(raw):
    """Networks from a comma-separated list; invalid entries are logged and skipped."""
    networks = []
    for item in (raw or '').split(','):
        item = item.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("TRUSTED_PROXIES: ignoring %r, which is not an IP address or CIDR range", item)
    return networks


def _peer_is_trusted(peer, networks):
    try:
        address = ipaddress.ip_address((peer or '').split('%', 1)[0])
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    return any(address in network for network in networks)


class TrustedProxyMiddleware:
    """ProxyFix for trusted peers only: the listed ones, or those of a
    private network when no list is set.

    The environment is read on each request so that tests can change it.
    """

    def __init__(self, wsgi_app):
        self.app = wsgi_app
        self._cache = {}

    def _proxy_fix(self, hops):
        fixer = self._cache.get(hops)
        if fixer is None:
            fixer = ProxyFix(self.app, x_for=hops, x_proto=hops, x_host=hops, x_prefix=hops)
            self._cache[hops] = fixer
        return fixer

    def _networks(self, raw):
        key = ('networks', raw)
        if key not in self._cache:
            self._cache[key] = parse_trusted_proxies(raw)
        return self._cache[key]

    def __call__(self, environ, start_response):
        try:
            hops = int(os.environ.get('TRUSTED_PROXY_HOPS', '1'))
        except ValueError:
            hops = 1
        if hops <= 0:
            return self.app(environ, start_response)
        raw = os.environ.get('TRUSTED_PROXIES', '').strip()
        peer = environ.get('REMOTE_ADDR')
        if raw:
            trusted = _peer_is_trusted(peer, self._networks(raw))
        else:
            # No address: the server listens on a Unix socket, so the peer is local
            trusted = not peer or _peer_is_trusted(peer, PRIVATE_NETWORKS)
            if not trusted and environ.get('HTTP_X_FORWARDED_FOR'):
                _warn_public_peer(peer)
        if not trusted:
            return self.app(environ, start_response)
        return self._proxy_fix(hops)(environ, start_response)


def log_proxy_trust():
    """One startup line saying whose forwarded headers are trusted."""
    try:
        hops = int(os.environ.get('TRUSTED_PROXY_HOPS', '1'))
    except ValueError:
        logger.warning("TRUSTED_PROXY_HOPS is not a number; using 1")
        hops = 1
    if hops > 0 and not os.environ.get('TRUSTED_PROXIES', '').strip():
        logger.warning(
            "X-Forwarded-For/-Proto/-Host are trusted from every private network address "
            "(TRUSTED_PROXY_HOPS=%d, TRUSTED_PROXIES unset). Behind a reverse proxy, set TRUSTED_PROXIES "
            "to its address or network; with no proxy in front of Speakr, set TRUSTED_PROXY_HOPS=0.", hops)
