"""OpenAI-compatible gateways that Speakr tells apart by their address.

A gateway serves the models of many providers behind one base URL. Its models
listing can hold models of every kind, and it can report the charge of a
request in the `usage` of the answer.
"""

from urllib.parse import urlsplit

TRUSTEDROUTER_DOMAIN = 'trustedrouter.com'


def has_domain(base_url, domain):
    """True when the host of `base_url` is `domain` or a subdomain of it."""
    try:
        host = (urlsplit(base_url or '').hostname or '').lower()
    except ValueError:
        return False
    return host == domain or host.endswith('.' + domain)


def is_trustedrouter(base_url):
    return has_domain(base_url, TRUSTEDROUTER_DOMAIN)


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def reported_cost(usage):
    """The charge in USD that `usage` reports, or None when it has none.

    OpenRouter reports `cost` in USD. TrustedRouter reports whole microdollars
    in `total_cost_microdollars` and `cost_microdollars`. `usage` is the object
    of the SDK or a plain dict.
    """
    def field(name):
        return _number(usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None))

    cost = field('cost')
    if cost is not None:
        return cost
    for name in ('total_cost_microdollars', 'cost_microdollars'):
        microdollars = field(name)
        if microdollars is not None:
            return microdollars / 1_000_000
    return None
