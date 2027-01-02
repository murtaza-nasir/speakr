#!/usr/bin/env python3
"""Tests for src/auth/sso.py — SSO/OIDC sign-in and auto-provisioning.

This module has zero prior coverage and is high-risk: a bug here can mean
account takeover (linking an SSO identity to the wrong local user) or
unauthorized auto-provisioning (creating accounts for disallowed domains).

Functions covered:
  - _str_to_bool
  - get_sso_config / is_sso_enabled  (env-driven, read live per call)
  - is_domain_allowed
  - _sanitize_username
  - generate_unique_username  (DB-backed: collision suffixing)
  - create_or_update_sso_user (DB-backed: create / link / dedup / authz)

Run (pytest, isolated temp DB from conftest.py):
    HOME=/tmp /tmp/speakr_testvenv/bin/python -m pytest tests/test_sso.py -q
"""

import os
import sys
import uuid
import contextlib
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import User  # noqa: E402
from src.auth import sso  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Env vars get_sso_config() reads. We snapshot/restore these around each test
# so the suite stays isolated and tests can set them freely.
_SSO_ENV_KEYS = [
    "ENABLE_SSO", "SSO_PROVIDER_NAME", "SSO_CLIENT_ID", "SSO_CLIENT_SECRET",
    "SSO_DISCOVERY_URL", "SSO_REDIRECT_URI", "SSO_AUTO_REGISTER",
    "SSO_ALLOWED_DOMAINS", "SSO_DEFAULT_USERNAME_CLAIM",
    "SSO_DEFAULT_NAME_CLAIM", "SSO_DISABLE_PASSWORD_LOGIN",
    "SSO_REQUIRE_VERIFIED_EMAIL", "SSO_EXPECTED_ISSUER", "SSO_RELINK_BY_EMAIL",
]


@contextlib.contextmanager
def env(**overrides):
    """Temporarily set/unset SSO env vars; restore exactly on exit.

    Pass a value to set it; pass None to ensure the var is unset.
    """
    saved = {k: os.environ.get(k) for k in _SSO_ENV_KEYS}
    try:
        for k, v in overrides.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old


@pytest.fixture
def app_ctx():
    with app.app_context():
        yield


@pytest.fixture
def cleanup_users(app_ctx):
    """Track usernames/emails/subjects created in a test and delete them after."""
    created = {"usernames": set(), "emails": set(), "subjects": set()}
    yield created
    q = User.query.filter(
        db.or_(
            User.username.in_(created["usernames"] or [""]),
            User.email.in_(created["emails"] or [""]),
            User.sso_subject.in_(created["subjects"] or [""]),
        )
    )
    for u in q.all():
        db.session.delete(u)
    db.session.commit()


def _mk_user(cleanup, username=None, email=None, sso_subject=None, password="x",
             sso_provider=None, sso_issuer=None, sso_object_id=None):
    username = username or ("u_" + uuid.uuid4().hex[:14])
    email = email or (uuid.uuid4().hex[:10] + "@example.com")
    u = User(username=username, email=email, password=password, sso_subject=sso_subject,
             sso_provider=sso_provider, sso_issuer=sso_issuer, sso_object_id=sso_object_id)
    db.session.add(u)
    db.session.commit()
    cleanup["usernames"].add(username)
    cleanup["emails"].add(email)
    if sso_subject:
        cleanup["subjects"].add(sso_subject)
    return u


# ---------------------------------------------------------------------------
# _str_to_bool
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("true", True), ("True", True), ("TRUE", True),
    ("false", False), ("0", False), ("1", False), ("yes", False),
    ("", False), (None, False),
])
def test_str_to_bool(value, expected):
    assert sso._str_to_bool(value) is expected


# ---------------------------------------------------------------------------
# get_sso_config / is_sso_enabled — read env live per call
# ---------------------------------------------------------------------------

def test_get_sso_config_reads_env_live_per_call():
    with env(SSO_PROVIDER_NAME="Okta", ENABLE_SSO="true"):
        cfg1 = sso.get_sso_config()
        assert cfg1["provider_name"] == "Okta"
        assert cfg1["enabled"] is True
        # mutate env after first read; a fresh call must reflect it (no caching)
        os.environ["SSO_PROVIDER_NAME"] = "Keycloak"
        os.environ["ENABLE_SSO"] = "false"
        cfg2 = sso.get_sso_config()
        assert cfg2["provider_name"] == "Keycloak"
        assert cfg2["enabled"] is False


def test_get_sso_config_defaults():
    with env(SSO_PROVIDER_NAME=None, SSO_DEFAULT_USERNAME_CLAIM=None,
             SSO_DEFAULT_NAME_CLAIM=None, ENABLE_SSO=None, SSO_AUTO_REGISTER=None):
        cfg = sso.get_sso_config()
        assert cfg["provider_name"] == "SSO"
        assert cfg["username_claim"] == "preferred_username"
        assert cfg["name_claim"] == "name"
        assert cfg["enabled"] is False
        # SSO_AUTO_REGISTER defaults to "true"
        assert cfg["auto_register"] is True


