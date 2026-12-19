"""A fake meeting-bot service for the tests: recorded answers, no network.

FakeSession stands in for the requests.Session of an adapter. Routes are
(method, path) -> answer, where the path is the part after the API address
(or a whole URL for a download link), and an answer is a dict or list (JSON),
bytes (a file), or a FakeResponse. Every call is kept in .calls.
"""

import base64
import copy
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'meeting_bots')
API_URL = 'http://bots.test:8000'
API_KEY = 'test-api-key'
SECRET = base64.b64encode(b'attendee-test-secret').decode('ascii')


def recorded(provider):
    with open(os.path.join(FIXTURES, f'{provider}.json'), encoding='utf-8') as fh:
        return json.load(fh)


def stub_download_dns(monkeypatch):
    """Stand in for DNS in download URL validation: recorded download hosts
    resolve to a public address, the private targets under test to theirs.
    A test needing another answer patches _resolved_addresses again."""
    from src.services.meeting_bots import base as bot_base
    by_host = {
        '127.0.0.1': ['127.0.0.1'],
        '::1': ['::1'],
        'localhost': ['127.0.0.1'],
        '169.254.169.254': ['169.254.169.254'],
        'internal.test': ['10.0.0.5'],
    }

    def resolve(host):
        return list(by_host.get(host, ['93.184.216.34']))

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

    def request(self, method, url, json=None, params=None, headers=None, timeout=None, allow_redirects=True):
        self.calls.append({'method': method, 'url': url, 'json': json, 'params': params, 'headers': headers,
                           'allow_redirects': allow_redirects})
        return self._answer(method, url)

    def get(self, url, headers=None, stream=False, timeout=None, allow_redirects=True):
        self.calls.append({'method': 'GET', 'url': url, 'json': None, 'params': None, 'headers': headers,
                           'allow_redirects': allow_redirects})
        return self._answer('GET', url)


def fresh_attendee_webhook(payload, *, created_at=None, delivery_id=None):
    """A copy of a recorded Attendee webhook, ready to sign and post: a fresh
    event time (now, or the given ISO text) and its own delivery id unless
    one is given, so each post is a new, fresh delivery as Attendee sends."""
    fresh = copy.deepcopy(payload)
    data = fresh.get('data') if isinstance(fresh.get('data'), dict) else {}
    fresh['data'] = data
    data['created_at'] = created_at or datetime.now(timezone.utc).isoformat()
    fresh['idempotency_key'] = delivery_id or str(uuid.uuid4())
    return fresh


def attendee_signature(payload, secret=SECRET):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return base64.b64encode(hmac.new(base64.b64decode(secret), canonical, hashlib.sha256).digest()).decode('ascii')


def vexa_headers(body, secret=SECRET, timestamp=None):
    ts = str(int(timestamp if timestamp is not None else time.time()))
    if isinstance(body, str):
        body = body.encode('utf-8')
    mac = hmac.new(secret.encode('utf-8'), ts.encode('ascii') + b'.' + body, hashlib.sha256).hexdigest()
    return {'X-Webhook-Signature': f'sha256={mac}', 'X-Webhook-Timestamp': ts}
