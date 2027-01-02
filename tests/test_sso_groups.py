"""Group rules of SSO (#839): SSO_GROUPS_CLAIM, SSO_ALLOWED_GROUPS,
SSO_ADMIN_GROUPS and SSO_SCOPES.

The parsing of the claim and of the settings is tested alone. The callback
paths that the end-to-end file does not reach (an account link, the native
server flow, a password sign-in) run here with Authlib replaced; the real
sign-in is in tests/test_sso_oidc_end_to_end.py and the access tokens are in
tests/test_sso_access_tokens.py.

SHARED-DB: accounts are removed afterwards, and the admin right of other
accounts, when a test takes it away, is given back.
"""
import base64
import hashlib
import logging
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from flask import redirect

from src.app import app, bcrypt, db
from src.auth import sso, sso_groups
from src.models import APIToken, SystemSetting, User
from src.services import audit
from src.utils import system_settings
from tests.audit_log_support import max_id, reset_audit_settings, rows_after

PASSWORD = "Passw0rd!groups"
NATIVE_REDIRECT = "io.github.murtazanasir.speakr:/oauth2redirect"


@pytest.fixture(autouse=True)
def _no_group_settings(monkeypatch):
    for name in ("SSO_GROUPS_CLAIM", "SSO_ALLOWED_GROUPS", "SSO_ADMIN_GROUPS", "SSO_SCOPES"):
        monkeypatch.delenv(name, raising=False)


# --- The claim ---------------------------------------------------------------

@pytest.mark.parametrize("name, claims, expected", [
    # A list of strings, the usual shape.
    ("groups", {"groups": ["staff", "admins"]}, {"staff", "admins"}),
    # One string is one group, and is never split.
    ("groups", {"groups": "staff"}, {"staff"}),
    ("groups", {"groups": "Domain Users, Staff"}, {"Domain Users, Staff"}),
    # Values are trimmed; empty values and values that are not strings are left out.
    ("groups", {"groups": [" staff ", "", None, 7, {"a": 1}, ["x"]]}, {"staff"}),
    # An empty list is a claim with no group, not a missing claim.
    ("groups", {"groups": []}, set()),
    # Microsoft Entra ID app roles.
    ("roles", {"roles": ["Speakr.User"], "groups": ["other"]}, {"Speakr.User"}),
    # A nested claim written with dots (Keycloak).
    ("realm_access.roles", {"realm_access": {"roles": ["speakr-users"]}}, {"speakr-users"}),
    ("resource_access.speakr.roles", {"resource_access": {"speakr": {"roles": ["user"]}}}, {"user"}),
    # A key of the path that has a dot itself.
    ("resource_access.my.client.roles", {"resource_access": {"my.client": {"roles": ["user"]}}}, {"user"}),
    # A namespaced claim: the literal key is taken.
    ("https://example.com/groups", {"https://example.com/groups": ["staff"]}, {"staff"}),
    # The literal key wins over the dotted path.
    ("a.b", {"a.b": ["literal"], "a": {"b": ["nested"]}}, {"literal"}),
    # Keycloak group paths and Entra object IDs are kept as they are.
    ("groups", {"groups": ["/staff/admins", "0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11"]},
     {"/staff/admins", "0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11"}),
])
def test_read_groups(name, claims, expected):
    assert sso_groups.read_groups(claims, name) == frozenset(expected)


@pytest.mark.parametrize("name, claims", [
    ("groups", {}),
    ("groups", {"sub": "s", "roles": ["x"]}),
    ("groups", {"groups": None}),
    ("groups", {"groups": 5}),
    ("groups", {"groups": {"staff": True}}),
    ("groups", None),
    ("realm_access.roles", {"realm_access": {}}),
    ("realm_access.roles", {"realm_access": "text"}),
    ("realm_access.roles", {"realm_access.other": ["x"]}),
    ("https://example.com/groups", {"groups": ["staff"], "https://example.com": {"groups": ["staff"]}}),
    # The Entra ID shape of a user in too many groups: no groups claim at all.
    ("groups", {"sub": "s", "_claim_names": {"groups": "src1"},
                "_claim_sources": {"src1": {"endpoint": "https://graph.example/getMemberObjects"}}}),
    ("groups", {"sub": "s", "hasgroups": True}),
])
def test_read_groups_missing(name, claims):
    assert sso_groups.read_groups(claims, name) is None