def test_is_sso_enabled_requires_all_fields():
    full = dict(
        ENABLE_SSO="true", SSO_CLIENT_ID="cid", SSO_CLIENT_SECRET="secret",
        SSO_DISCOVERY_URL="https://idp/.well-known/openid-configuration",
        SSO_REDIRECT_URI="https://app/callback",
    )
    with env(**full):
        assert sso.is_sso_enabled() is True

    # Disabled flag → False even when everything else present
    with env(**{**full, "ENABLE_SSO": "false"}):
        assert sso.is_sso_enabled() is False

    # Missing client secret → False
    with env(**{**full, "SSO_CLIENT_SECRET": None}):
        assert sso.is_sso_enabled() is False

    # Missing discovery url → False
    with env(**{**full, "SSO_DISCOVERY_URL": None}):
        assert sso.is_sso_enabled() is False


# ---------------------------------------------------------------------------
# is_domain_allowed
# ---------------------------------------------------------------------------

def test_is_domain_allowed_none_and_malformed_email():
    with env(SSO_ALLOWED_DOMAINS="example.com"):
        assert sso.is_domain_allowed(None) is False
        assert sso.is_domain_allowed("") is False
        # no "@" → not allowed
        assert sso.is_domain_allowed("not-an-email") is False


def test_is_domain_allowed_empty_allowlist_allows_all():
    # Unset → no restriction
    with env(SSO_ALLOWED_DOMAINS=None):
        assert sso.is_domain_allowed("anyone@anywhere.com") is True
    # Empty string → no restriction
    with env(SSO_ALLOWED_DOMAINS=""):
        assert sso.is_domain_allowed("anyone@anywhere.com") is True
    # Whitespace/commas only → parses to empty allowed list → allow all
    with env(SSO_ALLOWED_DOMAINS="  , , "):
        assert sso.is_domain_allowed("anyone@anywhere.com") is True


def test_is_domain_allowed_matches_listed_domain_case_insensitively():
    with env(SSO_ALLOWED_DOMAINS="Example.com, Corp.io"):
        assert sso.is_domain_allowed("alice@example.com") is True
        assert sso.is_domain_allowed("BOB@EXAMPLE.COM") is True
        assert sso.is_domain_allowed("carol@corp.io") is True


def test_is_domain_allowed_rejects_unlisted_domain():
    with env(SSO_ALLOWED_DOMAINS="example.com"):
        assert sso.is_domain_allowed("mallory@evil.com") is False
        # the listed domain appearing only in the local part must NOT pass
        assert sso.is_domain_allowed("example.com@evil.com") is False


def test_is_domain_allowed_subdomain_is_not_implied():
    # The code does an exact membership test on the full domain after the last
    # "@", so a subdomain of an allowed domain is NOT automatically allowed.
    with env(SSO_ALLOWED_DOMAINS="example.com"):
        assert sso.is_domain_allowed("alice@eng.example.com") is False
    # But listing the subdomain explicitly works.
    with env(SSO_ALLOWED_DOMAINS="eng.example.com"):
        assert sso.is_domain_allowed("alice@eng.example.com") is True


def test_is_domain_allowed_uses_last_at_for_domain():
    # rsplit("@", 1) → an address with two "@" is rejected (len(parts)!=2 only
    # when there's no "@"; with two "@", rsplit limits to 1 split so the domain
    # is what's after the LAST "@"). Verify that real behavior.
    with env(SSO_ALLOWED_DOMAINS="example.com"):
        # "a@b@example.com" → domain "example.com" → allowed
        assert sso.is_domain_allowed("a@b@example.com") is True
        # "a@b@evil.com" → domain "evil.com" → rejected
        assert sso.is_domain_allowed("a@b@evil.com") is False


# ---------------------------------------------------------------------------
# _sanitize_username
# ---------------------------------------------------------------------------

def test_sanitize_username_keeps_allowed_chars():
    assert sso._sanitize_username("john.doe_1-2") == "john.doe_1-2"


def test_sanitize_username_strips_disallowed_chars():
    assert sso._sanitize_username("john@doe.com") == "johndoe.com"
    assert sso._sanitize_username("a b c!#$%") == "abc"
    # unicode / spaces stripped
    assert sso._sanitize_username("Renée Müller") == "ReneMller"


def test_sanitize_username_empty_falls_back_to_user():
    assert sso._sanitize_username("") == "user"
    assert sso._sanitize_username(None) == "user"
    # all-disallowed → stripped to empty → "user"
    assert sso._sanitize_username("!!!@@@###") == "user"


# ---------------------------------------------------------------------------
# generate_unique_username  (DB-backed)
# ---------------------------------------------------------------------------

def test_generate_unique_username_no_collision_returns_sanitized_base(cleanup_users):
    base = "uniq" + uuid.uuid4().hex[:8]
    got = sso.generate_unique_username(base + "@x.com")
    assert got == (base + "x.com")[:20]


def test_generate_unique_username_none_falls_back_to_user(cleanup_users):
    # If "user" itself is free this returns "user"; if taken it suffixes. Either
    # way it must start with the sanitized "user" base.
    got = sso.generate_unique_username(None)
    assert got == "user" or got.startswith("user")


