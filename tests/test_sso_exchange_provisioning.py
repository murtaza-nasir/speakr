"""Account creation at the SSO token exchange (SSO_API_EXCHANGE_PROVISIONING).

Uses the fake provider of tests/sso_support.py (generated keys, patched
discovery and JWKS fetch); the UserInfo endpoint is replaced per test. The
success path and every refusal of _provision in src/auth/sso_access_tokens.py
are asked through POST /api/v1/tokens/exchange, as Mailr asks it.

SHARED-DB: accounts, tokens and setting rows are removed or restored afterwards.
"""
import secrets

import pytest

from tests.audit_log_support import max_id, reset_audit_settings, rows_after
from tests.sso_support import CLIENT, DISCOVERY, ISSUER, MAILR, Provider, _bearer
from tests.support import LoginClient as _Client

from src.app import app, db  # noqa: E402
from src.auth import sso_access_tokens as sat  # noqa: E402
from src.models import APIToken, SystemSetting, User  # noqa: E402
from src.services import audit  # noqa: E402

app.config["WTF_CSRF_ENABLED"] = False

SETTING_KEYS = ("sso_api_tokens_enabled", "sso_api_allowed_clients", "sso_api_scopes",
                "sso_api_exchange_clients", "sso_api_client_names", "sso_api_exchange_provisioning",
                "registration_requires_approval")
USERINFO = f"{ISSUER}/userinfo"


class ProvisioningProvider(Provider):
    def fetch(self, url):
        doc = super().fetch(url)
        if url == DISCOVERY:
            doc = {**doc, "userinfo_endpoint": USERINFO}
        return doc


