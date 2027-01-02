"""OIDC Back-Channel Logout 1.0 (src/auth/sso_logout.py, POST /auth/sso/backchannel-logout).

The provider is the fake of tests/sso_support.py (generated keys, patched
discovery and JWKS fetch). Browser sessions are started through the SSO
callback with Authlib replaced, so the login id and the remember-me cookie
are the ones a real sign-in gives.

SHARED-DB: accounts, their tokens and the sso_browser_session rows are
removed afterwards.
"""
import base64
import json
import secrets
import time
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from flask import redirect

from src.app import app, bcrypt, db
from src.auth import sso_access_tokens as sat
from src.auth import sso_logout
from src.models import APIToken, SSOBrowserSession, User
from src.services import audit
from src.utils.token_auth import hash_token
from tests.audit_log_support import max_id, reset_audit_settings, rows_after
from tests.sso_support import DISCOVERY, ISSUER, Provider

SPEAKR = "speakr-client"
EVENT = {sso_logout.BACKCHANNEL_EVENT: {}}
URL = "/auth/sso/backchannel-logout"


@pytest.fixture
def world(monkeypatch):
    p = Provider()
    sat.clear_cache()
    monkeypatch.setattr(sat, "_http_get_json", p.fetch)
    for key, value in {"ENABLE_SSO": "true", "SSO_CLIENT_ID": SPEAKR, "SSO_CLIENT_SECRET": "s",
                       "SSO_DISCOVERY_URL": DISCOVERY, "SSO_REDIRECT_URI": "https://speakr.test/auth/sso/callback",
                       "SSO_PROVIDER_NAME": "TestID"}.items():
        monkeypatch.setenv(key, value)
    for name in ("SSO_ALLOWED_GROUPS", "SSO_ADMIN_GROUPS", "SSO_EXPECTED_ISSUER"):
        monkeypatch.delenv(name, raising=False)
    prev = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
    made = {"provider": p, "users": []}
    yield made
    app.config["WTF_CSRF_ENABLED"] = prev
    sat.clear_cache()
    with app.app_context():
        audit.flush()
        db.session.rollback()
        for uid in made["users"]:
            APIToken.query.filter_by(user_id=uid).delete()
            SSOBrowserSession.query.filter_by(user_id=uid).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def _person(world):
    s = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(username=f"bcl_{s}", email=f"bcl_{s}@local.test", password=None,
                    sso_provider="TestID", sso_subject=f"bcl-sub-{s}", email_verified=True, approved=True)
        db.session.add(user)
        db.session.commit()
        world["users"].append(user.id)
        return user.id, user.sso_subject


@contextmanager
def _provider_signs_in(claims, sid):
    oauth = MagicMock()
    oauth.sso.authorize_redirect.side_effect = lambda **kw: redirect("https://idp.example/authorize")
    id_token = {**claims, "sid": sid} if sid else dict(claims)
    oauth.sso.authorize_access_token.return_value = {"access_token": "t", "userinfo": id_token}
    with patch("src.api.auth.is_sso_enabled", return_value=True), \
            patch("src.api.auth.get_sso_client", return_value=oauth), \
            patch("src.api.auth.resolve_userinfo", return_value=claims):
        yield


def _browser(subject, sid, remember=False):
    """A client signed in through the SSO callback with this sid."""
    client = app.test_client()
    if remember:
        with client.session_transaction() as sess:
            sess["sso_remember"] = True
    claims = {"sub": subject, "email_verified": True}
    with _provider_signs_in(claims, sid):
        resp = client.get("/auth/sso/callback")
    assert resp.status_code == 302, resp.status_code
    assert _signed_in(client)
    return client


def _signed_in(client):
    return client.get("/api/v1/users/me").status_code == 200


def _logout_token(world, key=None, alg="RS256", **claims):
    body = {"aud": SPEAKR, "events": EVENT, "jti": secrets.token_hex(8), "exp": None}
    body.update(claims)
    sub = body.pop("sub", None)
    token = world["provider"].token(sub, key=key, alg=alg, typ="logout+jwt", **body)
    return token


def _post(token, client=None):
    client = client or app.test_client()
    return client.post(URL, data={"logout_token": token})


