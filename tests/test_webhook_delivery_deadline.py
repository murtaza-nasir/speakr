"""One webhook delivery attempt has a total deadline and reads a bounded body (#752).

WEBHOOK_DELIVERY_TIMEOUT_SECONDS bounds each socket operation, so a receiver
that sent a byte now and then kept the attempt, and the dispatcher, busy for
as long as it liked; and the whole response body was read before 2,000
characters of it were stored. Now WEBHOOK_DELIVERY_DEADLINE_SECONDS bounds the
attempt, and at most 8,192 bytes of the body are read.
"""

import os
import socket
import sys
import threading
import time
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app  # noqa: E402
from src.services import webhook_dispatch as wd  # noqa: E402


class _RawReceiver:
    """A loopback TCP receiver that answers each connection with `respond(conn)`."""

    def __init__(self, respond):
        self.sent = []
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self.stop = threading.Event()

        def serve():
            while not self.stop.is_set():
                try:
                    conn, _ = self.server.accept()
                except OSError:
                    return
                threading.Thread(target=self._handle, args=(conn, respond), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()

    def _handle(self, conn, respond):
        try:
            conn.settimeout(10)
            data = b''
            while b'\r\n\r\n' not in data:
                data += conn.recv(4096)
            respond(conn, self)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.server.close()


def _drip(header=b'', step=b'x', interval=0.1, count=200):
    def respond(conn, receiver):
        conn.sendall(header)
        for _ in range(count):
            if receiver.stop.is_set():
                return
            conn.sendall(step)
            receiver.sent.append(len(step))
            time.sleep(interval)
    return respond


def _big(size):
    def respond(conn, receiver):
        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n'
                     + f'Content-Length: {size}\r\n\r\n'.encode())
        chunk = b'y' * 65536
        sent = 0
        while sent < size:
            conn.sendall(chunk)
            sent += len(chunk)
            receiver.sent.append(len(chunk))
    return respond


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv('WEBHOOK_INTRANET_HOST_ALLOWLIST', r'^slow\.test$')
    monkeypatch.setenv('WEBHOOK_DELIVERY_TIMEOUT_SECONDS', '0.5')
    monkeypatch.setenv('WEBHOOK_DELIVERY_DEADLINE_SECONDS', '1')


def _post(port):
    return wd._http_post(f'http://slow.test:{port}/hook', pinned_ips=['127.0.0.1'], data=b'{}')


def test_headers_sent_a_byte_at_a_time_end_at_the_deadline(env):
    receiver = _RawReceiver(_drip(header=b'HTTP/1.1 200 OK\r\n', step=b'X-A: b\r\n'))
    try:
        started = time.monotonic()
        with pytest.raises(wd._WebhookDeadlineError, match='deadline'):
            _post(receiver.port)
        assert time.monotonic() - started < 3
    finally:
        receiver.close()


def test_a_dripping_body_ends_at_the_deadline_with_the_status_kept(env):
    header = b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 100000\r\n\r\n'
    receiver = _RawReceiver(_drip(header=header, step=b'z' * 24))
    try:
        started = time.monotonic()
        resp = _post(receiver.port)
        elapsed = time.monotonic() - started
        assert resp.status_code == 200
        # What arrived of the body before the deadline, if a whole read did
        assert len(resp.text) < 1000 and set(resp.text) <= {'z'}
        assert elapsed < 3
    finally:
        receiver.close()


def test_a_large_body_is_read_only_up_to_the_limit(env, monkeypatch):
    monkeypatch.setenv('WEBHOOK_DELIVERY_DEADLINE_SECONDS', '10')
    size = 8 * 1024 * 1024
    receiver = _RawReceiver(_big(size))
    try:
        resp = _post(receiver.port)
        assert resp.status_code == 200
        assert len(resp.content) == wd._RESPONSE_READ_LIMIT
        time.sleep(0.2)
        # The receiver could not write most of the body: nobody read it.
        assert sum(receiver.sent) < size
    finally:
        receiver.close()


def test_the_delivery_stores_a_preview_and_fails_at_the_deadline(env, monkeypatch):
    monkeypatch.setattr(wd, 'resolve_webhook_target', lambda url, allow_http=False: (None, ['127.0.0.1']))
    big = _RawReceiver(_big(1024 * 1024))
    slow = _RawReceiver(_drip(header=b'HTTP/1.1 200 OK\r\n', step=b'X-A: b\r\n'))
    delivery = MagicMock(payload='{}', event_id='e', event_type='recording.completed', attempt_count=0)

    def webhook(port):
        return MagicMock(url=f'http://slow.test:{port}/hook', allow_http=True, secret='s', previous_secret=None)

    try:
        with app.app_context():
            status, preview, error = wd._post_delivery(delivery, webhook(big.port))
            assert (status, len(preview), error) == (200, 2000, None)
            started = time.monotonic()
            status, preview, error = wd._post_delivery(delivery, webhook(slow.port))
            assert status is None and 'deadline' in error
            assert time.monotonic() - started < 3
            assert wd._is_retryable_status(status)
    finally:
        big.close()
        slow.close()