@pytest.fixture
def world(monkeypatch):
    p = ProvisioningProvider()
    sat.clear_cache()
    monkeypatch.setattr(sat, "_http_get_json", p.fetch)
    userinfo = {"answer": None, "calls": []}

    def fake_userinfo(url, token):
        userinfo["calls"].append((url, token))
        answer = userinfo["answer"]
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return 500, None
        return 200, answer

    monkeypatch.setattr(sat, "_http_get_userinfo", fake_userinfo)
    for key, value in {
        "ENABLE_SSO": "true", "SSO_DISCOVERY_URL": DISCOVERY, "SSO_PROVIDER_NAME": "TestID",
        "SSO_API_TOKENS_ENABLED": "true", "SSO_API_ALLOWED_CLIENTS": f"{CLIENT}, {MAILR}",
        "SSO_API_SCOPES": "read", "SSO_API_EXCHANGE_CLIENTS": MAILR,
        "SSO_API_EXCHANGE_PROVISIONING": "true", "SSO_AUTO_REGISTER": "true",
        "SSO_REQUIRE_VERIFIED_EMAIL": "true", "SSO_DEFAULT_NAME_CLAIM": "name",
        "SSO_DEFAULT_USERNAME_CLAIM": "preferred_username", "REGISTRATION_REQUIRES_APPROVAL": "false",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("SSO_ALLOWED_DOMAINS", "SSO_ALLOWED_GROUPS", "SSO_ADMIN_GROUPS", "SSO_GROUPS_CLAIM",
                 "SSO_API_SUBJECT_CLAIM", "SSO_API_CLIENT_SCOPES"):
        monkeypatch.delenv(name, raising=False)
    with app.app_context():
        saved = {r.key: (r.value, r.setting_type) for r in
                 SystemSetting.query.filter(SystemSetting.key.in_(SETTING_KEYS)).all()}
        for key in SETTING_KEYS:
            kind = "boolean" if key.endswith(("enabled", "provisioning", "approval")) else "string"
            SystemSetting.set_setting(key, None, None, kind)
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
    app.test_client_class = _Client
    tag = secrets.token_hex(4)
    made = {"client": app.test_client(), "provider": p, "env": monkeypatch, "tag": tag, "local": [],
            "userinfo": userinfo}
    yield made
    sat.clear_cache()
    with app.app_context():
        audit.flush()
        db.session.rollback()
        users = User.query.filter(User.sso_subject.like(f"sub-{tag}-%")).all()
        users += User.query.filter(User.email.like(f"%.{tag}@%")).all()
        users += [u for u in (db.session.get(User, uid) for uid in made["local"]) if u is not None]
        for u in {u.id: u for u in users}.values():
            APIToken.query.filter_by(user_id=u.id).delete()
            db.session.delete(u)
        db.session.commit()
        for key in SETTING_KEYS:
            if key in saved:
                SystemSetting.set_setting(key, saved[key][0], None, saved[key][1])
            else:
                row = SystemSetting.query.filter_by(key=key).first()
                if row is not None:
                    db.session.delete(row)
                    db.session.commit()


def _sub(world, label):
    return f"sub-{world['tag']}-{label}"


def _email(world, label, domain="example.test"):
    return f"{label}.{world['tag']}@{domain}"


def _mailr(world, sub, **claims):
    claims.setdefault("aud", MAILR)
    return world["provider"].token(sub, **claims)


def _person(world, label, **claims):
    """A Mailr access token of a person with a verified address."""
    sub = _sub(world, label)
    claims.setdefault("email", _email(world, label))
    claims.setdefault("email_verified", True)
    claims.setdefault("preferred_username", f"p{world['tag']}{label}"[:18])
    claims.setdefault("name", f"Person {label}")
    return sub, _mailr(world, sub, **claims)


def _exchange(world, token, **body):
    body.setdefault("name", "Mailr (mail.example.test)")
    return world["client"].post("/api/v1/tokens/exchange", json=body, headers=_bearer(token))


def _account(sub):
    with app.app_context():
        db.session.rollback()
        return User.query.filter_by(sso_subject=sub).first()


def _refused(world, resp, status, code):
    assert resp.status_code == status, (resp.status_code, resp.get_json())
    assert resp.get_json()["code"] == code


def _failed_rows(start):
    return [(r.target_user_id, r.details) for r in rows_after(start, event="auth.login.failed")]


# --- Success ----------------------------------------------------------------------------

def test_the_exchange_creates_the_account_as_a_first_sso_sign_in_would(world):
    with app.app_context():
        start = max_id()
    sub, token = _person(world, "new", tid="tenant-1", oid="object-1")
    resp = _exchange(world, token)
    assert resp.status_code == 201, resp.get_json()
    user = _account(sub)
    assert user is not None
    assert user.email == _email(world, "new")
    assert user.name == "Person new"
    assert user.username == f"p{world['tag']}new"[:18]
    assert user.sso_provider == "TestID" and user.sso_issuer == ISSUER and user.password is None
    assert user.sso_object_id == "tenant-1:object-1"
    assert user.approved and not user.is_admin
    api_token = resp.get_json()["token"]
    me = world["client"].get("/api/v1/users/me", headers=_bearer(api_token))
    assert me.status_code == 200 and me.get_json()["id"] == user.id
    with app.app_context():
        rows = rows_after(start, event="auth.sso.provisioned")
        assert [(r.target_user_id, r.details, r.actor_kind) for r in rows] == [
            (user.id, {"sso_client_id": MAILR, "pending": False}, "system")]
        stored = APIToken.query.filter_by(user_id=user.id).one()
        assert stored.sso_client_id == MAILR
    assert world["userinfo"]["calls"] == []


def test_a_second_exchange_uses_the_account(world):
    sub, token = _person(world, "again")
    assert _exchange(world, token).status_code == 201
    first = _account(sub).id
    assert _exchange(world, token).status_code == 201
    assert _account(sub).id == first
    with app.app_context():
        assert User.query.filter_by(email=_email(world, "again")).count() == 1


def test_new_user_defaults_and_quota_apply(world, monkeypatch):
    captured = []
    from src.services import user_defaults
    real = user_defaults.apply_new_user_defaults
    monkeypatch.setattr(user_defaults, "apply_new_user_defaults", lambda u: (captured.append(u), real(u)))
    import src.services.storage_quota as storage_quota
    monkeypatch.setattr(storage_quota, "default_quota_mb", lambda: 321)
    sub, token = _person(world, "defaults")
    assert _exchange(world, token).status_code == 201
    assert len(captured) == 1
    assert _account(sub).storage_quota_mb == 321


def test_the_admin_groups_give_the_admin_right(world):
    world["env"].setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    world["env"].setenv("SSO_ALLOWED_GROUPS", "speakr-users, speakr-admins")
    with app.app_context():
        start = max_id()
    sub, token = _person(world, "boss", groups=["speakr-admins"])
    assert _exchange(world, token).status_code == 201
    user = _account(sub)
    assert user.is_admin
    with app.app_context():
        rows = rows_after(start, event="admin.user.role_changed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (user.id, {"old": False, "new": True, "source": "sso_groups"})]
    sub2, token2 = _person(world, "member", groups=["speakr-users"])
    assert _exchange(world, token2).status_code == 201
    assert not _account(sub2).is_admin


def test_userinfo_fills_the_email_and_its_sub_must_match(world):
    sub = _sub(world, "info")
    token = _mailr(world, sub)
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "info"), "email_verified": True,
                                   "name": "From userinfo", "preferred_username": f"i{world['tag']}"}
    assert _exchange(world, token).status_code == 201
    user = _account(sub)
    assert user.email == _email(world, "info") and user.name == "From userinfo"
    assert world["userinfo"]["calls"] == [(USERINFO, token)]