@pytest.mark.parametrize("claims, expected", [
    ({"_claim_names": {"groups": "src1"}, "_claim_sources": {"src1": {"endpoint": "https://e"}}}, True),
    ({"hasgroups": True}, True),
    ({"hasgroups": "true"}, True),
    ({"hasgroups": False}, False),
    ({"_claim_names": {"other": "src1"}}, False),
    ({"_claim_names": "text"}, False),
    ({"groups": ["a"]}, False),
    ({}, False),
    (None, False),
])
def test_overage_shape(claims, expected):
    assert sso_groups.is_overage(claims, "groups") is expected


def test_settings_default_and_parsing(monkeypatch):
    assert sso_groups.claim_name() == "groups"
    assert sso_groups.allowed_groups() == () and sso_groups.admin_groups() == ()
    assert not sso_groups.rules_active()
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "  ")
    assert sso_groups.claim_name() == "groups"
    monkeypatch.setenv("SSO_GROUPS_CLAIM", " realm_access.roles ")
    assert sso_groups.claim_name() == "realm_access.roles"
    # Names are separated by commas only, so a name may have spaces.
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", " Domain Users , /staff/admins,, ")
    assert sso_groups.allowed_groups() == ("Domain Users", "/staff/admins")
    assert sso_groups.rules_active()
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", " , ")
    assert sso_groups.allowed_groups() == () and not sso_groups.rules_active()
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "admins")
    assert sso_groups.admin_groups() == ("admins",) and sso_groups.rules_active()


@pytest.mark.parametrize("value, expected", [
    (None, "openid email profile"),
    ("", "openid email profile"),
    ("  ", "openid email profile"),
    ("openid email profile groups", "openid email profile groups"),
    ("openid,email, profile,groups", "openid email profile groups"),
    ("email groups", "openid email groups"),
    ("openid email openid email", "openid email"),
])
def test_sso_scopes(value, expected):
    assert sso.sso_scopes(value) == expected


def test_allowed_groups_unset_lets_everyone_in():
    assert sso_groups.is_allowed({"sub": "s"})
    assert sso_groups.is_allowed({"sub": "s", "groups": []})
    assert not sso_groups.claim_is_missing({"sub": "s"})


def test_allowed_groups(monkeypatch, caplog):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff, 0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11")
    assert sso_groups.is_allowed({"sub": "s", "groups": ["other", "staff"]})
    assert sso_groups.is_allowed({"sub": "s", "groups": "staff"})
    assert sso_groups.is_allowed({"sub": "s", "groups": ["0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11"]})
    with caplog.at_level(logging.DEBUG, logger="src.auth.sso_groups"):
        assert not sso_groups.is_allowed({"sub": "subject-9", "groups": ["other", "guests"]})
    assert "subject-9" in caplog.text and "none of the 2 values" in caplog.text
    # Letter case does not count, as for the LDAP groups; a string is one group.
    assert sso_groups.is_allowed({"sub": "s", "groups": ["Staff"]})
    assert sso_groups.is_allowed({"sub": "s", "groups": ["0B3F2C1E-7A55-4D0E-9C0A-2F1F6C1D9E11"]})
    assert not sso_groups.is_allowed({"sub": "s", "groups": ["staf"]})
    assert not sso_groups.is_allowed({"sub": "s", "groups": "staff,other"})
    assert not sso_groups.is_allowed({"sub": "s", "groups": []})
    assert sso_groups.claim_is_missing({"sub": "s"})
    assert not sso_groups.claim_is_missing({"sub": "s", "groups": []})