def test_generate_unique_username_appends_suffix_on_collision(cleanup_users):
    base = "coll" + uuid.uuid4().hex[:6]   # < 18 chars, no truncation games
    # Occupy the base username.
    _mk_user(cleanup_users, username=base)
    got = sso.generate_unique_username(base)
    assert got != base
    assert got == f"{base}01"
    # Register so the next call must skip to 02.
    _mk_user(cleanup_users, username=got)
    got2 = sso.generate_unique_username(base)
    assert got2 == f"{base}02"


def test_generate_unique_username_result_is_actually_unique(cleanup_users):
    base = "x" + uuid.uuid4().hex[:6]
    _mk_user(cleanup_users, username=base)
    got = sso.generate_unique_username(base)
    # Must not collide with an existing row.
    assert User.query.filter_by(username=got).first() is None


# ---------------------------------------------------------------------------
# create_or_update_sso_user  (DB-backed) — the high-risk surface
# ---------------------------------------------------------------------------

def _track(cleanup, user):
    cleanup["usernames"].add(user.username)
    cleanup["emails"].add(user.email)
    if user.sso_subject:
        cleanup["subjects"].add(user.sso_subject)


@contextlib.contextmanager
def _registration_requires_approval(on):
    """Save the hot setting for the block, then put the row back."""
    from src.models import SystemSetting
    from src.utils import system_settings
    row = SystemSetting.query.filter_by(key='registration_requires_approval').first()
    saved = row.value if row else None
    system_settings.save('registration_requires_approval', 'true' if on else 'false')
    try:
        yield
    finally:
        system_settings.save('registration_requires_approval', saved)


def test_create_requires_sub(cleanup_users):
    with env(SSO_ALLOWED_DOMAINS=None):
        with pytest.raises(ValueError):
            sso.create_or_update_sso_user({"email": "noone@example.com"})


def test_create_new_user_from_claims(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    email = "new" + uuid.uuid4().hex[:8] + "@example.com"
    preferred = "pref" + uuid.uuid4().hex[:6]
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
             SSO_DEFAULT_USERNAME_CLAIM="preferred_username",
             SSO_DEFAULT_NAME_CLAIM="name", SSO_AUTO_REGISTER="true"):
        user = sso.create_or_update_sso_user({
            "sub": sub, "email": email, "email_verified": True,
            "preferred_username": preferred, "name": "Alice Example",
        })
        _track(cleanup_users, user)
        assert user.id is not None
        assert user.sso_subject == sub
        assert user.sso_provider == "Keycloak"
        assert user.email == email
        assert user.name == "Alice Example"
        assert user.username == preferred[:20]
        # SSO users have no local password.
        assert user.password is None


@pytest.mark.parametrize("on, expected", [(True, False), (False, True)],
                         ids=["approval required", "no approval required"])
def test_new_sso_user_is_stamped_approved_by_the_setting(cleanup_users, on, expected):
    """REGISTRATION_REQUIRES_APPROVAL on: a newly provisioned SSO account is
    pending (approved False); off: it is approved at once."""
    sub = "sub-" + uuid.uuid4().hex
    email = "stamp" + uuid.uuid4().hex[:8] + "@example.com"
    preferred = "stamp" + uuid.uuid4().hex[:6]
    with _registration_requires_approval(on), env(
            SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
            SSO_DEFAULT_USERNAME_CLAIM="preferred_username",
            SSO_DEFAULT_NAME_CLAIM="name", SSO_AUTO_REGISTER="true"):
        user = sso.create_or_update_sso_user({
            "sub": sub, "email": email, "email_verified": True,
            "preferred_username": preferred, "name": "Stamp Test",
        })
        _track(cleanup_users, user)
        db.session.refresh(user)
        assert user.approved is expected


def test_second_call_same_subject_updates_not_duplicates(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    email = "dup" + uuid.uuid4().hex[:8] + "@example.com"
    with env(SSO_ALLOWED_DOMAINS=None, SSO_DEFAULT_NAME_CLAIM="name"):
        u1 = sso.create_or_update_sso_user({"sub": sub, "email": email, "email_verified": True, "name": "First"})
        _track(cleanup_users, u1)
        first_id = u1.id
        # Second call, same subject, changed name → updates the same row.
        u2 = sso.create_or_update_sso_user({"sub": sub, "email": email, "email_verified": True, "name": "Second"})
        _track(cleanup_users, u2)
        assert u2.id == first_id
        assert u2.name == "Second"
        assert User.query.filter_by(sso_subject=sub).count() == 1


def test_existing_email_user_gets_sso_linked(cleanup_users):
    # A pre-existing password user with this email should be LINKED to the SSO
    # identity rather than having a duplicate account created.
    email = "link" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, password="hashed")
    existing_id = existing.id
    sub = "sub-" + uuid.uuid4().hex
    cleanup_users["subjects"].add(sub)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak"):
        linked = sso.create_or_update_sso_user({"sub": sub, "email": email, "email_verified": True, "name": "Linked"})
        assert linked.id == existing_id
        assert linked.sso_subject == sub
        assert linked.sso_provider == "Keycloak"
        assert User.query.filter_by(email=email).count() == 1