def test_a_claim_of_the_token_is_not_replaced_by_userinfo(world):
    sub = _sub(world, "noelevate")
    token = _mailr(world, sub, email=_email(world, "noelevate"), email_verified=False)
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "other"), "email_verified": True}
    _refused(world, _exchange(world, token), 403, "sso_email_not_verified")
    assert _account(sub) is None


def test_userinfo_verifies_only_the_address_it_names(world):
    """Two different addresses: the endpoint says nothing about the one of the token."""
    sub = _sub(world, "two")
    token = _mailr(world, sub, email=_email(world, "two"))
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "another"), "email_verified": True}
    _refused(world, _exchange(world, token), 403, "sso_email_not_verified")
    world["userinfo"]["answer"] = {"sub": sub, "email_verified": True}
    _refused(world, _exchange(world, token), 403, "sso_email_not_verified")
    assert _account(sub) is None
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "two").upper(), "email_verified": True}
    assert _exchange(world, token).status_code == 201
    assert _account(sub).email == _email(world, "two")


@pytest.mark.parametrize("verified", [False, "false"])
def test_an_unverified_address_of_userinfo_is_not_verified_by_the_token(world, verified):
    sub = _sub(world, "lent")
    token = _mailr(world, sub, email_verified=True)
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "lent"), "email_verified": verified}
    _refused(world, _exchange(world, token), 403, "sso_email_not_verified")
    assert _account(sub) is None


@pytest.mark.parametrize("claim", ["azp", "client_id"])
def test_a_token_of_another_app_creates_nothing(world, claim):
    """The exchange client is only in aud; the token was issued to another app."""
    sub, token = _person(world, "foreign", aud=["other-app", MAILR], **{claim: "other-app"})
    _refused(world, _exchange(world, token), 403, "sso_registration_closed")
    assert _account(sub) is None
    sub2, token2 = _person(world, "own", aud=["other-app", MAILR], **{claim: MAILR})
    assert _exchange(world, token2).status_code == 201


def test_an_entra_object_id_is_not_taken_from_its_account(world):
    key = f"tenant-{world['tag']}:object-1"
    uid = _local(world, "entra", sso_subject=f"sub-{world['tag']}-web", sso_provider="TestID", sso_object_id=key)
    ids = {"tid": f"tenant-{world['tag']}", "oid": "object-1"}
    sub, token = _person(world, "entra-api", **ids)
    _refused(world, _exchange(world, token), 409, "sso_link_required")
    assert _account(sub) is None
    with app.app_context():
        assert db.session.get(User, uid).sso_object_id == key
    world["env"].setenv("SSO_API_SUBJECT_CLAIM", "oid")
    resp = _exchange(world, token)
    assert resp.status_code == 201
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 1


def test_verified_email_not_required(world):
    world["env"].setenv("SSO_REQUIRE_VERIFIED_EMAIL", "false")
    sub, token = _person(world, "trusted", email_verified=None)
    assert _exchange(world, token).status_code == 201
    assert _account(sub) is not None


def test_capabilities_and_status_report_provisioning(world):
    resp = world["client"].get(f"/api/v1/sso/status?client_id={MAILR}").get_json()
    assert resp["sso_exchange_provisioning"] is True
    sub, token = _person(world, "caps")
    api_token = _exchange(world, token).get_json()["token"]
    caps = world["client"].get("/api/v1/capabilities", headers=_bearer(api_token)).get_json()
    assert caps["features"]["sso_exchange_provisioning"] is True


@pytest.mark.parametrize("env, value", [("SSO_API_EXCHANGE_PROVISIONING", "false"),
                                        ("SSO_AUTO_REGISTER", "false"),
                                        ("SSO_API_EXCHANGE_CLIENTS", "")])
def test_status_is_false_without_each_switch(world, env, value):
    world["env"].setenv(env, value)
    assert world["client"].get("/api/v1/sso/status").get_json()["sso_exchange_provisioning"] is False


