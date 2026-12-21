"""SSO access tokens on the API, and the token exchange.

A fake OIDC provider (discovery document and JWKS) is served by patching the
fetch in src/auth/sso_access_tokens.py, with keys generated here. Every check
on a token must hold; a failure answers exactly like an invalid API token.

SHARED-DB: users, tokens, recordings and the three setting rows are removed
or restored afterwards.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from joserfc import jwt as jose_jwt
from joserfc.jwk import ECKey, RSAKey

from src.app import app, db
from src.auth import sso_access_tokens as sat
from src.models import APIToken, Recording, SystemSetting, User
from src.utils.token_auth import hash_token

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


# --- Accepted ----------------------------------------------------------------

def test_valid_token_reads_as_its_user(world):
    uid, sub, username = _alice(world)
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 200
    assert resp.get_json()["username"] == username


def test_ec_signed_token_is_accepted(world):
    _, sub, username = _alice(world)
    p = world["provider"]
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(p.token(sub, key=p.ec, alg="ES256")))
    assert resp.status_code == 200
    assert resp.get_json()["username"] == username


def test_write_route_refused_with_scope_error_when_scopes_are_read(world):
    uid, sub, _ = _alice(world)
    resp = world["client"].patch(f"/api/v1/recordings/{world['rec']}", json={"title": "Changed"},
                                 headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 403
    body = resp.get_json()
    assert body["code"] == "insufficient_scope"
    assert body["required_scopes"] == ["write"] and body["token_scopes"] == ["read"]
    with app.app_context():
        assert db.session.get(Recording, world["rec"]).title == "Original title"


def test_write_route_allowed_when_scopes_include_write(world):
    _, sub, _ = _alice(world)
    world["settings"].setenv("SSO_API_SCOPES", "read,write")
    resp = world["client"].patch(f"/api/v1/recordings/{world['rec']}", json={"title": "Changed"},
                                 headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 200
    with app.app_context():
        assert db.session.get(Recording, world["rec"]).title == "Changed"


def test_system_setting_overrides_env(world):
    _, sub, _ = _alice(world)
    with app.app_context():
        SystemSetting.set_setting("sso_api_tokens_enabled", "false", None, "boolean")
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 401


def test_allowed_by_azp_or_by_aud_list(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    by_azp = p.token(sub, aud="some-api", azp="mailr-client")
    by_list = p.token(sub, aud=["other", CLIENT])
    for tok in (by_azp, by_list):
        assert world["client"].get("/api/v1/users/me", headers=_bearer(tok)).status_code == 200


def test_current_token_describes_the_sso_token(world):
    _, sub, _ = _alice(world)
    body = world["client"].get("/api/v1/tokens/current",
                               headers=_bearer(world["provider"].token(sub, aud="x", azp="mailr-client"))).get_json()
    assert body["id"] is None and body["sso_client_id"] == "mailr-client"
    assert body["scopes"] == ["read"] and body["via"] == "header"


def test_rate_limit_keys_are_per_user_and_sso(world):
    uid, sub, _ = _alice(world)
    from src.utils.token_auth import token_rate_key, user_rate_key, current_api_token
    with app.test_request_context("/api/v1/users/me", headers=_bearer(world["provider"].token(sub))):
        assert current_api_token().scope_set == frozenset({"read"})
        assert token_rate_key() == f"token:sso-{uid}"
        assert user_rate_key() == f"user:{uid}"


def test_jwks_and_discovery_are_cached(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    for _ in range(4):
        assert world["client"].get("/api/v1/users/me", headers=_bearer(p.token(sub))).status_code == 200
    assert p.calls[DISCOVERY] == 1
    assert p.calls[JWKS_URI] == 1


def test_discovery_issuer_pinned(provider, settings, monkeypatch, caplog):
    """SSO_EXPECTED_ISSUER pins the issuer of the discovery document."""
    fetch = provider.fetch

    def other_issuer(url):
        doc = fetch(url)
        if url == DISCOVERY:
            doc = dict(doc, issuer="https://public.example.test/")
        return doc

    # Without the setting, an issuer that is not the address of the discovery
    # URL (a discovery URL with an internal address) is accepted as before,
    # with a warning.
    monkeypatch.delenv("SSO_EXPECTED_ISSUER", raising=False)
    monkeypatch.setattr(sat, "_http_get_json", other_issuer)
    sat.clear_cache()
    with caplog.at_level("WARNING", logger=sat.logger.name):
        assert sat._discovery()["issuer"] == "https://public.example.test/"
    assert "SSO_EXPECTED_ISSUER" in caplog.text

    # With it, that document is refused, and one naming the issuer is accepted
    # (a trailing slash on either side does not matter).
    monkeypatch.setenv("SSO_EXPECTED_ISSUER", ISSUER)
    sat.clear_cache()
    with pytest.raises(sat.SSOTokenError):
        sat._discovery()
    monkeypatch.setenv("SSO_EXPECTED_ISSUER", "https://public.example.test")
    sat.clear_cache()
    assert sat._discovery()["issuer"] == "https://public.example.test/"

    # The document of the provider, whose issuer is the address of the
    # discovery URL, logs nothing.
    monkeypatch.delenv("SSO_EXPECTED_ISSUER", raising=False)
    monkeypatch.setattr(sat, "_http_get_json", fetch)
    sat.clear_cache()
    caplog.clear()
    with caplog.at_level("WARNING", logger=sat.logger.name):
        assert sat._discovery()["issuer"] == ISSUER
    assert "SSO_EXPECTED_ISSUER" not in caplog.text

    monkeypatch.setenv("SSO_EXPECTED_ISSUER", "https://other.example.test")
    sat.clear_cache()
    with pytest.raises(sat.SSOTokenError):
        sat._discovery()

    monkeypatch.setenv("SSO_EXPECTED_ISSUER", ISSUER)
    sat.clear_cache()
    assert sat._discovery()["issuer"] == ISSUER


def test_unknown_kid_refetches_once_for_a_rotated_key(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    assert world["client"].get("/api/v1/users/me", headers=_bearer(p.token(sub))).status_code == 200
    assert p.calls[JWKS_URI] == 1
    # The provider rotates: a new key appears in its JWKS.
    new = RSAKey.generate_key(2048, parameters={"kid": "rsa-2"}, private=True)
    p.keys = [new, p.ec]
    tok = p.token(sub, key=new)
    assert world["client"].get("/api/v1/users/me", headers=_bearer(tok)).status_code == 200
    assert p.calls[JWKS_URI] == 2
    # A kid nobody publishes does not cause a fetch per request.
    stray = RSAKey.generate_key(2048, parameters={"kid": "rsa-stray"}, private=True)
    for _ in range(3):
        assert world["client"].get("/api/v1/users/me", headers=_bearer(p.token(sub, key=stray))).status_code == 401
    assert p.calls[JWKS_URI] == 2


def test_unknown_kid_refused_when_rotation_does_not_publish_it(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    stray = RSAKey.generate_key(2048, parameters={"kid": "rsa-9"}, private=True)
    assert world["client"].get("/api/v1/users/me", headers=_bearer(p.token(sub, key=stray))).status_code == 401
    assert p.calls[JWKS_URI] == 1  # first fetch only; it was fresh, so no refetch


# --- Refused -----------------------------------------------------------------

def _forge_unsigned(claims, alg):
    header = _b64(json.dumps({"alg": alg, "typ": "JWT", "kid": "rsa-1"}).encode())
    payload = _b64(json.dumps(claims).encode())
    return header, payload


def _claims(sub, **extra):
    now = int(time.time())
    body = {"iss": ISSUER, "sub": sub, "aud": CLIENT, "iat": now, "exp": now + 300}
    body.update(extra)
    return body


def _refused_cases(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    now = int(time.time())
    header, payload = _forge_unsigned(_claims(sub), "none")
    alg_none = f"{header}.{payload}."
    # Key confusion: HS256 with the provider's public key as the secret.
    pem = p.rsa.as_pem(private=False)
    header, payload = _forge_unsigned(_claims(sub), "HS256")
    mac = hmac.new(pem, f"{header}.{payload}".encode(), hashlib.sha256).digest()
    hs256 = f"{header}.{payload}.{_b64(mac)}"
    other = RSAKey.generate_key(2048, parameters={"kid": "rsa-1"}, private=True)
    return {
        "wrong iss": p.token(sub, iss="https://evil.example.test"),
        "expired": p.token(sub, iat=now - 3600, exp=now - 600),
        "nbf in future": p.token(sub, nbf=now + 3600),
        "iat in future": p.token(sub, iat=now + 3600, exp=now + 7200),
        "no exp": p.token(sub, exp=None),
        "aud not allowed": p.token(sub, aud="someone-else"),
        "azp not allowed": p.token(sub, aud="someone-else", azp="also-not"),
        "alg none": alg_none,
        "HS256 key confusion": hs256,
        "wrong signing key, same kid": p.token(sub, key=other),
        "tampered payload": _tamper(p.token(sub)),
        "unknown sub": p.token("sub-nobody"),
        "no sub": p.token(None),
    }


def _tamper(tok):
    h, b, s = tok.split(".")
    claims = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
    claims["sub"] = "sub-someone-else"
    return f"{h}.{_b64(json.dumps(claims).encode())}.{s}"


@pytest.mark.parametrize("case", [
    "wrong iss", "expired", "nbf in future", "iat in future", "no exp", "aud not allowed",
    "azp not allowed", "alg none", "HS256 key confusion", "wrong signing key, same kid",
    "tampered payload", "unknown sub", "no sub",
])
def test_refused_tokens_answer_like_an_invalid_api_token(world, case, caplog):
    expected = _invalid_token_answer(world)
    tok = _refused_cases(world)[case]
    with caplog.at_level("INFO", logger="src.auth.sso_access_tokens"):
        resp = world["client"].get("/api/v1/users/me", headers=_bearer(tok))
    assert resp.status_code == 401, case
    assert resp.get_json() == expected
    assert tok not in caplog.text  # the reason is logged, never the token


def test_inactive_user_is_refused(world, monkeypatch):
    uid, sub, _ = _alice(world)
    monkeypatch.setattr(User, "is_active", property(lambda self: self.id != uid))
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 401


def test_email_is_never_used_to_match(world):
    uid, _, username = _alice(world)
    with app.app_context():
        email = db.session.get(User, uid).email
    tok = world["provider"].token("sub-unlinked", email=email, email_verified=True)
    assert world["client"].get("/api/v1/users/me", headers=_bearer(tok)).status_code == 401


@pytest.mark.parametrize("env, value", [
    ("SSO_API_TOKENS_ENABLED", "false"),
    ("ENABLE_SSO", "false"),
    ("SSO_API_ALLOWED_CLIENTS", ""),
    ("SSO_API_SCOPES", "nonsense"),
])
def test_feature_off_or_unconfigured_refuses(world, env, value):
    _, sub, _ = _alice(world)
    world["settings"].setenv(env, value)
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 401


def test_feature_off_fetches_nothing(world):
    _, sub, _ = _alice(world)
    world["settings"].setenv("SSO_API_TOKENS_ENABLED", "false")
    world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub)))
    assert world["provider"].calls == {DISCOVERY: 0, JWKS_URI: 0}


def test_opaque_token_is_not_checked_with_the_provider(world):
    resp = world["client"].get("/api/v1/users/me", headers=_bearer("opaque-access-token-value"))
    assert resp.status_code == 401
    assert world["provider"].calls == {DISCOVERY: 0, JWKS_URI: 0}


def test_sso_token_in_query_string_is_not_accepted(world):
    _, sub, _ = _alice(world)
    resp = world["client"].get(f"/api/v1/users/me?token={world['provider'].token(sub)}")
    assert resp.status_code == 401


@pytest.mark.parametrize("header", ["X-API-Token", "API-Token"])
def test_sso_token_only_in_the_authorization_header(world, header):
    _, sub, _ = _alice(world)
    resp = world["client"].get("/api/v1/users/me", headers={header: world["provider"].token(sub)})
    assert resp.status_code == 401


def test_jku_header_is_never_fetched(world):
    _, sub, _ = _alice(world)
    p = world["provider"]
    now = int(time.time())
    tok = jose_jwt.encode({"alg": "RS256", "kid": "rsa-1", "jku": "https://evil.example.test/jwks"},
                          _claims(sub, iat=now), p.rsa)
    # The token is valid; jku is ignored and only the discovery jwks_uri is used.
    assert world["client"].get("/api/v1/users/me", headers=_bearer(tok)).status_code == 200
    assert set(p.calls) == {DISCOVERY, JWKS_URI}


def test_provider_unreachable_is_401_not_500(world, monkeypatch):
    _, sub, _ = _alice(world)

    def down(url):
        raise ConnectionError("down")
    monkeypatch.setattr(sat, "_http_get_json", down)
    sat.clear_cache()
    assert world["client"].get("/api/v1/users/me", headers=_bearer(world["provider"].token(sub))).status_code == 401


# --- Exchange ----------------------------------------------------------------

def _mailr(world, sub, **claims):
    """An access token issued to the app that may exchange."""
    claims.setdefault("aud", MAILR)
    return world["provider"].token(sub, **claims)


def _exchange(world, token, **body):
    return world["client"].post("/api/v1/tokens/exchange", json=body, headers=_bearer(token))


def test_exchange_creates_a_usable_scoped_api_token(world):
    uid, sub, username = _alice(world)
    world["settings"].setenv("SSO_API_SCOPES", "read,write")
    resp = _exchange(world, _mailr(world, sub),
                     name="mailr sync", scopes=["read"], expires_in_days=30)
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["name"] == "mailr sync" and body["scopes"] == ["read"]
    assert body["sso_client_id"] == "mailr-client" and body["expires_at"]
    plain = body["token"]
    with app.app_context():
        row = APIToken.query.filter_by(token_hash=hash_token(plain)).one()
        assert row.user_id == uid and row.sso_client_id == "mailr-client"
        assert json.loads(row.scopes) == ["read"]
    me = world["client"].get("/api/v1/users/me", headers=_bearer(plain))
    assert me.status_code == 200 and me.get_json()["username"] == username
    refused = world["client"].patch(f"/api/v1/recordings/{world['rec']}", json={"title": "x"},
                                    headers=_bearer(plain))
    assert refused.status_code == 403 and refused.get_json()["code"] == "insufficient_scope"


def test_exchanged_token_is_listed_and_revocable_in_account_settings(world):
    uid, sub, _ = _alice(world)
    plain = _exchange(world, _mailr(world, sub), name="Open WebUI").get_json()["token"]
    c = world["client"]
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
    listed = [t for t in c.get("/api/tokens").get_json()["tokens"] if t["name"] == "Open WebUI"]
    assert len(listed) == 1 and listed[0]["sso_client_id"] == MAILR
    assert c.delete(f"/api/tokens/{listed[0]['id']}").status_code == 200
    with c.session_transaction() as s:
        s.clear()
    assert c.get("/api/v1/users/me", headers=_bearer(plain)).status_code == 401


def test_exchange_defaults_to_every_allowed_scope(world):
    _, sub, _ = _alice(world)
    world["settings"].setenv("SSO_API_SCOPES", "write, read upload")
    body = _exchange(world, _mailr(world, sub), name="all").get_json()
    assert body["scopes"] == ["read", "upload", "write"]


@pytest.mark.parametrize("scopes", [["read", "delete"], ["full"], ["write"], [], "read", ["bogus"]])
def test_exchange_refuses_scopes_beyond_the_maximum(world, scopes):
    uid, sub, _ = _alice(world)
    resp = _exchange(world, _mailr(world, sub), name="t", scopes=scopes)
    assert resp.status_code == 400
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize("body", [{}, {"name": ""}, {"name": "   "}, {"name": 5}, {"name": "x" * 101},
                                  {"name": "t", "expires_in_days": -1}, {"name": "t", "expires_in_days": "3"},
                                  {"name": "t", "expires_in_days": True}])
def test_exchange_validates_its_body(world, body):
    _, sub, _ = _alice(world)
    assert _exchange(world, _mailr(world, sub), **body).status_code == 400


@pytest.mark.parametrize("expires_in_days", [36501, 10 ** 12, -1, True, "30", 30.0, 30.5, None])
def test_exchange_refuses_invalid_and_unbounded_expiry(world, expires_in_days):
    uid, sub, _ = _alice(world)
    resp = _exchange(world, _mailr(world, sub), name="t", expires_in_days=expires_in_days)
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "invalid_expires_in_days"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize("expires_in_days", [0, 30, 36500])
def test_exchange_accepts_expiry_within_the_limit(world, expires_in_days):
    uid, sub, _ = _alice(world)
    resp = _exchange(world, _mailr(world, sub), name="t", expires_in_days=expires_in_days)
    assert resp.status_code == 201
    body = resp.get_json()
    if expires_in_days == 0:
        assert body["expires_at"] is None
    else:
        assert body["expires_at"] is not None
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 1


def test_exchange_refuses_an_api_token(world):
    uid, _, _ = _alice(world)
    plain = f"tok-{secrets.token_urlsafe(16)}"
    with app.app_context():
        for scopes in (None, json.dumps(["read"])):
            db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain + str(scopes)), name="t", scopes=scopes))
        db.session.commit()
    for scopes in (None, json.dumps(["read"])):
        resp = _exchange(world, plain + str(scopes), name="minted")
        assert resp.status_code == 403
        assert resp.get_json()["code"] == "sso_token_required"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid, name="minted").count() == 0


def test_exchange_refuses_a_session(world):
    uid, sub, _ = _alice(world)
    c = world["client"]
    with c.session_transaction() as s:
        s["_user_id"] = str(uid)
        s["_fresh"] = True
    assert c.post("/api/v1/tokens/exchange", json={"name": "x"}).status_code == 403
    # A session wins over a bearer header, as everywhere else.
    resp = c.post("/api/v1/tokens/exchange", json={"name": "x"}, headers=_bearer(_mailr(world, sub)))
    assert resp.status_code == 403
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


def test_exchange_without_any_token_is_401(world):
    assert world["client"].post("/api/v1/tokens/exchange", json={"name": "x"}).status_code == 401


@pytest.mark.parametrize("exchange_clients", ["", "openwebui-client", "mailr-client, other", "not-allowed-anywhere"])
def test_exchange_needs_a_client_in_both_lists(world, exchange_clients):
    uid, sub, _ = _alice(world)
    world["settings"].setenv("SSO_API_EXCHANGE_CLIENTS", exchange_clients)
    if exchange_clients == "not-allowed-anywhere":
        # In the exchange list but not in the allowed list: the token is refused outright.
        tok = world["provider"].token(sub, aud="not-allowed-anywhere")
        assert _exchange(world, tok, name="x").status_code == 401
        return
    # Open WebUI's token reads, but may exchange only when its client is listed.
    owui = world["provider"].token(sub)
    assert world["client"].get("/api/v1/users/me", headers=_bearer(owui)).status_code == 200
    resp = _exchange(world, owui, name="owui")
    if "openwebui-client" in exchange_clients:
        assert resp.status_code == 201
    else:
        assert resp.status_code == 403 and resp.get_json()["code"] == "sso_exchange_not_allowed"
    resp = _exchange(world, _mailr(world, sub), name="mailr")
    assert resp.status_code == (201 if MAILR in exchange_clients else 403)
    with app.app_context():
        expected = int("openwebui-client" in exchange_clients) + int(MAILR in exchange_clients)
        assert APIToken.query.filter_by(user_id=uid).count() == expected


def test_exchange_records_the_exchanging_client_from_an_aud_list(world):
    uid, sub, _ = _alice(world)
    # MAILR is the primary client (first matched aud) and may exchange.
    tok = world["provider"].token(sub, aud=[MAILR, "openwebui-client"])
    body = _exchange(world, tok, name="both").get_json()
    assert body["sso_client_id"] == MAILR


def test_primary_client_not_exchange_capable_rejected(world):
    uid, sub, _ = _alice(world)
    # The primary client (openwebui-client) may not exchange; MAILR being in
    # aud as a secondary audience must not be selected for the exchange.
    tok = world["provider"].token(sub, aud=["openwebui-client", MAILR])
    resp = _exchange(world, tok, name="both")
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "sso_exchange_not_allowed"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


def test_single_exchange_capable_client_still_works(world):
    uid, sub, _ = _alice(world)
    resp = _exchange(world, _mailr(world, sub), name="single")
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["sso_client_id"] == MAILR and body["scopes"] == ["read"]
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid, sso_client_id=MAILR).count() == 1


def test_exchange_with_an_invalid_sso_token_is_401(world):
    _, sub, _ = _alice(world)
    assert _exchange(world, _mailr(world, sub, iss="https://evil.example.test"), name="x").status_code == 401


def test_exchange_respects_the_token_cap(world, monkeypatch):
    uid, sub, _ = _alice(world)
    import src.api.tokens as tokens_module
    monkeypatch.setattr(tokens_module, "API_MAX_TOKENS_PER_USER", 2)
    tok = _mailr(world, sub)
    assert _exchange(world, tok, name="one").status_code == 201
    assert _exchange(world, tok, name="two").status_code == 201
    resp = _exchange(world, tok, name="three")
    assert resp.status_code == 409 and resp.get_json()["code"] == "token_limit_reached"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 2


def test_exchange_is_not_blocked_by_csrf(world):
    _, sub, _ = _alice(world)
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        resp = _exchange(world, _mailr(world, sub), name="csrf")
    finally:
        app.config["WTF_CSRF_ENABLED"] = False
    assert resp.status_code == 201


def test_exchange_for_the_other_user_maps_by_subject(world):
    bob_id, bob_sub, _ = world["users"]["bob"]
    body = _exchange(world, _mailr(world, bob_sub), name="bob").get_json()
    with app.app_context():
        assert APIToken.query.filter_by(token_hash=hash_token(body["token"])).one().user_id == bob_id


# --- OpenAPI -----------------------------------------------------------------

def test_openapi_served_without_a_token_and_leaves_out_the_exchange(world):
    # A tool server built from the document must never offer the exchange to a model.
    resp = world["client"].get("/api/v1/openapi.json")
    assert resp.status_code == 200
    spec = resp.get_json()
    assert "/tokens/exchange" not in spec["paths"]
    full = world["client"].get("/api/v1/openapi.json", headers=_bearer(world["provider"].token(_alice(world)[1]))).get_json()
    assert "/tokens/exchange" not in full["paths"]
    assert "SSO" in spec["components"]["securitySchemes"]["bearerAuth"]["description"]


def test_openapi_with_an_sso_token_lists_only_what_it_may_call(world):
    _, sub, _ = _alice(world)
    spec = world["client"].get("/api/v1/openapi.json", headers=_bearer(_mailr(world, sub))).get_json()
    assert "get" in spec["paths"]["/recordings"]
    for operations in spec["paths"].values():
        for op in operations.values():
            assert set(op["x-required-scopes"]) <= {"read"}


def test_capabilities_report_the_exchange(world):
    _, sub, _ = _alice(world)
    body = world["client"].get("/api/v1/capabilities", headers=_bearer(_mailr(world, sub))).get_json()
    assert body["features"]["sso_token_exchange"] is True


# --- RFC 9068 access tokens (Pocket ID) ----------------------------------------

def _rfc9068(world, sub, typ="at+jwt", **claims):
    """A token shaped as Pocket ID issues it: client_id claim, aud = issuer, no azp."""
    claims.setdefault("aud", [ISSUER])
    claims.setdefault("client_id", MAILR)
    return world["provider"].token(sub, typ=typ, **claims)


@pytest.mark.parametrize("typ", ["at+jwt", "AT+JWT", "application/at+jwt"])
def test_rfc9068_token_matched_by_client_id(world, typ):
    _, sub, username = _alice(world)
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(_rfc9068(world, sub, typ=typ)))
    assert resp.status_code == 200 and resp.get_json()["username"] == username


def test_rfc9068_token_can_be_exchanged_and_records_client_id(world):
    uid, sub, _ = _alice(world)
    body = _exchange(world, _rfc9068(world, sub), name="mailr").get_json()
    assert body["sso_client_id"] == MAILR
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid, sso_client_id=MAILR).count() == 1


@pytest.mark.parametrize("claims", [
    {"client_id": None},                         # at+jwt without client_id
    {"client_id": "someone-else"},               # client not allowed
    {"client_id": "someone-else", "aud": [MAILR]},  # aud no longer counts for at+jwt
    {"client_id": 5},
])
def test_rfc9068_token_refused_without_an_allowed_client_id(world, claims):
    _, sub, _ = _alice(world)
    resp = world["client"].get("/api/v1/users/me", headers=_bearer(_rfc9068(world, sub, **claims)))
    assert resp.status_code == 401


@pytest.mark.parametrize("extra", [{"nonce": "n-123"}, {"at_hash": "abc"}])
def test_id_token_shaped_token_refused(world, extra):
    _, sub, _ = _alice(world)
    tok = world["provider"].token(sub, aud=CLIENT, **extra)
    assert world["client"].get("/api/v1/users/me", headers=_bearer(tok)).status_code == 401


# --- DELETE /api/v1/tokens/current ---------------------------------------------

def _api_token(uid, scopes, name="t"):
    plain = f"tok-{secrets.token_urlsafe(16)}"
    with app.app_context():
        row = APIToken(user_id=uid, token_hash=hash_token(plain), name=name,
                       scopes=None if scopes is None else json.dumps(scopes))
        db.session.add(row)
        db.session.commit()
        return plain, row.id


@pytest.mark.parametrize("scopes", [["read"], ["upload"], None])
def test_token_revokes_itself_and_then_gets_401(world, scopes):
    uid, _, _ = _alice(world)
    plain, tid = _api_token(uid, scopes)
    other, other_id = _api_token(uid, ["read"], name="other")
    c = world["client"]
    resp = c.delete("/api/v1/tokens/current", headers=_bearer(plain))
    assert resp.status_code == 200 and resp.get_json()["message"]
    assert c.get("/api/v1/tokens/current", headers=_bearer(plain)).status_code == 401
    with app.app_context():
        assert db.session.get(APIToken, tid) is None
        assert db.session.get(APIToken, other_id) is not None   # only its own token
    assert c.get("/api/v1/tokens/current", headers=_bearer(other)).status_code == 200


def test_scoped_token_cannot_revoke_another_token(world):
    uid, _, _ = _alice(world)
    plain, _ = _api_token(uid, ["read"])
    _, other_id = _api_token(uid, ["read"], name="other")
    resp = world["client"].delete(f"/api/tokens/{other_id}", headers=_bearer(plain))
    assert resp.status_code == 403
    with app.app_context():
        assert db.session.get(APIToken, other_id) is not None


def test_self_revoke_refused_for_sso_token_and_session(world):
    uid, sub, _ = _alice(world)
    keep, keep_id = _api_token(uid, ["read"])
    c = world["client"]
    resp = c.delete("/api/v1/tokens/current", headers=_bearer(world["provider"].token(sub)))
    assert resp.status_code == 400 and resp.get_json()["code"] == "no_api_token"
    with c.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    resp = c.delete("/api/v1/tokens/current")
    assert resp.status_code == 400 and resp.get_json()["code"] == "no_api_token"
    # A session wins over a header token, so the token in the header is kept.
    assert c.delete("/api/v1/tokens/current", headers=_bearer(keep)).status_code == 400
    with app.app_context():
        assert db.session.get(APIToken, keep_id) is not None


def test_self_revoke_is_in_the_spec_and_capabilities(world):
    _, sub, _ = _alice(world)
    spec = world["client"].get("/api/v1/openapi.json").get_json()
    assert "delete" in spec["paths"]["/tokens/current"]
    body = world["client"].get("/api/v1/capabilities", headers=_bearer(world["provider"].token(sub))).get_json()
    assert body["features"]["token_self_revoke"] is True


# --- Group rules (#839) -------------------------------------------------------

@pytest.fixture
def groups(world):
    """SSO_ALLOWED_GROUPS is set; the access token must have the group claim."""
    world["settings"].setenv("SSO_ALLOWED_GROUPS", "staff, speakr-users")
    world["settings"].delenv("SSO_GROUPS_CLAIM", raising=False)
    world["settings"].delenv("SSO_ADMIN_GROUPS", raising=False)
    return world


def _me(world, token):
    return world["client"].get("/api/v1/users/me", headers=_bearer(token))


def test_group_rules_unset_ignore_the_group_claim(world):
    world["settings"].delenv("SSO_ALLOWED_GROUPS", raising=False)
    uid, sub, _ = _alice(world)
    assert _me(world, world["provider"].token(sub)).status_code == 200
    assert _me(world, world["provider"].token(sub, groups=["guests"])).status_code == 200
    assert _exchange(world, _mailr(world, sub), name="sync").status_code == 201


def test_access_token_of_a_member_is_accepted(groups):
    uid, sub, _ = _alice(groups)
    assert _me(groups, groups["provider"].token(sub, groups=["other", "staff"])).status_code == 200
    assert _me(groups, groups["provider"].token(sub, groups="speakr-users")).status_code == 200


@pytest.mark.parametrize("claims, reason", [
    ({"groups": ["guests"]}, "none of the 1 values"),
    ({"groups": []}, "none of the 0 values"),
    ({}, "claim (SSO_GROUPS_CLAIM) is missing"),
    ({"roles": ["staff"]}, "claim (SSO_GROUPS_CLAIM) is missing"),
    ({"_claim_names": {"groups": "src1"}}, "too many groups"),
    ({"hasgroups": True}, "too many groups"),
])
def test_access_token_outside_the_groups_answers_like_an_invalid_token(groups, caplog, claims, reason):
    uid, sub, _ = _alice(groups)
    expected = _invalid_token_answer(groups)
    with caplog.at_level("INFO"):
        resp = _me(groups, groups["provider"].token(sub, **claims))
    assert resp.status_code == 401 and resp.get_json() == expected
    assert reason in caplog.text
    assert f"user {uid} is in none of SSO_ALLOWED_GROUPS" in caplog.text


def test_access_token_with_a_nested_or_roles_claim(groups):
    uid, sub, _ = _alice(groups)
    groups["settings"].setenv("SSO_GROUPS_CLAIM", "realm_access.roles")
    assert _me(groups, groups["provider"].token(sub, realm_access={"roles": ["staff"]})).status_code == 200
    assert _me(groups, groups["provider"].token(sub, groups=["staff"])).status_code == 401
    groups["settings"].setenv("SSO_GROUPS_CLAIM", "roles")
    assert _me(groups, groups["provider"].token(sub, roles=["speakr-users"])).status_code == 200


def test_rfc9068_token_outside_the_groups_is_refused(groups):
    uid, sub, _ = _alice(groups)
    assert _me(groups, _rfc9068(groups, sub, groups=["staff"])).status_code == 200
    assert _me(groups, _rfc9068(groups, sub, groups=["guests"])).status_code == 401


def test_exchange_of_a_member_creates_a_token(groups):
    uid, sub, _ = _alice(groups)
    resp = _exchange(groups, _mailr(groups, sub, groups=["staff"]), name="sync")
    assert resp.status_code == 201


@pytest.mark.parametrize("claims", [{"groups": ["guests"]}, {}, {"_claim_names": {"groups": "src1"}}])
def test_exchange_outside_the_groups_is_refused_with_a_code(groups, claims):
    uid, sub, _ = _alice(groups)
    resp = _exchange(groups, _mailr(groups, sub, **claims), name="sync")
    assert resp.status_code == 403
    assert resp.get_json() == {
        "error": "This SSO identity is not in a group that is allowed to use Speakr",
        "code": "sso_group_not_allowed"}
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0


def test_exchange_outside_the_groups_by_a_client_that_may_not_exchange(groups):
    uid, sub, _ = _alice(groups)
    resp = _exchange(groups, groups["provider"].token(sub, groups=["guests"]), name="sync")
    assert resp.status_code == 403 and resp.get_json()["code"] == "sso_exchange_not_allowed"


def test_token_from_an_earlier_exchange_keeps_working_after_removal_from_the_groups(groups):
    """The documented limit: membership is checked when the SSO token is
    presented, not for a stored API token."""
    uid, sub, _ = _alice(groups)
    api_token = _exchange(groups, _mailr(groups, sub, groups=["staff"]), name="sync").get_json()["token"]
    assert _exchange(groups, _mailr(groups, sub, groups=["guests"]), name="sync 2").status_code == 403
    assert _me(groups, api_token).status_code == 200


def test_access_token_never_changes_the_admin_right(groups):
    groups["settings"].setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    uid, sub, _ = _alice(groups)
    assert _me(groups, groups["provider"].token(sub, groups=["staff", "speakr-admins"])).status_code == 200
    assert _exchange(groups, _mailr(groups, sub, groups=["staff", "speakr-admins"]), name="s").status_code == 201
    with app.app_context():
        user = db.session.get(User, uid)
        assert not user.is_admin
        user.is_admin = True
        db.session.commit()
    assert _me(groups, groups["provider"].token(sub, groups=["staff"])).status_code == 200
    with app.app_context():
        assert db.session.get(User, uid).is_admin is True


def test_refused_access_token_is_recorded_in_the_audit_log(groups):
    from src.services import audit
    from tests.audit_log_support import max_id, reset_audit_settings, rows_after
    uid, sub, _ = _alice(groups)
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
        start = max_id()
    token = groups["provider"].token(sub, groups=["guests"])
    # One row per minute for each address and account; the address is new,
    # because ids of deleted accounts are given out again on SQLite.
    h = secrets.token_hex(4)
    address = {"REMOTE_ADDR": f"2001:db8:{h[:4]}:{h[4:]}::1"}
    for _ in range(2):
        resp = groups["client"].get("/api/v1/users/me", headers=_bearer(token), environ_base=address)
        assert resp.status_code == 401
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.outcome, r.details) for r in rows] == [
            (uid, "failed", {"reason": "sso_group_not_allowed", "method": "sso_token"})]