@pytest.mark.parametrize('allowed_domains, auto_register, email', [
    pytest.param("example.com", "true", "attacker@evil.com", id='disallowed domain'),
    pytest.param(None, "false", "newbie@example.com", id='auto register disabled'),
])
def test_a_new_user_is_refused(cleanup_users, allowed_domains, auto_register, email):
    sub = "sub-" + uuid.uuid4().hex
    with env(SSO_ALLOWED_DOMAINS=allowed_domains, SSO_AUTO_REGISTER=auto_register):
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user({
                "sub": sub, "email": email, "name": "Mallory",
            })
    # No account should have been provisioned.
    assert User.query.filter_by(sso_subject=sub).first() is None


def test_auto_register_disabled_still_allows_known_subject(cleanup_users):
    # Existing SSO user (known subject) must still be able to log in even when
    # auto-registration is turned off.
    sub = "sub-" + uuid.uuid4().hex
    email = "known" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=sub, password=None)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_AUTO_REGISTER="false", SSO_DEFAULT_NAME_CLAIM="name"):
        user = sso.create_or_update_sso_user({"sub": sub, "email": email, "name": "Known"})
        assert user.id == existing.id
        assert user.name == "Known"


def test_username_claim_is_respected(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    upn = "upn" + uuid.uuid4().hex[:6]
    with env(SSO_ALLOWED_DOMAINS=None, SSO_DEFAULT_USERNAME_CLAIM="upn"):
        user = sso.create_or_update_sso_user({
            "sub": sub, "email": "claimuser@example.com", "email_verified": True,
            "upn": upn, "preferred_username": "should-not-be-used",
        })
        _track(cleanup_users, user)
        assert user.username == upn[:20]


def test_username_falls_back_to_email_localpart(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    local = "local" + uuid.uuid4().hex[:6]
    with env(SSO_ALLOWED_DOMAINS=None):
        # No username claim provided → use email local part.
        user = sso.create_or_update_sso_user({"sub": sub, "email": f"{local}@example.com", "email_verified": True})
        _track(cleanup_users, user)
        assert user.username == local[:20]


def test_no_email_uses_placeholder(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    with env(SSO_ALLOWED_DOMAINS="example.com"):
        # No email claim at all → domain check is skipped, placeholder email set.
        user = sso.create_or_update_sso_user({"sub": sub, "preferred_username": "noemail" + sub[:6]})
        _track(cleanup_users, user)
        assert user.email == f"{sub}@placeholder.local"


# ---------------------------------------------------------------------------
# SSO_REQUIRE_VERIFIED_EMAIL (secure by default; opt out for a trusted IdP)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False),
    ("true", True), ("True", True), ("1", True), ("yes", True),
    ("false", False), ("no", False), ("", False), (None, False), (0, False),
])
def test_claim_is_truthy(value, expected):
    assert sso._claim_is_truthy(value) is expected


def test_require_verified_email_defaults_on_and_refuses_unverified(cleanup_users):
    """Secure default (flag unset = on): an SSO login with an absent/unverified
    email_verified claim is refused before it can link to an existing-by-email
    account, preventing takeover (GHSA-w4q5-3526-j82j)."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL=None):
        existing = _mk_user(cleanup_users, email="legacy@example.com")
        assert existing.sso_subject is None
        sub = "sub-" + uuid.uuid4().hex[:10]
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user({"sub": sub, "email": "legacy@example.com"})
        # The existing account was NOT linked to the unverified SSO identity.
        db.session.refresh(existing)
        assert existing.sso_subject is None


def test_require_verified_email_on_rejects_unverified_link(cleanup_users):
    """Flag on: linking to an existing account by an UNVERIFIED email is refused
    (the account-takeover vector), and the existing account is left untouched."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL="true"):
        existing = _mk_user(cleanup_users, email="victim@example.com")
        sub = "sub-" + uuid.uuid4().hex[:10]
        for claims in (
            {"sub": sub, "email": "victim@example.com"},                       # absent
            {"sub": sub, "email": "victim@example.com", "email_verified": False},
            {"sub": sub, "email": "victim@example.com", "email_verified": "false"},
        ):
            with pytest.raises(PermissionError):
                sso.create_or_update_sso_user(claims)
        db.session.expire_all()
        # The existing account was NOT hijacked.
        refreshed = db.session.get(User, existing.id)
        assert refreshed.sso_subject is None


def test_require_verified_email_on_allows_verified_link(cleanup_users):
    """Flag on + email_verified true (bool or string): linking proceeds."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL="true"):
        existing = _mk_user(cleanup_users, email="ok@example.com")
        sub = "sub-" + uuid.uuid4().hex[:10]
        user = sso.create_or_update_sso_user(
            {"sub": sub, "email": "ok@example.com", "email_verified": True}
        )
        _track(cleanup_users, user)
        assert user.id == existing.id
        assert user.sso_subject == sub


def test_require_verified_email_on_rejects_new_user_with_unverified_email(cleanup_users):
    """Flag on: provisioning a NEW account with an unverified email is refused
    too (no account is created)."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL="true"):
        sub = "sub-" + uuid.uuid4().hex[:10]
        email = uuid.uuid4().hex[:10] + "@example.com"
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user({"sub": sub, "email": email, "email_verified": False})
        assert User.query.filter_by(sso_subject=sub).first() is None


def test_require_verified_email_on_does_not_affect_already_linked_subject(cleanup_users):
    """Flag on: a user already linked by subject keeps logging in even if the
    IdP omits email_verified (no email trust is involved on that path)."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL="true"):
        sub = "sub-" + uuid.uuid4().hex[:10]
        linked = _mk_user(cleanup_users, email="linked@example.com", sso_subject=sub)
        user = sso.create_or_update_sso_user({"sub": sub, "email": "linked@example.com"})
        _track(cleanup_users, user)
        assert user.id == linked.id


def test_require_verified_email_on_allows_no_email_claim(cleanup_users):
    """Flag on: a login with no email claim is unaffected (nothing to verify);
    a placeholder email is assigned as before."""
    with env(SSO_ALLOWED_DOMAINS=None, SSO_REQUIRE_VERIFIED_EMAIL="true"):
        sub = "sub-" + uuid.uuid4().hex[:10]
        user = sso.create_or_update_sso_user({"sub": sub, "preferred_username": "noemail" + sub[:6]})
        _track(cleanup_users, user)
        assert user.email == f"{sub}@placeholder.local"


# ---------------------------------------------------------------------------
# resolve_userinfo (#377: ID token claims short-circuited the UserInfo endpoint)
# ---------------------------------------------------------------------------

class _FakeOAuth:
    """Stand-in for the Authlib registry: oauth.sso.userinfo(token=...)."""

    class _Sso:
        def __init__(self, result):
            self._result = result
            self.calls = 0

        def userinfo(self, token=None):
            self.calls += 1
            if isinstance(self._result, Exception):
                raise self._result
            return self._result

    def __init__(self, result):
        self.sso = self._Sso(result)


def test_resolve_userinfo_fetches_endpoint_when_id_token_lacks_claims(app_ctx):
    """ID token with only sub/iss/aud must not short-circuit the endpoint."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "abc", "email": "a@b.co", "name": "Ann", "preferred_username": "ann"})
        token = {"userinfo": {"sub": "abc", "iss": "https://idp", "aud": "client"}}
        claims = sso.resolve_userinfo(oauth, token)
        assert oauth.sso.calls == 1
        assert claims["email"] == "a@b.co"
        assert claims["name"] == "Ann"
        assert claims["preferred_username"] == "ann"


def test_resolve_userinfo_skips_endpoint_when_id_token_complete(app_ctx):
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        full = {"sub": "abc", "email": "a@b.co", "name": "Ann", "preferred_username": "ann"}
        oauth = _FakeOAuth(RuntimeError("endpoint should not be called"))
        claims = sso.resolve_userinfo(oauth, {"userinfo": full})
        assert oauth.sso.calls == 0
        assert claims == full


def test_resolve_userinfo_endpoint_failure_falls_back_to_id_token(app_ctx):
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth(RuntimeError("boom"))
        idt = {"sub": "abc", "email": "a@b.co"}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert oauth.sso.calls == 1
        assert claims == idt


def test_resolve_userinfo_rejects_endpoint_claims_on_sub_mismatch(app_ctx):
    """OIDC Core 5.3.2: endpoint sub must match ID token sub."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "EVIL", "email": "evil@b.co"})
        idt = {"sub": "abc"}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert claims == idt


def test_resolve_userinfo_id_token_claims_survive_merge(app_ctx):
    """Endpoint claims overlay, but claims absent from the endpoint are kept."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "abc", "email": "new@b.co", "name": None})
        idt = {"sub": "abc", "email_verified": True, "name": "From IDT"}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert claims["email"] == "new@b.co"
        assert claims["email_verified"] is True
        assert claims["name"] == "From IDT"  # None from endpoint must not clobber


def test_id_token_email_verified_wins_over_userinfo(app_ctx):
    """ID-token ``email_verified: false`` must not be elevated by UserInfo."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "abc", "email": "a@b.co", "email_verified": True})
        idt = {"sub": "abc", "email_verified": False}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert claims["email_verified"] is False


def test_userinfo_fills_missing_fields_from_id_token(app_ctx):
    """UserInfo supplements claims absent from the ID token only."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth(
            {"sub": "abc", "email": "endpoint@b.co", "name": "Ann", "preferred_username": "ann"}
        )
        idt = {"sub": "abc", "email": "id-token@b.co"}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert claims["email"] == "id-token@b.co"
        assert claims["name"] == "Ann"
        assert claims["preferred_username"] == "ann"