def _b64(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# --- The answer -------------------------------------------------------------------------

def test_a_valid_token_gets_200_without_a_body_and_no_store(world):
    uid, subject = _person(world)
    resp = _post(_logout_token(world, sub=subject, sid="sid-none"))
    assert resp.status_code == 200 and resp.get_data() == b""
    assert resp.headers["Cache-Control"] == "no-store"


def test_the_route_needs_no_csrf_token(world):
    uid, subject = _person(world)
    app.config["WTF_CSRF_ENABLED"] = True
    client = _browser(subject, "sid-csrf")
    resp = _post(_logout_token(world, sid="sid-csrf"), client=client)
    assert resp.status_code == 200
    assert not _signed_in(client)


def _without(body, *names):
    return {k: v for k, v in body.items() if k not in names}


def _refusals(world, subject):
    now = int(time.time())
    other = Provider()
    yield "garbage", "not-a-jwt"
    yield "empty", ""
    yield "alg none", f"{_b64({'alg': 'none'})}.{_b64({'iss': ISSUER, 'sub': subject, 'aud': SPEAKR, 'iat': now, 'events': EVENT})}."
    yield "alg HS256", f"{_b64({'alg': 'HS256', 'kid': 'rsa-1'})}.{_b64({'iss': ISSUER, 'sub': subject, 'aud': SPEAKR, 'iat': now, 'events': EVENT})}.c2ln"
    yield "another key", _logout_token(world, key=other.rsa, sub=subject)
    yield "another issuer", _logout_token(world, sub=subject, iss="https://other.example.test")
    yield "another audience", _logout_token(world, sub=subject, aud="another-client")
    yield "audience list without Speakr", _logout_token(world, sub=subject, aud=["a", "b"])
    yield "old iat", _logout_token(world, sub=subject, iat=now - sso_logout.LOGOUT_MAX_AGE - 120)
    yield "future iat", _logout_token(world, sub=subject, iat=now + 600)
    yield "no iat", _logout_token(world, sub=subject, iat=None)
    yield "expired", _logout_token(world, sub=subject, exp=now - 600)
    yield "no events", _logout_token(world, sub=subject, events=None)
    yield "another event", _logout_token(world, sub=subject, events={"http://example.test/event": {}})
    yield "event not an object", _logout_token(world, sub=subject, events={sso_logout.BACKCHANNEL_EVENT: "yes"})
    yield "nonce", _logout_token(world, sub=subject, nonce="n-1")
    yield "neither sid nor sub", _logout_token(world)


def test_each_invalid_token_gets_400_and_ends_nothing(world):
    uid, subject = _person(world)
    client = _browser(subject, "sid-keep")
    for name, token in _refusals(world, subject):
        resp = _post(token)
        assert resp.status_code == 400, name
        assert resp.get_json() == {"error": "invalid_request"}, name
        assert resp.headers["Cache-Control"] == "no-store", name
        assert _signed_in(client), name


def test_sso_off_refuses(world, monkeypatch):
    uid, subject = _person(world)
    monkeypatch.setenv("ENABLE_SSO", "false")
    assert _post(_logout_token(world, sub=subject)).status_code == 400


def test_a_list_audience_with_speakr_and_a_token_with_exp_are_accepted(world):
    uid, subject = _person(world)
    now = int(time.time())
    assert _post(_logout_token(world, sub=subject, aud=["x", SPEAKR], exp=now + 120)).status_code == 200


# --- What ends --------------------------------------------------------------------------

def test_sid_ends_only_the_browser_sessions_of_that_sso_session(world):
    uid, subject = _person(world)
    first = _browser(subject, "sid-one")
    second = _browser(subject, "sid-two")
    with app.app_context():
        start = max_id()
    assert _post(_logout_token(world, sid="sid-one")).status_code == 200
    assert not _signed_in(first)
    assert _signed_in(second)
    with app.app_context():
        rows = rows_after(start, event="auth.sso.backchannel_logout")
        assert [(r.target_user_id, r.details, r.actor_kind) for r in rows] == [
            (uid, {"by_sid": True, "sessions": 1}, "system")]


def test_sid_ends_the_remember_me_cookie_too(world):
    uid, subject = _person(world)
    client = _browser(subject, "sid-remember", remember=True)
    remember = app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
    assert client.get_cookie(remember) is not None
    # The browser closed: only the remember-me cookie is left, and it signs in.
    client.delete_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
    assert _signed_in(client)
    client.delete_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
    assert _post(_logout_token(world, sid="sid-remember")).status_code == 200
    assert not _signed_in(client)


def test_sid_with_the_sub_of_another_account_ends_nothing(world):
    uid, subject = _person(world)
    _other_uid, other_subject = _person(world)
    client = _browser(subject, "sid-mine")
    assert _post(_logout_token(world, sid="sid-mine", sub=other_subject)).status_code == 200
    assert _signed_in(client)
    assert _post(_logout_token(world, sid="sid-mine", sub=subject)).status_code == 200
    assert not _signed_in(client)


def test_sub_alone_ends_every_browser_session_and_keeps_the_api_tokens(world):
    uid, subject = _person(world)
    bound = _browser(subject, "sid-a")
    unbound = _browser(subject, None)
    plain = f"bcl-token-{secrets.token_hex(8)}"
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name="kept"))
        db.session.commit()
        start = max_id()
    assert _post(_logout_token(world, sub=subject)).status_code == 200
    assert not _signed_in(bound) and not _signed_in(unbound)
    resp = app.test_client().get("/api/v1/users/me", headers={"Authorization": f"Bearer {plain}"})
    assert resp.status_code == 200
    with app.app_context():
        rows = rows_after(start, event="auth.sso.backchannel_logout")
        assert [(r.target_user_id, r.details) for r in rows] == [(uid, {"by_sid": False})]


