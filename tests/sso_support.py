"""Fake OIDC provider and SSO token fixtures.

Moved verbatim out of tests/test_sso_access_tokens.py so importing tests no
longer depend on that test module. The app.config line mirrors the source
module: tests that imported the helpers from there got CSRF disabled at
import time.
"""
import base64
import os
import secrets
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from joserfc import jwt as jose_jwt
from joserfc.jwk import ECKey, RSAKey

from src.app import app, db
from src.auth import sso_access_tokens as sat
from src.models import APIToken, Recording, SystemSetting, User

from tests.support import LoginClient as _Client

app.config["WTF_CSRF_ENABLED"] = False
ISSUER = "https://id.example.test"


DISCOVERY = f"{ISSUER}/.well-known/openid-configuration"


JWKS_URI = f"{ISSUER}/.well-known/jwks.json"


CLIENT = "openwebui-client"


MAILR = "mailr-client"


SETTING_KEYS = ("sso_api_tokens_enabled", "sso_api_allowed_clients", "sso_api_scopes",
                "sso_api_exchange_clients")


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Provider:
    """Discovery document and JWKS, counted per URL."""

    def __init__(self):
        self.rsa = RSAKey.generate_key(2048, parameters={"kid": "rsa-1"}, private=True)
        self.ec = ECKey.generate_key("P-256", parameters={"kid": "ec-1"}, private=True)
        self.keys = [self.rsa, self.ec]
        self.calls = {DISCOVERY: 0, JWKS_URI: 0}

    def fetch(self, url):
        self.calls[url] = self.calls.get(url, 0) + 1
        if url == DISCOVERY:
            return {"issuer": ISSUER, "jwks_uri": JWKS_URI, "authorization_endpoint": f"{ISSUER}/authorize"}
        if url == JWKS_URI:
            return {"keys": [k.as_dict(private=False) for k in self.keys]}
        raise AssertionError(f"unexpected fetch of {url}")

    def token(self, sub, key=None, alg="RS256", typ="JWT", **claims):
        key = key or self.rsa
        now = int(time.time())
        body = {"iss": ISSUER, "sub": sub, "aud": CLIENT, "iat": now, "exp": now + 300}
        body.update(claims)
        body = {k: v for k, v in body.items() if v is not None}
        header = {"alg": alg, "typ": typ}
        if key.kid:
            header["kid"] = key.kid
        return jose_jwt.encode(header, body, key, algorithms=[alg])


@pytest.fixture
def provider(monkeypatch):
    p = Provider()
    sat.clear_cache()
    monkeypatch.setattr(sat, "_http_get_json", p.fetch)
    yield p
    sat.clear_cache()


@pytest.fixture
def settings(monkeypatch):
    """SSO on, the three settings from .env (rows hold no value)."""
    monkeypatch.setenv("ENABLE_SSO", "true")
    monkeypatch.setenv("SSO_PROVIDER_NAME", "SSO")
    monkeypatch.setenv("SSO_DISCOVERY_URL", DISCOVERY)
    monkeypatch.setenv("SSO_API_TOKENS_ENABLED", "true")
    monkeypatch.setenv("SSO_API_ALLOWED_CLIENTS", f"{CLIENT}, mailr-client")
    monkeypatch.setenv("SSO_API_SCOPES", "read")
    monkeypatch.setenv("SSO_API_EXCHANGE_CLIENTS", MAILR)
    with app.app_context():
        saved = {r.key: (r.value, r.setting_type) for r in
                 SystemSetting.query.filter(SystemSetting.key.in_(SETTING_KEYS)).all()}
        for key in SETTING_KEYS:
            SystemSetting.set_setting(key, None, None, "boolean" if key.endswith("enabled") else "string")
    yield monkeypatch
    with app.app_context():
        for key in SETTING_KEYS:
            if key in saved:
                SystemSetting.set_setting(key, saved[key][0], None, saved[key][1])
            else:
                row = SystemSetting.query.filter_by(key=key).first()
                if row is not None:
                    db.session.delete(row)
                    db.session.commit()


@pytest.fixture
def world(provider, settings):
    made = {}
    with app.app_context():
        users = {}
        for label in ("alice", "bob"):
            n = f"sso_{label}_{secrets.token_hex(4)}"
            u = User(username=n, email=f"{n}@local.test", password="x",
                     sso_provider="SSO", sso_subject=f"sub-{n}")
            db.session.add(u)
            db.session.commit()
            users[label] = (u.id, u.sso_subject, u.username)
        r = Recording(user_id=users["alice"][0], title="Original title", status="COMPLETED",
                      original_filename="s.wav", transcription="Speaker 1: hello.")
        db.session.add(r)
        db.session.commit()
        made.update(users=users, rec=r.id)
    app.test_client_class = _Client
    made["client"] = app.test_client()
    made["provider"] = provider
    made["settings"] = settings
    yield made
    with app.app_context():
        db.session.rollback()
        for uid, _, _ in made["users"].values():
            APIToken.query.filter_by(user_id=uid).delete()
        obj = db.session.get(Recording, made["rec"])
        if obj is not None:
            db.session.delete(obj)
        for uid, _, _ in made["users"].values():
            obj = db.session.get(User, uid)
            if obj is not None:
                db.session.delete(obj)
        db.session.commit()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _alice(world):
    return world["users"]["alice"]


def _invalid_token_answer(world):
    """What a request with an unknown API token gets."""
    resp = world["client"].get("/api/v1/users/me", headers=_bearer("not-a-real-token"))
    assert resp.status_code == 401
    return resp.get_json()


def _mailr(world, sub, **claims):
    """An access token issued to the app that may exchange."""
    claims.setdefault("aud", MAILR)
    return world["provider"].token(sub, **claims)


def _exchange(world, token, **body):
    return world["client"].post("/api/v1/tokens/exchange", json=body, headers=_bearer(token))