def test_empty_id_token_claim_is_filled_from_userinfo(app_ctx):
    """An empty string in the ID token is what starts the UserInfo call, so
    it must not hide the value that call returns."""
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "abc", "email": "a@b.co", "name": "Ann", "preferred_username": "ann"})
        idt = {"sub": "abc", "email": "", "name": "", "preferred_username": "ann", "email_verified": False}
        claims = sso.resolve_userinfo(oauth, {"userinfo": idt})
        assert oauth.sso.calls == 1
        assert claims["email"] == "a@b.co" and claims["name"] == "Ann"
        assert claims["email_verified"] is False


def test_verified_email_required_blocks_userinfo_overlay_unverified(cleanup_users):
    """With require_verified_email, an ID-token false blocks linking even
    when the UserInfo endpoint claims true for the same sub."""
    with env(
        SSO_ALLOWED_DOMAINS=None,
        SSO_REQUIRE_VERIFIED_EMAIL="true",
        SSO_DEFAULT_USERNAME_CLAIM=None,
        SSO_DEFAULT_NAME_CLAIM=None,
    ):
        existing = _mk_user(cleanup_users, email="victim-overlay@example.com")
        sub = "sub-" + uuid.uuid4().hex[:10]
        cleanup_users["subjects"].add(sub)
        oauth = _FakeOAuth(
            {"sub": sub, "email": "victim-overlay@example.com", "email_verified": True}
        )
        idt = {"sub": sub, "email": "victim-overlay@example.com", "email_verified": False}
        merged = sso.resolve_userinfo(oauth, {"userinfo": idt})
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user(merged)
        db.session.expire_all()
        refreshed = db.session.get(User, existing.id)
        assert refreshed.sso_subject is None