def test_missing_claim_is_refused_and_named_in_the_log(monkeypatch, caplog):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    with caplog.at_level(logging.WARNING, logger="src.auth.sso_groups"):
        assert not sso_groups.is_allowed({"sub": "subject-1"})
    assert "'groups' claim (SSO_GROUPS_CLAIM) is missing" in caplog.text
    assert "too many groups" not in caplog.text


@pytest.mark.parametrize("extra", [
    {"_claim_names": {"groups": "src1"},
     "_claim_sources": {"src1": {"endpoint": "https://graph.example/users/x/getMemberObjects"}}},
    {"hasgroups": True},
])
def test_entra_overage_is_refused_with_a_hint(monkeypatch, caplog, extra):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    with caplog.at_level(logging.WARNING, logger="src.auth.sso_groups"):
        assert not sso_groups.is_allowed({"sub": "subject-2", **extra})
    assert "too many groups" in caplog.text and "SSO_GROUPS_CLAIM=roles" in caplog.text
    assert "graph.example" not in caplog.text


def test_nested_and_roles_claims_with_the_setting(monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "speakr-users")
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "realm_access.roles")
    assert sso_groups.is_allowed({"sub": "s", "realm_access": {"roles": ["speakr-users"]}})
    assert not sso_groups.is_allowed({"sub": "s", "groups": ["speakr-users"]})
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "roles")
    assert sso_groups.is_allowed({"sub": "s", "roles": ["speakr-users"]})


# --- Accounts ----------------------------------------------------------------

@pytest.fixture
def made():
    """Ids of accounts to remove; the audit log is on and empty in memory."""
    prev = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = False
    ids = []
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
    yield ids
    app.config["WTF_CSRF_ENABLED"] = prev
    with app.app_context():
        audit.flush()
        db.session.rollback()
        for uid in ids:
            APIToken.query.filter_by(user_id=uid).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def _user(made, admin=False, subject=None, password=PASSWORD, approved=True):
    s = uuid.uuid4().hex[:8]
    with app.app_context():
        u = User(username=f"ssog_{s}", email=f"ssog_{s}@local.test", is_admin=admin,
                 password=bcrypt.generate_password_hash(password).decode() if password else None,
                 sso_provider="Test" if subject else None, sso_subject=subject, email_verified=True,
                 approved=approved)
        db.session.add(u)
        db.session.commit()
        made.append(u.id)
        return u.id


def _get(uid):
    with app.app_context():
        db.session.rollback()
        return db.session.get(User, uid)


@contextmanager
def _only_admin(uid):
    """Every other administrator loses the right for the length of the block."""
    with app.app_context():
        others = [u.id for u in User.query.filter(User.is_admin.is_(True), User.id != uid).all()]
        User.query.filter(User.id.in_(others)).update({"is_admin": False}, synchronize_session=False)
        db.session.commit()
    try:
        yield
    finally:
        with app.app_context():
            db.session.rollback()
            User.query.filter(User.id.in_(others)).update({"is_admin": True}, synchronize_session=False)
            db.session.commit()


def _sync(uid, claims):
    with app.app_context():
        changed = sso_groups.sync_admin(db.session.get(User, uid), claims)
        db.session.rollback()
        return changed, bool(db.session.get(User, uid).is_admin)


