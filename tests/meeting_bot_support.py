"""A fake meeting-bot service for the tests: recorded answers, no network.

FakeSession stands in for the requests.Session of an adapter. Routes are
(method, path) -> answer, where the path is the part after the API address
(or a whole URL for a download link), and an answer is a dict or list (JSON),
bytes (a file), or a FakeResponse. Every call is kept in .calls.
"""

import base64
import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlsplit

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'meeting_bots')
API_URL = 'http://bots.test:8000'
API_KEY = 'test-api-key'
SECRET = base64.b64encode(b'attendee-test-secret').decode('ascii')


def recorded(provider):
    with open(os.path.join(FIXTURES, f'{provider}.json'), encoding='utf-8') as fh:
        return json.load(fh)


# What the names of the tests resolve to (stub_download_dns). Any other name
# resolves to a public address.
RESOLVES_TO = {
    '127.0.0.1': ['127.0.0.1'],
    '::1': ['::1'],
    'localhost': ['127.0.0.1'],
    'minio': ['172.18.0.3'],
    'vexa-lite-storage': ['172.19.0.4'],
    'internal.test': ['10.0.0.5'],
    'metadata-by-name.test': ['169.254.169.254'],
    'two-answers.test': ['93.184.216.34', 'fd00:ec2::254'],
}


def stub_download_dns(monkeypatch):
    """Stand in for DNS in download URL validation, with no network: an
    address literal resolves to itself, the names of RESOLVES_TO to their
    addresses, 'unresolvable.test' fails, any other name to a public address.
    A test needing another answer patches _resolved_addresses again."""
    import ipaddress

    from src.services.meeting_bots import base as bot_base

    def resolve(host):
        if host == 'unresolvable.test':
            raise OSError('name does not resolve')
        if host in RESOLVES_TO:
            return list(RESOLVES_TO[host])
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            return ['93.184.216.34']

    monkeypatch.setattr(bot_base, '_resolved_addresses', resolve)


class FakeResponse:
    def __init__(self, status_code=200, body=None, headers=None):
        self.status_code = status_code
        if isinstance(body, (dict, list)):
            self.content = json.dumps(body).encode('utf-8')
        elif isinstance(body, str):
            self.content = body.encode('utf-8')
        else:
            self.content = body or b''
        self.headers = dict(headers or {})
        if isinstance(body, (bytes, bytearray)) and 'Content-Length' not in self.headers:
            self.headers['Content-Length'] = str(len(self.content))

    def json(self):
        return json.loads(self.content.decode('utf-8'))

    def iter_content(self, chunk_size=1):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def _answer(self, method, url):
        parts = urlsplit(url)
        path = parts.path
        keys = [(method, url), (method, path + ('?' + parts.query if parts.query else '')), (method, path)]
        for key in keys:
            if key in self.routes:
                answer = self.routes[key]
                if callable(answer):
                    answer = answer()
                if isinstance(answer, FakeResponse):
                    return answer
                return FakeResponse(200, answer)
        return FakeResponse(404, {'error': 'not found'})

    def request(self, method, url, json=None, params=None, headers=None, timeout=None, allow_redirects=True,
                auth=None):
        self.calls.append({'method': method, 'url': url, 'json': json, 'params': params, 'headers': headers,
                           'allow_redirects': allow_redirects, 'auth': auth})
        return self._answer(method, url)

    def get(self, url, headers=None, stream=False, timeout=None, allow_redirects=True, auth=None):
        self.calls.append({'method': 'GET', 'url': url, 'json': None, 'params': None, 'headers': headers,
                           'allow_redirects': allow_redirects, 'auth': auth})
        return self._answer('GET', url)


def attendee_signature(payload, secret=SECRET):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.b64encode(hmac.new(base64.b64decode(secret), canonical, hashlib.sha256).digest()).decode('ascii')


def vexa_headers(body, secret=SECRET, timestamp=None):
    ts = str(int(timestamp if timestamp is not None else time.time()))
    if isinstance(body, str):
        body = body.encode('utf-8')
    mac = hmac.new(secret.encode('utf-8'), ts.encode('ascii') + b'.' + body, hashlib.sha256).hexdigest()
    return {'X-Webhook-Signature': f'sha256={mac}', 'X-Webhook-Timestamp': ts}