def test_resolve_userinfo_no_id_token_claims_uses_endpoint(app_ctx):
    with env(SSO_DEFAULT_USERNAME_CLAIM=None, SSO_DEFAULT_NAME_CLAIM=None):
        oauth = _FakeOAuth({"sub": "abc", "email": "a@b.co"})
        claims = sso.resolve_userinfo(oauth, {})
        assert claims == {"sub": "abc", "email": "a@b.co"}


# ---------------------------------------------------------------------------
# SSO identity: provider and issuer
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("https://idp.example/", "https://idp.example"),
    ("  https://idp.example/// ", "https://idp.example"),
    ("https://idp.example/path/", "https://idp.example/path"),
    ("", None), ("   ", None), ("/", None), (None, None), (5, None),
])
def test_normalize_issuer(value, expected):
    assert sso.normalize_issuer(value) == expected


def test_resolve_sso_issuer_prefers_claims_then_expected_then_discovery(monkeypatch):
    from src.auth import sso_access_tokens as sat

    def no_network(url):
        raise AssertionError("resolve_sso_issuer must not fetch discovery")

    monkeypatch.setattr(sat, "_http_get_json", no_network)
    monkeypatch.setattr(sat, "_cache", {
        "discovery": None, "discovery_url": None, "discovery_at": 0.0,
        "jwks": None, "jwks_uri": None, "jwks_at": 0.0, "jwks_forced_at": 0.0,
    })
    url = "https://idp.example/.well-known/openid-configuration"
    cfg = {"expected_issuer": "https://expected.example/", "discovery_url": url}

    assert sso.resolve_sso_issuer({"iss": " https://claims.example/ "}, cfg) == "https://claims.example"
    assert sso.resolve_sso_issuer({}, cfg) == "https://expected.example"

    derived = {"expected_issuer": None, "discovery_url": url}
    assert sso.resolve_sso_issuer({}, derived) == "https://idp.example"

    monkeypatch.setattr(sat, "_cache", {
        "discovery": {"issuer": "https://cached.example/"},
        "discovery_url": url, "discovery_at": 0.0,
        "jwks": None, "jwks_uri": None, "jwks_at": 0.0, "jwks_forced_at": 0.0,
    })
    assert sso.resolve_sso_issuer(None, derived) == "https://cached.example"
    assert sso.resolve_sso_issuer({}, {"expected_issuer": None,
                                       "discovery_url": "https://idp.example/custom"}) is None


def test_create_new_user_stores_provider_and_issuer(cleanup_users):
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
             SSO_EXPECTED_ISSUER="https://expected.example/", SSO_RELINK_BY_EMAIL=None):
        claimed = sso.create_or_update_sso_user({
            "sub": "sub-" + uuid.uuid4().hex,
            "email": "claimed" + uuid.uuid4().hex[:8] + "@example.com",
            "email_verified": True,
            "iss": "https://claims.example/",
        })
        _track(cleanup_users, claimed)
        configured = sso.create_or_update_sso_user({
            "sub": "sub-" + uuid.uuid4().hex,
            "email": "configured" + uuid.uuid4().hex[:8] + "@example.com",
            "email_verified": True,
        })
        _track(cleanup_users, configured)
    assert (claimed.sso_provider, claimed.sso_issuer) == ("Keycloak", "https://claims.example")
    assert (configured.sso_provider, configured.sso_issuer) == ("Keycloak", "https://expected.example")