def test_the_system_setting_turns_it_on(world):
    world["env"].setenv("SSO_API_EXCHANGE_PROVISIONING", "false")
    with app.app_context():
        SystemSetting.set_setting("sso_api_exchange_provisioning", "true", None, "boolean")
    sub, token = _person(world, "hot")
    assert _exchange(world, token).status_code == 201


# --- Refusals ---------------------------------------------------------------------------

@pytest.mark.parametrize("env, value", [("SSO_API_EXCHANGE_PROVISIONING", "false"),
                                        ("SSO_AUTO_REGISTER", "false")])
def test_switched_off_is_registration_closed(world, env, value):
    world["env"].setenv(env, value)
    sub, token = _person(world, "closed")
    _refused(world, _exchange(world, token), 403, "sso_registration_closed")
    assert _account(sub) is None


def test_a_client_that_may_not_exchange_creates_nothing(world):
    sub, _ = _person(world, "owui")
    token = world["provider"].token(sub, aud=CLIENT, email=_email(world, "owui"), email_verified=True)
    _refused(world, _exchange(world, token), 403, "sso_exchange_not_allowed")
    assert _account(sub) is None


@pytest.mark.parametrize("path", ["/api/v1/users/me", "/api/v1/capabilities", "/api/recordings"])
def test_no_account_is_created_on_another_route(world, path):
    sub, token = _person(world, "elsewhere")
    resp = world["client"].get(path, headers=_bearer(token))
    assert resp.status_code == 401
    assert _account(sub) is None


def test_an_invalid_token_creates_nothing(world):
    sub, token = _person(world, "expired", exp=1)
    resp = _exchange(world, token)
    assert resp.status_code == 401
    assert _account(sub) is None


@pytest.mark.parametrize("groups", [None, [], ["guests"]])
def test_outside_the_allowed_groups(world, groups):
    world["env"].setenv("SSO_ALLOWED_GROUPS", "speakr-users")
    extra = {} if groups is None else {"groups": groups}
    with app.app_context():
        start = max_id()
    sub, token = _person(world, "outsider", **extra)
    _refused(world, _exchange(world, token), 403, "sso_group_not_allowed")
    assert _account(sub) is None
    with app.app_context():
        assert _failed_rows(start) == [(None, {"reason": "sso_group_not_allowed", "method": "sso_token"})]


def test_group_name_case_does_not_count(world):
    world["env"].setenv("SSO_ALLOWED_GROUPS", "Speakr-Users")
    sub, token = _person(world, "cased", groups=["speakr-users"])
    assert _exchange(world, token).status_code == 201


def test_domain_not_allowed(world):
    world["env"].setenv("SSO_ALLOWED_DOMAINS", "allowed.test")
    with app.app_context():
        start = max_id()
    sub, token = _person(world, "dom", email=_email(world, "dom", "other.test"))
    _refused(world, _exchange(world, token), 403, "sso_domain_not_allowed")
    assert _account(sub) is None
    with app.app_context():
        assert _failed_rows(start) == [(None, {"reason": "sso_domain_not_allowed", "method": "sso_token"})]
    sub2, token2 = _person(world, "dom2", email=_email(world, "dom2", "allowed.test"))
    assert _exchange(world, token2).status_code == 201


@pytest.mark.parametrize("verified", [False, "false", None])
def test_email_not_verified(world, verified):
    sub = _sub(world, "unverified")
    token = _mailr(world, sub, email=_email(world, "unverified"), email_verified=verified,
                   preferred_username="u", name="U")
    world["userinfo"]["answer"] = {"sub": sub}
    _refused(world, _exchange(world, token), 403, "sso_email_not_verified")
    assert _account(sub) is None


def test_no_email_anywhere(world):
    sub = _sub(world, "noemail")
    world["userinfo"]["answer"] = {"sub": sub, "name": "No Mail"}
    _refused(world, _exchange(world, _mailr(world, sub)), 403, "sso_email_missing")
    assert _account(sub) is None