def test_an_unknown_sub_or_sid_is_200_and_changes_nothing(world):
    uid, subject = _person(world)
    client = _browser(subject, "sid-stay")
    assert _post(_logout_token(world, sub="nobody-here")).status_code == 200
    assert _post(_logout_token(world, sid="sid-unknown")).status_code == 200
    assert _signed_in(client)


@pytest.mark.parametrize("claims", [{"sid": "sid-unlinked"}, {}, {"sid": "sid-unlinked", "sub": None}])
def test_a_session_ends_after_the_account_was_unlinked(world, claims):
    uid, subject = _person(world)
    client = _browser(subject, "sid-unlinked")
    with app.app_context():
        user = db.session.get(User, uid)
        user.sso_subject = user.sso_provider = None
        db.session.commit()
        start = max_id()
    assert _signed_in(client)
    assert _post(_logout_token(world, **{"sub": subject, **claims})).status_code == 200
    assert not _signed_in(client)
    with app.app_context():
        rows = rows_after(start, event="auth.sso.backchannel_logout")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (uid, {"by_sid": "sid" in claims, "sessions": 1})]


def test_a_no_sid_session_ends_after_unlink_with_a_sub_only_token(world):
    uid, subject = _person(world)
    with app.app_context():
        user = db.session.get(User, uid)
        user.password = bcrypt.generate_password_hash("Passw0rd-9481!x").decode()
        db.session.commit()
    client = _browser(subject, None)
    with app.app_context():
        assert [r.sid for r in SSOBrowserSession.query.filter_by(user_id=uid).all()] == [""]
    assert client.post("/auth/sso/unlink").status_code == 302
    with app.app_context():
        user = db.session.get(User, uid)
        assert user.sso_subject is None
        assert [r.subject for r in SSOBrowserSession.query.filter_by(user_id=uid).all()] == [subject]
        start = max_id()
    assert _signed_in(client)
    assert _post(_logout_token(world, sub=subject)).status_code == 200
    assert client.get("/api/v1/users/me").status_code == 401
    with app.app_context():
        rows = rows_after(start, event="auth.sso.backchannel_logout")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (uid, {"by_sid": False, "sessions": 1})]


def test_a_sid_logout_does_not_end_a_session_started_without_sid(world):
    uid, subject = _person(world)
    no_sid = _browser(subject, None)
    with_sid = _browser(subject, "sid-matching")
    assert _post(_logout_token(world, sid="sid-other", sub=subject)).status_code == 200
    assert _signed_in(no_sid) and _signed_in(with_sid)
    assert _post(_logout_token(world, sid="sid-matching")).status_code == 200
    assert _signed_in(no_sid)
    assert not _signed_in(with_sid)


def test_an_ended_login_id_stays_ended_when_its_row_is_gone(world):
    """SQLite gives the id of the last removed row to the next one."""
    uid, subject = _person(world)
    client = _browser(subject, "sid-first")
    assert _post(_logout_token(world, sid="sid-first")).status_code == 200
    with app.app_context():
        SSOBrowserSession.query.filter_by(sid="sid-first").delete()
        db.session.commit()
    assert _signed_in(_browser(subject, "sid-second"))
    assert not _signed_in(client)