@pytest.mark.parametrize("existing_provider, existing_issuer, provider, issuer, verified", [
    ("Keycloak", "https://issuer-a.example", "Okta", "https://issuer-a.example", True),
    ("Keycloak", "https://issuer-a.example", "Okta", "https://issuer-a.example", False),
    ("Keycloak", "https://issuer-a.example", "Keycloak", "https://issuer-b.example", True),
    ("Keycloak", "https://issuer-a.example", "Keycloak", "https://issuer-b.example", False),
])
def test_mismatched_provider_or_issuer_subject_collision_is_refused(
        cleanup_users, existing_provider, existing_issuer, provider, issuer, verified):
    from src.utils.localization import translate
    sub = "sub-" + uuid.uuid4().hex
    email = "owner" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=sub,
                        sso_provider=existing_provider, sso_issuer=existing_issuer,
                        password="hashed")
    with env(SSO_ALLOWED_DOMAINS=None, SSO_AUTO_REGISTER="true", SSO_PROVIDER_NAME=provider,
             SSO_EXPECTED_ISSUER=issuer, SSO_RELINK_BY_EMAIL=None):
        with mock.patch.object(app.logger, "warning") as warning:
            with pytest.raises(PermissionError) as exc:
                sso.create_or_update_sso_user({
                    "sub": sub, "email": email, "email_verified": verified,
                    "iss": issuer, "name": "Intruder",
                })
    warning.assert_called_once()
    assert "another provider or issuer" in warning.call_args[0][0]
    assert str(exc.value) == translate("server.sso.linkedToOtherIdentity")
    db.session.expire_all()
    after = db.session.get(User, existing.id)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject,
            after.email, after.name, after.password) == (
        existing_provider, existing_issuer, sub, email, None, "hashed")


def test_relink_by_email_does_not_move_an_account_with_another_address(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    email = "owner" + uuid.uuid4().hex[:8] + "@example.com"
    other_email = "other" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=sub,
                        sso_provider="Keycloak", sso_issuer="https://issuer-a.example")
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Okta",
             SSO_EXPECTED_ISSUER="https://issuer-b.example", SSO_RELINK_BY_EMAIL="true"):
        with mock.patch.object(app.logger, "warning") as warning:
            with pytest.raises(PermissionError):
                sso.create_or_update_sso_user({
                    "sub": sub, "email": other_email, "email_verified": True,
                })
    warning.assert_called_once()
    db.session.expire_all()
    after = db.session.get(User, existing.id)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject) == (
        "Keycloak", "https://issuer-a.example", sub)
    assert User.query.filter_by(email=other_email).first() is None


def test_legacy_account_without_issuer_matches_provider_and_is_backfilled(cleanup_users):
    sub = "sub-" + uuid.uuid4().hex
    email = "legacy" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=sub,
                        sso_provider="Keycloak", sso_issuer=None, password=None)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
             SSO_EXPECTED_ISSUER="https://issuer-a.example/", SSO_RELINK_BY_EMAIL=None):
        user = sso.create_or_update_sso_user({
            "sub": sub, "email": email, "iss": "https://issuer-a.example/", "name": "Updated",
        })
        _track(cleanup_users, user)
    assert user.id == existing.id
    assert user.sso_provider == "Keycloak"
    assert user.sso_issuer == "https://issuer-a.example"
    assert user.name == "Updated"
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
             SSO_EXPECTED_ISSUER="https://issuer-b.example", SSO_RELINK_BY_EMAIL=None):
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user({
                "sub": sub, "email": email, "iss": "https://issuer-b.example",
            })
    db.session.expire_all()
    assert db.session.get(User, existing.id).sso_issuer == "https://issuer-a.example"


def test_relink_by_email_updates_identity_and_clears_stale_object_id(cleanup_users):
    old_sub = "old-" + uuid.uuid4().hex
    new_sub = "new-" + uuid.uuid4().hex
    email = "relink" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=old_sub,
                        sso_provider="Keycloak", sso_issuer="https://old.example",
                        sso_object_id=f"tenant-{uuid.uuid4().hex}:object-1", password=None)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Okta", SSO_AUTO_REGISTER="true",
             SSO_EXPECTED_ISSUER="https://new.example/", SSO_RELINK_BY_EMAIL="true"):
        user = sso.create_or_update_sso_user({
            "sub": new_sub, "email": email, "email_verified": True,
        })
        _track(cleanup_users, user)
    assert user.id == existing.id
    assert (user.sso_provider, user.sso_issuer, user.sso_subject, user.sso_object_id) == (
        "Okta", "https://new.example", new_sub, None)


def test_relink_by_email_still_requires_a_verified_email(cleanup_users):
    old_sub = "old-" + uuid.uuid4().hex
    new_sub = "new-" + uuid.uuid4().hex
    email = "unverified" + uuid.uuid4().hex[:8] + "@example.com"
    object_id = f"tenant-{uuid.uuid4().hex}:object-1"
    existing = _mk_user(cleanup_users, email=email, sso_subject=old_sub,
                        sso_provider="Keycloak", sso_issuer="https://old.example",
                        sso_object_id=object_id)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Okta",
             SSO_EXPECTED_ISSUER="https://new.example", SSO_RELINK_BY_EMAIL="true",
             SSO_REQUIRE_VERIFIED_EMAIL="true"):
        with pytest.raises(PermissionError):
            sso.create_or_update_sso_user({
                "sub": new_sub, "email": email, "email_verified": False,
            })
    db.session.expire_all()
    after = db.session.get(User, existing.id)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject, after.sso_object_id) == (
        "Keycloak", "https://old.example", old_sub, object_id)