@pytest.mark.parametrize("answer", ["error", "status", "other sub", "no sub", "not an object"])
def test_userinfo_failure(world, answer):
    sub = _sub(world, "uifail")
    world["userinfo"]["answer"] = {
        "error": ConnectionError("down"), "status": None,
        "other sub": {"sub": "someone-else", "email": _email(world, "uifail"), "email_verified": True},
        "no sub": {"email": _email(world, "uifail"), "email_verified": True},
        "not an object": ["x"],
    }[answer]
    with app.app_context():
        start = max_id()
    _refused(world, _exchange(world, _mailr(world, sub)), 502, "sso_userinfo_failed")
    assert _account(sub) is None
    with app.app_context():
        assert _failed_rows(start) == [(None, {"reason": "sso_userinfo_failed", "method": "sso_token"})]


def test_userinfo_failure_with_the_deciding_claims_in_the_token(world):
    """Only the username and name are missing: the defaults are used."""
    sub = _sub(world, "partial")
    token = _mailr(world, sub, email=_email(world, "partial"), email_verified=True)
    world["userinfo"]["answer"] = ConnectionError("down")
    assert _exchange(world, token).status_code == 201
    assert _account(sub).username.startswith("partial")


def test_userinfo_without_discovery_endpoint(world, monkeypatch):
    monkeypatch.setattr(sat, "_http_get_json", super(ProvisioningProvider, world["provider"]).fetch)
    sat.clear_cache()
    sub = _sub(world, "nodisc")
    _refused(world, _exchange(world, _mailr(world, sub)), 502, "sso_userinfo_failed")


def _local(world, label, **columns):
    with app.app_context():
        n = f"local_{secrets.token_hex(4)}"
        u = User(username=n, email=_email(world, label), password="x", **columns)
        db.session.add(u)
        db.session.commit()
        world["local"].append(u.id)
        return u.id


@pytest.mark.parametrize("columns", [{}, {"sso_subject": "another-subject", "sso_provider": "TestID"},
                                     {"ldap_id": "entry-1"}])
def test_an_existing_account_is_never_linked_here(world, columns):
    if "sso_subject" in columns:
        columns = {**columns, "sso_subject": f"sub-{world['tag']}-other"}
    if "ldap_id" in columns:
        columns = {**columns, "ldap_id": f"entry-{world['tag']}"}
    uid = _local(world, "taken", **columns)
    plain = f"kept-{secrets.token_hex(8)}"
    from src.utils.token_auth import hash_token
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name="kept"))
        db.session.commit()
        start = max_id()
    sub, token = _person(world, "taken", email=_email(world, "taken").upper())
    _refused(world, _exchange(world, token), 409, "sso_link_required")
    assert _account(sub) is None
    with app.app_context():
        user = db.session.get(User, uid)
        assert user.sso_subject == columns.get("sso_subject") and user.password == "x"
        assert APIToken.query.filter_by(user_id=uid).count() == 1
        assert _failed_rows(start) == [(uid, {"reason": "sso_link_required", "method": "sso_token"})]


def test_an_existing_account_found_through_userinfo(world):
    uid = _local(world, "viainfo")
    sub = _sub(world, "viainfo")
    world["userinfo"]["answer"] = {"sub": sub, "email": _email(world, "viainfo"), "email_verified": True}
    _refused(world, _exchange(world, _mailr(world, sub)), 409, "sso_link_required")
    assert _account(sub) is None
    with app.app_context():
        assert db.session.get(User, uid).sso_subject is None


def test_approval_required_creates_a_pending_account_and_refuses(world):
    world["env"].setenv("REGISTRATION_REQUIRES_APPROVAL", "true")
    with app.app_context():
        start = max_id()
    sub, token = _person(world, "pending")
    _refused(world, _exchange(world, token), 403, "sso_approval_pending")
    user = _account(sub)
    assert user is not None and not user.approved
    with app.app_context():
        assert APIToken.query.filter_by(user_id=user.id).count() == 0
        rows = rows_after(start, event="auth.sso.provisioned")
        assert [r.details for r in rows] == [{"sso_client_id": MAILR, "pending": True}]
    # Still pending: the same code, and nothing new is created.
    _refused(world, _exchange(world, token), 403, "sso_approval_pending")
    with app.app_context():
        assert User.query.filter_by(email=_email(world, "pending")).count() == 1
        db.session.get(User, user.id).approved = True
        db.session.commit()
    assert _exchange(world, token).status_code == 201


def test_admin_groups_do_not_apply_to_a_pending_account(world):
    world["env"].setenv("REGISTRATION_REQUIRES_APPROVAL", "true")
    world["env"].setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    sub, token = _person(world, "pendadmin", groups=["speakr-admins"])
    _refused(world, _exchange(world, token), 403, "sso_approval_pending")
    assert not _account(sub).is_admin
