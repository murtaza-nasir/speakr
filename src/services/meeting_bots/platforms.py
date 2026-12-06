"""Meeting links: which platform a link belongs to, and nothing else is accepted.

A meeting link is passed to the meeting-bot service, which opens it in a
browser on the server side. A link to any other host would make that service
fetch an address of the user's choice (server-side request forgery), so the
host must be one of the known platform hosts below, matched exactly or as a
subdomain of a platform domain. No IP address, port, user name, other scheme
or unusual character is accepted. The link itself can hold a passcode: it is
never logged or returned, and a refusal names only its reason.
"""

import re
from urllib.parse import urlsplit

PLATFORMS = ('teams', 'zoom', 'google_meet', 'webex')

# Hosts accepted as they are.
_EXACT_HOSTS = {
    'meet.google.com': 'google_meet',
    'teams.microsoft.com': 'teams',
    'teams.live.com': 'teams',
    'teams.cloud.microsoft': 'teams',
    'gov.teams.microsoft.us': 'teams',
    'dod.teams.microsoft.us': 'teams',
}
# Domains whose subdomains are accepted too (us02web.zoom.us, acme.webex.com).
_DOMAINS = {
    'zoom.us': 'zoom',
    'zoom.com': 'zoom',
    'webex.com': 'webex',
}

MAX_URL_LENGTH = 2048
_HOST_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z')
# Printable ASCII without spaces, quotes, angle brackets or backslashes.
_SAFE_URL = re.compile(r'[!#-&(-;=?-\[\]-~]+\Z')


class MeetingUrlError(ValueError):
    """A link that is refused; code is the api_error code: invalid_url or unsupported_host."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _platform_of_host(host):
    if host in _EXACT_HOSTS:
        return _EXACT_HOSTS[host]
    for domain, platform in _DOMAINS.items():
        if host == domain or host.endswith('.' + domain):
            return platform
    return None


def detect_platform(url):
    """The platform of a meeting link: teams, zoom, google_meet or webex.

    Raises MeetingUrlError('invalid_url') for anything that is not a plain
    https link with a usable path, and MeetingUrlError('unsupported_host')
    for a link to any host that is not a known platform host.
    """
    if not isinstance(url, str):
        raise MeetingUrlError('invalid_url')
    url = url.strip()
    if not url or len(url) > MAX_URL_LENGTH or not _SAFE_URL.match(url):
        raise MeetingUrlError('invalid_url')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise MeetingUrlError('invalid_url')
    if parts.scheme.lower() != 'https' or not parts.netloc:
        raise MeetingUrlError('invalid_url')
    if parts.username is not None or parts.password is not None or '@' in parts.netloc:
        raise MeetingUrlError('invalid_url')
    if port not in (None, 443):
        raise MeetingUrlError('unsupported_host')
    host = (parts.hostname or '').lower()
    labels = host.split('.')
    if len(labels) < 2 or not all(_HOST_LABEL.match(label) for label in labels):
        # An IP address passes the label rule only for IPv4; it has no
        # platform below either way. A trailing dot or an empty label fails here.
        raise MeetingUrlError('unsupported_host' if host else 'invalid_url')
    platform = _platform_of_host(host)
    if platform is None:
        raise MeetingUrlError('unsupported_host')
    if not _has_meeting_path(platform, parts):
        raise MeetingUrlError('invalid_url')
    return platform


def _has_meeting_path(platform, parts):
    """Whether the path can name a meeting on that platform at all."""
    path = parts.path or ''
    if platform == 'zoom':
        return bool(re.search(r'\d{9,}', path))
    if platform == 'google_meet':
        return bool(re.fullmatch(r'/(?:meet/)?[a-z]{3,4}-[a-z]{4}-[a-z]{3,4}/?', path, re.IGNORECASE)
                    or re.fullmatch(r'/lookup/[A-Za-z0-9_-]+/?', path))
    if platform == 'teams':
        return path.startswith(('/l/meetup-join/', '/meet/', '/v2/', '/dl/launcher/', '/_#/l/meetup-join/'))
    if platform == 'webex':
        return path.startswith('/meet/') or path.endswith('/j.php') or '/wbxmjs/' in path
    return False