def test_admin_right_is_given_and_recorded(made, monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins, owners")
    uid = _user(made)
    with app.app_context():
        start = max_id()
    assert _sync(uid, {"sub": "s", "groups": ["staff", "owners"]}) == (True, True)
    assert _sync(uid, {"sub": "s", "groups": ["staff", "owners"]}) == (False, True)
    with app.app_context():
        rows = rows_after(start, event="admin.user.role_changed")
        assert len(rows) == 1
        assert rows[0].target_user_id == uid and rows[0].actor_kind == "system"
        assert rows[0].details == {"old": False, "new": True, "source": "sso_groups"}
        assert rows[0].ip is None


def test_admin_right_is_taken_away_and_recorded(made, monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    uid = _user(made, admin=True)
    _user(made, admin=True)  # another administrator stays
    with app.app_context():
        start = max_id()
    assert _sync(uid, {"sub": "s", "groups": ["staff"]}) == (True, False)
    with app.app_context():
        rows = rows_after(start, event="admin.user.role_changed")
        assert [r.details for r in rows] == [{"old": True, "new": False, "source": "sso_groups"}]


@pytest.mark.parametrize("claims", [
    {"sub": "s"},
    {"sub": "s", "groups": []},
    {"sub": "s", "_claim_names": {"groups": "src1"}},
])
def test_missing_or_empty_claim_takes_the_admin_right_away(made, monkeypatch, caplog, claims):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    uid = _user(made, admin=True)
    _user(made, admin=True)
    with caplog.at_level(logging.WARNING, logger="src.auth.sso_groups"):
        assert _sync(uid, claims) == (True, False)
    if "groups" not in claims:
        assert "treated as outside SSO_ADMIN_GROUPS" in caplog.text


def test_last_administrator_keeps_the_admin_right(made, monkeypatch, caplog):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    uid = _user(made, admin=True)
    with _only_admin(uid):
        with app.app_context():
            start = max_id()
        with caplog.at_level(logging.WARNING, logger="src.auth.sso_groups"):
            assert _sync(uid, {"sub": "s", "groups": ["staff"]}) == (False, True)
        assert "last administrator" in caplog.text
        with app.app_context():
            assert rows_after(start, event="admin.user.role_changed") == []


def test_configured_case_does_not_have_to_match_the_claim(monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "Speakr-Users, /Staff/Admins")
    assert sso_groups.is_allowed({"sub": "s", "groups": ["speakr-users"]})
    assert sso_groups.is_allowed({"sub": "s", "groups": ["/staff/admins"]})
    assert not sso_groups.is_allowed({"sub": "s", "groups": ["/staff"]})


def test_admin_groups_are_compared_with_case(made, monkeypatch, caplog):
    """At some providers anyone can create a group speakr-admins."""
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "Speakr-Admins")
    uid = _user(made)
    _user(made, admin=True)
    with caplog.at_level("WARNING"):
        assert _sync(uid, {"sub": "s", "groups": ["speakr-admins"]}) == (False, False)
    assert "only in letter case" in caplog.text
    assert _sync(uid, {"sub": "s", "groups": ["Speakr-Admins"]}) == (True, True)
    assert _sync(uid, {"sub": "s", "groups": ["SPEAKR-ADMINS"]}) == (True, False)


@contextmanager
def _bootstrap_admin(uid):
    """Mark the account `uid` as the bootstrap administrator."""
    with app.app_context():
        user = db.session.get(User, uid)
        user.bootstrap_admin = True
        db.session.commit()
    yield


def test_bootstrap_administrator_keeps_the_admin_right(made, monkeypatch, caplog):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    uid = _user(made, admin=True)
    _user(made, admin=True)  # not the last administrator
    with _bootstrap_admin(uid):
        with app.app_context():
            start = max_id()
        with caplog.at_level(logging.WARNING, logger="src.auth.sso_groups"):
            assert _sync(uid, {"sub": "s", "groups": ["staff"]}) == (False, True)
        assert "ADMIN_USERNAME" in caplog.text and "bootstrap" in caplog.text
        with app.app_context():
            assert rows_after(start, event="admin.user.role_changed") == []


def test_bootstrap_rule_uses_the_flag_not_the_environment(made, monkeypatch):
    from src.services.account_approval import is_bootstrap_admin
    uid = _user(made, admin=True)
    with app.app_context():
        user = db.session.get(User, uid)
        monkeypatch.setenv("ADMIN_USERNAME", user.username)
        monkeypatch.setenv("ADMIN_EMAIL", user.email)
        assert not is_bootstrap_admin(user)
        user.bootstrap_admin = True
        db.session.commit()
        assert is_bootstrap_admin(user)
        monkeypatch.delenv("ADMIN_USERNAME", raising=False)
        monkeypatch.delenv("ADMIN_EMAIL", raising=False)
        assert is_bootstrap_admin(user)
        monkeypatch.setenv("ADMIN_USERNAME", "someone-else")
        monkeypatch.setenv("ADMIN_EMAIL", "someone-else@local.test")
        assert is_bootstrap_admin(user)
        user.username = f"renamed_{uuid.uuid4().hex[:8]}"
        user.email = f"renamed_{uuid.uuid4().hex[:8]}@local.test"
        db.session.commit()
        assert is_bootstrap_admin(user)


def test_bootstrap_rule_needs_the_flag_even_when_the_environment_matches(made, monkeypatch):
    from src.services.account_approval import is_bootstrap_admin
    uid = _user(made, admin=True)
    with app.app_context():
        user = db.session.get(User, uid)
        monkeypatch.setenv("ADMIN_USERNAME", user.username)
        monkeypatch.setenv("ADMIN_EMAIL", user.email.upper())
        assert not is_bootstrap_admin(user)


# --- The UserInfo endpoint for the group claim ----------------------------------

def _oauth_userinfo(answer):
    oauth = MagicMock()
    if isinstance(answer, Exception):
        oauth.sso.userinfo.side_effect = answer
    else:
        oauth.sso.userinfo.return_value = answer
    return oauth


def _id_token(**extra):
    return {"userinfo": {"sub": "sub-1", "email": "a@local.test", "preferred_username": "a",
                         "name": "A", **extra}}


def test_userinfo_fills_the_missing_group_claim(monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    with app.test_request_context():
        claims = sso.resolve_userinfo(_oauth_userinfo({"sub": "sub-1", "groups": ["staff"]}), _id_token())
    assert claims["groups"] == ["staff"]


@pytest.mark.parametrize("answer, expected", [
    ({"email": "a@local.test", "email_verified": True}, True),
    ({"email": " A@LOCAL.test", "email_verified": True}, True),
    ({"email": "b@local.test", "email_verified": True}, None),
    ({"email_verified": True}, None),
])
def test_userinfo_verifies_only_the_address_it_names(answer, expected):
    token = {"userinfo": {"sub": "sub-1", "email": "a@local.test"}}
    with app.test_request_context():
        claims = sso.resolve_userinfo(_oauth_userinfo({"sub": "sub-1", "name": "A", **answer}), token)
    assert claims["email"] == "a@local.test" and claims["name"] == "A"
    assert claims.get("email_verified") is expected


@pytest.mark.parametrize("own, answer, expected", [
    (True, False, False), (True, True, True), (True, None, True), (False, True, False), (None, True, True)])
def test_the_verification_of_an_address_of_userinfo(own, answer, expected):
    token = {"userinfo": {"sub": "sub-1", "email_verified": own}}
    with app.test_request_context():
        claims = sso.resolve_userinfo(
            _oauth_userinfo({"sub": "sub-1", "email": "a@local.test", "email_verified": answer}), token)
    assert claims["email"] == "a@local.test" and claims["email_verified"] is expected


@pytest.mark.parametrize("answer", [RuntimeError("down"), {"sub": "another", "groups": ["staff"]},
                                    {"groups": ["staff"]}])
def test_userinfo_failure_refuses_instead_of_clearing_the_groups(monkeypatch, answer):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    with app.test_request_context():
        with pytest.raises(sso.GroupClaimUnavailable):
            sso.resolve_userinfo(_oauth_userinfo(answer), _id_token())


def test_userinfo_failure_without_group_rules_keeps_the_id_token(monkeypatch):
    with app.test_request_context():
        claims = sso.resolve_userinfo(_oauth_userinfo(RuntimeError("down")), _id_token(email=""))
    assert claims["sub"] == "sub-1"


def test_group_claim_in_the_id_token_needs_no_userinfo(monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    oauth = _oauth_userinfo(RuntimeError("never asked"))
    with app.test_request_context():
        claims = sso.resolve_userinfo(oauth, _id_token(groups=["staff"]))
    assert claims["groups"] == ["staff"] and not oauth.sso.userinfo.called


def test_callback_refuses_and_records_unknown_groups(made, monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    claims = _claims()
    uid = _user(made, admin=True, subject=claims["sub"], password=None)
    _user(made, admin=True)
    with app.app_context():
        start = max_id()
    client = _session_client()
    with _provider_answers(claims):
        with patch("src.api.auth.resolve_userinfo", side_effect=sso.GroupClaimUnavailable("down")):
            resp = client.get("/auth/sso/callback", environ_base=_address())
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _signed_in_as(client) is None
    assert _get(uid).is_admin
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [r.details for r in rows] == [{"reason": "sso_groups_unavailable", "method": "sso"}]


@pytest.mark.parametrize("admin", [True, False])
def test_admin_groups_unset_changes_nothing(made, monkeypatch, admin):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    uid = _user(made, admin=admin)
    _user(made, admin=True)
    for groups in (["speakr-admins", "admins"], [], None):
        claims = {"sub": "s"} if groups is None else {"sub": "s", "groups": groups}
        assert _sync(uid, claims) == (False, admin)


# --- The callback with Authlib replaced --------------------------------------

@contextmanager
def _provider_answers(claims):
    """The callback gets `claims` as the resolved claim set of the sign-in."""
    oauth = MagicMock()
    oauth.sso.authorize_redirect.side_effect = lambda **kw: redirect("https://idp.example/authorize")
    oauth.sso.authorize_access_token.return_value = {"access_token": "t"}
    patches = [
        patch("src.api.auth.is_sso_enabled", return_value=True),
        patch("src.api.auth.get_sso_client", return_value=oauth),
        patch("src.api.auth.resolve_userinfo", return_value=claims),
    ]
    for p in patches:
        p.start()
    try:
        yield
    finally:
        for p in patches:
            p.stop()


def _address():
    """A new client address, so that the de-duplication key of a failed
    sign-in is not the one of another test (ids are given out again)."""
    h = uuid.uuid4().hex
    return {"REMOTE_ADDR": f"2001:db8:{h[:4]}:{h[4:8]}::1"}


@contextmanager
def _approval_required(monkeypatch):
    """REGISTRATION_REQUIRES_APPROVAL on through .env, with no saved value;
    the saved row is put back afterwards."""
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")
    with app.app_context():
        row = SystemSetting.query.filter_by(key="registration_requires_approval").first()
        saved = row.value if row else None
        system_settings.save("registration_requires_approval", None)
    try:
        yield
    finally:
        with app.app_context():
            system_settings.save("registration_requires_approval", saved)


def _session_client(uid=None, **values):
    client = app.test_client()
    with client.session_transaction() as sess:
        if uid is not None:
            sess["_user_id"] = str(uid)
            sess["_fresh"] = True
        sess.update(values)
    return client


def _signed_in_as(client):
    with client.session_transaction() as sess:
        return sess.get("_user_id")


def _flashes(client):
    with client.session_transaction() as sess:
        return [message for _category, message in sess.get("_flashes", [])]


def _claims(**extra):
    s = uuid.uuid4().hex[:8]
    return {"sub": f"grp-{s}", "email": f"grp_{s}@local.test", "email_verified": True,
            "preferred_username": f"grp_{s}", "name": "Group Test", **extra}


def _by_subject(subject):
    with app.app_context():
        db.session.rollback()
        return User.query.filter_by(sso_subject=subject).first()


def test_link_is_refused_for_an_identity_outside_the_groups(made, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    uid = _user(made)
    claims = _claims(groups=["guests"])
    with app.app_context():
        start = max_id()
    client = _session_client(uid, sso_link_user_id=uid)
    with _provider_answers(claims):
        resp = client.get("/auth/sso/callback", environ_base=_address())
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/account")
    assert _get(uid).sso_subject is None
    assert _by_subject(claims["sub"]) is None
    assert _flashes(client) == ["Your account is not in a group that is allowed to sign in with SSO"]
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (uid, {"reason": "sso_group_not_allowed", "method": "sso"})]
        assert rows_after(start, event="auth.sso.linked") == []


def test_link_is_refused_when_the_claim_is_missing(made, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    uid = _user(made)
    client = _session_client(uid, sso_link_user_id=uid)
    with _provider_answers(_claims()):
        client.get("/auth/sso/callback")
    assert _get(uid).sso_subject is None


def test_link_completes_inside_the_groups_and_leaves_the_admin_right(made, monkeypatch):
    """A link is not a sign-in: SSO_ADMIN_GROUPS takes effect at the next SSO sign-in."""
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    plain = _user(made)
    admin = _user(made, admin=True)
    _user(made, admin=True)
    for uid, groups, was_admin in ((plain, ["staff", "speakr-admins"], False), (admin, ["staff"], True)):
        claims = _claims(groups=groups)
        client = _session_client(uid, sso_link_user_id=uid)
        with _provider_answers(claims):
            client.get("/auth/sso/callback")
        user = _get(uid)
        assert user.sso_subject == claims["sub"]
        assert bool(user.is_admin) is was_admin


def test_sign_in_refusal_creates_no_account_and_is_recorded(made, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    claims = _claims(groups=["guests"])
    with app.app_context():
        start = max_id()
    client = _session_client()
    with _provider_answers(claims):
        resp = client.get("/auth/sso/callback", environ_base=_address())
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _signed_in_as(client) is None
    assert _by_subject(claims["sub"]) is None
    with app.app_context():
        assert User.find_by_email(claims["email"]) is None
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (None, {"reason": "sso_group_not_allowed", "method": "sso"})]


def test_existing_account_is_refused_after_removal_from_the_groups(made, monkeypatch):
    claims = _claims(groups=["staff"])
    uid = _user(made, subject=claims["sub"], password=None)
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    client = _session_client()
    with _provider_answers(claims):
        client.get("/auth/sso/callback")
    assert _signed_in_as(client) == str(uid)
    client = _session_client()
    with _provider_answers({**claims, "groups": ["former-staff"]}):
        client.get("/auth/sso/callback")
    assert _signed_in_as(client) is None


@pytest.mark.parametrize("was_admin, groups", [
    (False, ["staff", "speakr-admins"]),
    (True, ["staff"]),
], ids=["no grant", "no revoke"])
def test_pending_approval_sign_in_is_refused_before_the_admin_mapping(made, monkeypatch, was_admin, groups):
    """A known account that is pending approval is refused at the callback
    (302 to /login, no session), and the admin-group mapping does not run:
    neither a grant nor a revoke happens."""
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    claims = _claims(groups=groups)
    uid = _user(made, admin=was_admin, subject=claims["sub"], password=None, approved=False)
    _user(made, admin=True)  # another administrator stays
    with app.app_context():
        start = max_id()
    client = _session_client()
    with _approval_required(monkeypatch), _provider_answers(claims):
        resp = client.get("/auth/sso/callback", environ_base=_address())
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _signed_in_as(client) is None
    assert _flashes(client) == ["Your account is awaiting administrator approval."]
    user = _get(uid)
    assert user.sso_subject == claims["sub"]
    assert bool(user.is_admin) is was_admin
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (uid, {"reason": "pending_approval", "method": "sso"})]


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def test_native_server_flow_issues_no_code_outside_the_groups(made, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    claims = _claims(groups=["guests"])
    client = _session_client(sso_native_challenge=_challenge("v" * 64), sso_native_redirect=NATIVE_REDIRECT)
    with _provider_answers(claims):
        resp = client.get("/auth/sso/callback")
    assert resp.status_code == 302
    assert not resp.headers["Location"].startswith(NATIVE_REDIRECT)
    assert "code=" not in resp.headers["Location"]
    assert _by_subject(claims["sub"]) is None


def test_pending_approval_native_flow_issues_no_code_and_exchange_mints_no_token(made, monkeypatch):
    """The native variant of the callback refusal issues no code, and a code
    issued for the pending account is refused at exchange (403
    pending_approval) without minting a token."""
    from src.api.api_v1_parity import issue_native_sso_code
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    verifier = "v" * 64
    claims = _claims(groups=["staff", "speakr-admins"])
    uid = _user(made, subject=claims["sub"], password=None, approved=False)
    client = _session_client(sso_native_challenge=_challenge(verifier), sso_native_redirect=NATIVE_REDIRECT)
    with _approval_required(monkeypatch), _provider_answers(claims):
        resp = client.get("/auth/sso/callback", environ_base=_address())
        assert resp.status_code == 302 and "/login" in resp.headers["Location"]
        assert not resp.headers["Location"].startswith(NATIVE_REDIRECT)
        assert "code=" not in resp.headers["Location"]
        assert _signed_in_as(client) is None
        assert _get(uid).is_admin is False
        with app.app_context():
            before = APIToken.query.filter_by(user_id=uid).count()
            code = issue_native_sso_code(uid, _challenge(verifier), NATIVE_REDIRECT)
        exchange = app.test_client().post("/api/v1/auth/sso/exchange-code", json={
            "code": code, "code_verifier": verifier, "redirect_uri": NATIVE_REDIRECT})
        assert exchange.status_code == 403, exchange.get_json()
        assert exchange.get_json()["code"] == "pending_approval"
        assert "token" not in exchange.get_json()
        with app.app_context():
            assert APIToken.query.filter_by(user_id=uid).count() == before


def test_native_server_flow_signs_in_inside_the_groups_and_maps_the_admin_right(made, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    verifier = "v" * 64
    claims = _claims(groups=["staff", "speakr-admins"])
    client = _session_client(sso_native_challenge=_challenge(verifier), sso_native_redirect=NATIVE_REDIRECT)
    with _provider_answers(claims):
        resp = client.get("/auth/sso/callback")
    location = resp.headers["Location"]
    assert location.startswith(NATIVE_REDIRECT + "?code=")
    user = _by_subject(claims["sub"])
    made.append(user.id)
    assert user.is_admin is True
    ok = app.test_client().post("/api/v1/auth/sso/exchange-code", json={
        "code": location.split("code=", 1)[1], "code_verifier": verifier, "redirect_uri": NATIVE_REDIRECT})
    assert ok.status_code == 201 and ok.get_json()["token"]


def test_password_sign_in_is_not_affected(made, monkeypatch):
    """An account outside every group signs in with its password and keeps
    the admin right, whether or not it is linked to SSO."""
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    _user(made, admin=True)
    for subject in (None, f"pw-{uuid.uuid4().hex[:8]}"):
        uid = _user(made, admin=True, subject=subject)
        username = _get(uid).username
        resp = app.test_client().post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        assert resp.status_code == 201, resp.get_data(as_text=True)
        assert _get(uid).is_admin is True


def test_admin_mapping_failure_ends_the_sign_in(made, monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    claims = _claims(groups=["staff"])
    uid = _user(made, admin=True, subject=claims["sub"], password=None)
    client = _session_client()
    with _provider_answers(claims), patch("src.auth.sso_groups.sync_admin", side_effect=RuntimeError("db")):
        resp = client.get("/auth/sso/callback")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _signed_in_as(client) is None
    assert _get(uid).is_admin is True