def test_a_new_sign_in_after_the_logout_works(world):
    uid, subject = _person(world)
    _browser(subject, "sid-again")
    assert _post(_logout_token(world, sid="sid-again")).status_code == 200
    assert _signed_in(_browser(subject, "sid-again"))


def test_a_sign_in_without_sid_creates_a_bound_row_with_empty_sid(world):
    uid, subject = _person(world)
    client = _browser(subject, None)
    with app.app_context():
        rows = SSOBrowserSession.query.filter_by(user_id=uid).all()
        assert [(r.sid, r.subject, r.ended_at) for r in rows] == [("", subject, None)]
        user = db.session.get(User, uid)
        assert sso_logout.binding_is_live(uid, f"s{rows[0].key}")
        expected = f"{uid}:{user.session_version or 0}:s{rows[0].key}"
    with client.session_transaction() as sess:
        assert sess["_user_id"] == expected


def test_a_forged_binding_signs_nobody_in(world):
    uid, subject = _person(world)
    client = _browser(subject, "sid-real")
    with client.session_transaction() as sess:
        parts = sess["_user_id"].split(":")
        assert parts[2].startswith("s")
    with app.app_context():
        user = db.session.get(User, uid)
        version = user.session_version or 0
    for forged in (f"{uid}:{version}:s999999999", f"{uid}:{version}:x1", f"{uid}:{version}:s"):
        with client.session_transaction() as sess:
            sess["_user_id"] = forged
        assert not _signed_in(client), forged


def test_old_rows_are_removed_at_the_next_sign_in(world):
    from datetime import datetime, timedelta
    uid, subject = _person(world)
    with app.app_context():
        old = SSOBrowserSession(user_id=uid, sid="sid-old", created_at=datetime.utcnow() - timedelta(days=400))
        db.session.add(old)
        db.session.commit()
    _browser(subject, "sid-new")
    with app.app_context():
        assert [r.sid for r in SSOBrowserSession.query.filter_by(user_id=uid).all()] == ["sid-new"]


@pytest.mark.parametrize("by", ["the person", "an administrator, for the own account"])
def test_a_password_change_keeps_the_tie_to_the_sso_session(world, by):
    uid, subject = _person(world)
    old, new = "Old-Pass-9481!x", "New-Pass-9481!x"
    with app.app_context():
        user = db.session.get(User, uid)
        user.password = bcrypt.generate_password_hash(old).decode()
        user.is_admin = by != "the person"
        db.session.commit()
    client = _browser(subject, "sid-password")
    other = _browser(subject, "sid-other")
    if by == "the person":
        client.post("/change_password", data={"current_password": old, "new_password": new, "confirm_password": new})
    else:
        assert client.put(f"/admin/users/{uid}", json={"password": new}).status_code == 200
    with app.app_context():
        assert bcrypt.check_password_hash(db.session.get(User, uid).password, new)
    assert _signed_in(client) and not _signed_in(other)
    assert _post(_logout_token(world, sid="sid-password")).status_code == 200
    assert not _signed_in(client)


def test_only_refused_tokens_count_toward_the_rate_limit():
    """RATELIMIT_ENABLED is false under test, so the route runs on an app of its
    own, whose limiter counts in memory. One test only: the route keeps the
    limiter it was first called with."""
    from flask import Flask
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    from src.api.auth import sso_backchannel_logout
    small = Flask("sso-logout-limiter")
    limiter = Limiter(get_remote_address, app=small, storage_uri="memory://")
    small.add_url_rule(URL, view_func=sso_backchannel_logout, methods=["POST"])

    def verify(value):
        if value != "valid":
            raise sso_logout.LogoutRejected("test")
        return {}

    with patch("src.api.auth.limiter", limiter), patch.object(sso_logout, "verify_logout_token", verify), \
            patch.object(sso_logout, "logout"):
        client = small.test_client()
        assert {client.post(URL, data={"logout_token": "valid"}).status_code for _ in range(70)} == {200}
        codes = [client.post(URL, data={"logout_token": "no"}).status_code for _ in range(62)]
    assert codes == [400] * 60 + [429] * 2