def test_same_entra_object_id_relinks_a_new_subject_for_the_same_provider_and_issuer(cleanup_users):
    tid, oid = "tenant-" + uuid.uuid4().hex, "object-" + uuid.uuid4().hex
    old_sub, new_sub = "old-" + uuid.uuid4().hex, "new-" + uuid.uuid4().hex
    email = "entra" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=old_sub,
                        sso_provider="Keycloak", sso_issuer="https://issuer.example",
                        sso_object_id=f"{tid}:{oid}", password=None)
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME="Keycloak",
             SSO_EXPECTED_ISSUER="https://issuer.example", SSO_RELINK_BY_EMAIL=None):
        user = sso.create_or_update_sso_user({
            "sub": new_sub, "email": email, "email_verified": True,
            "iss": "https://issuer.example", "tid": tid, "oid": oid,
        })
        _track(cleanup_users, user)
    assert user.id == existing.id
    assert user.sso_subject == new_sub
    assert (user.sso_provider, user.sso_issuer, user.sso_object_id) == (
        "Keycloak", "https://issuer.example", f"{tid}:{oid}")


@pytest.mark.parametrize("provider, issuer", [
    ("Okta", "https://issuer.example"),
    ("Keycloak", "https://other-issuer.example"),
])
def test_same_entra_object_id_is_not_same_person_for_another_provider_or_issuer(
        cleanup_users, provider, issuer):
    tid, oid = "tenant-" + uuid.uuid4().hex, "object-" + uuid.uuid4().hex
    old_sub, new_sub = "old-" + uuid.uuid4().hex, "new-" + uuid.uuid4().hex
    email = "entra-mismatch" + uuid.uuid4().hex[:8] + "@example.com"
    existing = _mk_user(cleanup_users, email=email, sso_subject=old_sub,
                        sso_provider="Keycloak", sso_issuer="https://issuer.example",
                        sso_object_id=f"{tid}:{oid}")
    with env(SSO_ALLOWED_DOMAINS=None, SSO_PROVIDER_NAME=provider,
             SSO_EXPECTED_ISSUER=issuer, SSO_RELINK_BY_EMAIL=None):
        with mock.patch.object(app.logger, "warning") as warning:
            with pytest.raises(PermissionError):
                sso.create_or_update_sso_user({
                    "sub": new_sub, "email": email, "email_verified": True,
                    "iss": issuer, "tid": tid, "oid": oid,
                })
    warning.assert_called_once()
    db.session.expire_all()
    after = db.session.get(User, existing.id)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject, after.sso_object_id) == (
        "Keycloak", "https://issuer.example", old_sub, f"{tid}:{oid}")


def test_sso_callback_link_stores_issuer_and_clears_stale_object_id(cleanup_users):
    from src.api import auth as auth_mod
    sub = "sub-" + uuid.uuid4().hex
    target = _mk_user(cleanup_users, sso_provider="Old", sso_issuer="https://old.example",
                      sso_subject="old-" + uuid.uuid4().hex,
                      sso_object_id=f"old-tenant-{uuid.uuid4().hex}:old-object")
    oauth = mock.MagicMock()
    oauth.sso.authorize_access_token.return_value = {"access_token": "t"}
    userinfo = {"sub": sub, "name": "Linked", "iss": "https://new.example/"}
    cfg = {"provider_name": "Okta", "expected_issuer": None,
           "redirect_uri": "http://localhost/cb", "name_claim": "name"}
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(target.id)
        sess["_fresh"] = True
        sess["sso_link_user_id"] = target.id
    with mock.patch.object(auth_mod, "is_sso_enabled", return_value=True), \
            mock.patch.object(auth_mod, "get_sso_client", return_value=oauth), \
            mock.patch.object(auth_mod, "resolve_userinfo", return_value=userinfo), \
            mock.patch.object(auth_mod, "get_sso_config", return_value=cfg):
        resp = client.get("/auth/sso/callback")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/account")
    db.session.expire_all()
    after = db.session.get(User, target.id)
    _track(cleanup_users, after)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject, after.sso_object_id) == (
        "Okta", "https://new.example", sub, None)


def test_sso_callback_unlink_clears_all_sso_fields(cleanup_users, disable_csrf):
    user = _mk_user(cleanup_users, password="hashed", sso_provider="Okta",
                    sso_issuer="https://idp.example",
                    sso_subject="sub-" + uuid.uuid4().hex,
                    sso_object_id="tenant:object")
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    resp = client.post("/auth/sso/unlink")
    assert resp.status_code == 302
    db.session.expire_all()
    after = db.session.get(User, user.id)
    assert (after.sso_provider, after.sso_issuer, after.sso_subject, after.sso_object_id) == (
        None, None, None, None)
