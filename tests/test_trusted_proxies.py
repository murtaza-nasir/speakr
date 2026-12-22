"""TRUSTED_PROXIES limits X-Forwarded-* to listed peers (#498, #501).

Unset, the headers are read from peers of a private network only.
"""

import os
import sys
from unittest.mock import patch

import pytest
from flask import Flask, jsonify, request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.proxy import TrustedProxyMiddleware, parse_trusted_proxies

FORGED = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https",
          "X-Forwarded-Host": "attacker.example"}


def _probe(peer, env):
    probe = Flask("probe")

    @probe.route("/")
    def seen():
        return jsonify(addr=request.remote_addr, secure=request.is_secure, host=request.host)

    probe.wsgi_app = TrustedProxyMiddleware(probe.wsgi_app)
    with patch.dict(os.environ, env, clear=False):
        for key in ("TRUSTED_PROXIES", "TRUSTED_PROXY_HOPS"):
            if key not in env:
                os.environ.pop(key, None)
        return probe.test_client().get("/", headers=FORGED,
                                       environ_overrides={"REMOTE_ADDR": peer}).get_json()


PRIVATE_PEERS = ("127.0.0.1", "10.1.2.3", "172.18.0.3", "192.168.1.9", "100.64.0.7", "169.254.1.1", "::1",
                 "fd00::3", "fe80::1%eth0", "::ffff:172.18.0.3", "")
PUBLIC_PEERS = ("93.184.216.34", "172.32.0.1", "100.128.0.1", "2a00:1450::1", "::ffff:93.184.216.34", "nonsense")


@pytest.mark.parametrize('peer', PRIVATE_PEERS)
def test_unset_list_trusts_a_private_peer(peer):
    seen = _probe(peer, {})
    assert seen == {"addr": "203.0.113.7", "secure": True, "host": "attacker.example"}


@pytest.mark.parametrize('peer', PUBLIC_PEERS)
def test_unset_list_does_not_trust_a_public_peer(peer, caplog, monkeypatch):
    import src.utils.proxy as proxy
    monkeypatch.setattr(proxy, '_warned_public_peer', False)
    for _ in range(2):
        seen = _probe(peer, {})
        assert seen == {"addr": peer, "secure": False, "host": "localhost"}
    assert [r.getMessage() for r in caplog.records].count(
        next(r.getMessage() for r in caplog.records if 'TRUSTED_PROXIES' in r.getMessage())) == 1


@pytest.mark.parametrize('env', [
    pytest.param({"TRUSTED_PROXY_HOPS": "0"}, id='hops zero ignores the headers'),
    pytest.param({"TRUSTED_PROXIES": "172.16.0.0/12, 10.0.0.1"},
                 id='a peer outside the list cannot set address, scheme or host'),
])
def test_forged_headers_are_ignored(env):
    seen = _probe("198.51.100.5", env)
    assert seen == {"addr": "198.51.100.5", "secure": False, "host": "localhost"}


def test_a_listed_proxy_still_forwards_the_client():
    for peer in ("172.18.0.3", "10.0.0.1", "::ffff:172.18.0.3"):
        seen = _probe(peer, {"TRUSTED_PROXIES": "172.16.0.0/12,10.0.0.1"})
        assert seen == {"addr": "203.0.113.7", "secure": True, "host": "attacker.example"}, peer


def test_invalid_entries_are_skipped():
    assert [str(n) for n in parse_trusted_proxies("nonsense, 10.0.0.0/8,,")] == ["10.0.0.0/8"]
    seen = _probe("198.51.100.5", {"TRUSTED_PROXIES": "nonsense"})
    assert seen["addr"] == "198.51.100.5"


def test_the_app_uses_the_middleware():
    from src.app import app
    assert isinstance(app.wsgi_app, TrustedProxyMiddleware)


def test_login_limit_follows_the_peer_when_a_list_is_set():
    """Rate limits key on request.remote_addr, so a forged X-Forwarded-For
    from an unlisted peer no longer opens a new bucket (#501)."""
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    limited = Flask("limited")
    limiter = Limiter(get_remote_address, app=limited, storage_uri="memory://")

    @limited.route("/login", methods=["POST"])
    @limiter.limit("3 per minute")
    def login():
        return "ok"

    limited.wsgi_app = TrustedProxyMiddleware(limited.wsgi_app)
    client = limited.test_client()
    with patch.dict(os.environ, {"TRUSTED_PROXIES": "10.0.0.1"}):
        codes = [client.post("/login", headers={"X-Forwarded-For": f"203.0.113.{i}"},
                             environ_overrides={"REMOTE_ADDR": "198.51.100.5"}).status_code
                 for i in range(1, 6)]
        assert codes == [200, 200, 200, 429, 429]
        via_proxy = [client.post("/login", headers={"X-Forwarded-For": f"203.0.113.{i}"},
                                 environ_overrides={"REMOTE_ADDR": "10.0.0.1"}).status_code
                     for i in range(101, 106)]
        assert via_proxy == [200] * 5
