"""LDAP and Active Directory sign-in (src/auth/ldap_signin.py).

The directory is the MOCK_SYNC strategy of ldap3: a server in memory that
evaluates the real search filters and checks the bind passwords, so the
escaping of the typed login is tested against a filter parser and not
against a string comparison. The two functions that build the ldap3 Server
and Connection are replaced; everything above them is the code that runs
against a real server. The nested group search uses a matching rule that
the mock has not, so it is tested with a small stand-in connection. The
same paths against a real OpenLDAP server are in
tests/test_ldap_real_server.py.

SHARED-DB: every account of these tests has an address at ldap.test and is
removed afterwards, and the admin right of other accounts, when a test
takes it away, is given back.
"""
import logging
import os
import ssl
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from ldap3 import MOCK_SYNC, Connection, Server
from ldap3.core.exceptions import LDAPSocketOpenError

from src.app import app, bcrypt, db
from src.auth import ldap_signin
from src.models import (APIToken, LDAPAccountRevocation, LoginFailure, PendingLoginFailure, SystemSetting,
                        User)
from src.services import audit
from src.utils import system_settings
from tests.audit_log_support import max_id as _max_id, reset_audit_settings, rows_after
from tests.ldap_support import LDAP_NAMES, clear_ldap_env, get_user, remove_accounts, sign_in

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "dc=example,dc=test"
PEOPLE = f"ou=people,{BASE}"
GROUPS = f"ou=groups,{BASE}"
SERVICE_DN = f"cn=speakr,{BASE}"
SERVICE_PASSWORD = "service-Secret-91"
PASSWORD = "Directory-Pass-47!"
LOCAL_PASSWORD = "Local-Pass-83!"
ADDRESS = "10.20.30.40"


class MockDirectory:
    """An ldap3 server in memory, and the DNs of the user binds sent to it."""

    def __init__(self):
        self.server = Server("mock-directory")
        self.user_binds = []
        self.opened = 0
        self._admin = Connection(self.server, client_strategy=MOCK_SYNC)
        self._admin.strategy.add_entry(SERVICE_DN, {"objectClass": "person", "cn": "speakr",
                                                    "userPassword": SERVICE_PASSWORD})

    def connection(self, cfg, server, user, password):
        self.opened += 1
        if user != cfg["bind_dn"]:
            self.user_binds.append(user)
        return Connection(self.server, user=user, password=password, client_strategy=MOCK_SYNC,
                          raise_exceptions=False, read_only=True, auto_referrals=False)

    def add(self, uid=None, password=PASSWORD, groups=(), **attributes):
        """Add a person; returns (uid, email, entryUUID)."""
        uid = uid or f"u{uuid.uuid4().hex[:10]}"
        entry = {"objectClass": "inetOrgPerson", "uid": uid, "cn": f"Person {uid}",
                 "mail": f"{uid}@ldap.test", "entryUUID": f"tst-{uuid.uuid4()}",
                 "userPassword": password}
        if groups:
            entry["memberOf"] = list(groups)
        entry.update(attributes)
        entry = {key: value for key, value in entry.items() if value is not None}
        email, entry_uuid = entry.get("mail"), entry.get("entryUUID")
        # The mock keeps the dictionary and rewrites its values, so it gets a copy.
        self._admin.strategy.add_entry(f"uid={uid},{PEOPLE}", dict(entry))
        return uid, email, entry_uuid


@pytest.fixture
def directory(monkeypatch):
    """LDAP sign-in on, against a directory in memory."""
    clear_ldap_env(monkeypatch)
    monkeypatch.setenv("LDAP_ENABLED", "true")
    monkeypatch.setenv("LDAP_URL", "ldaps://ldap.example.test")
    monkeypatch.setenv("LDAP_BIND_DN", SERVICE_DN)
    monkeypatch.setenv("LDAP_BIND_PASSWORD", SERVICE_PASSWORD)
    monkeypatch.setenv("LDAP_USER_BASE", PEOPLE)
    mock = MockDirectory()
    monkeypatch.setattr(ldap_signin, "_server", lambda cfg: mock.server)
    monkeypatch.setattr(ldap_signin, "_connection", mock.connection)
    return mock


@pytest.fixture
def approval_required(monkeypatch):
    """REGISTRATION_REQUIRES_APPROVAL on through .env, with no saved value.
    The saved row is put back afterwards."""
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


@pytest.fixture(autouse=True)
def _clean():
    """The audit log is on; accounts at ldap.test are removed afterwards."""
    prev = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        PendingLoginFailure.query.delete()
        LDAPAccountRevocation.query.filter(LDAPAccountRevocation.ldap_id.like("tst-%")).delete(
            synchronize_session=False)
        db.session.commit()
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
    yield
    app.config["WTF_CSRF_ENABLED"] = prev
    with app.app_context():
        audit.flush()
        db.session.rollback()
        PendingLoginFailure.query.delete()
        LDAPAccountRevocation.query.filter(LDAPAccountRevocation.ldap_id.like("tst-%")).delete(
            synchronize_session=False)
        remove_accounts("%@ldap.test", with_tokens=True)
        db.session.commit()


@pytest.fixture(autouse=True)
def _no_ldap_settings_of_the_host(monkeypatch):
    clear_ldap_env(monkeypatch)


def _local(email=None, password=LOCAL_PASSWORD, **extra):
    """A Speakr account; returns its id."""
    extra.setdefault("approved", True)
    s = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(username=f"ld_{s}", email=email or f"ld_{s}@ldap.test",
                    password=bcrypt.generate_password_hash(password).decode() if password else None,
                    email_verified=True, **extra)
        db.session.add(user)
        db.session.commit()
        return user.id


def max_id():
    with app.app_context():
        return _max_id()


def _get(uid):
    return get_user(uid)


def _by_ldap_id(ldap_id):
    with app.app_context():
        db.session.rollback()
        return User.query.filter_by(ldap_id=ldap_id).first()


def _address():
    """An address of its own for a test that reads auth.login.failed rows:
    one row is kept per minute for each address and account."""
    import random
    return f"10.{random.randint(100, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"


def _auth(login, password, address=ADDRESS):
    """(user id or None, refusal, method) of one password sign-in."""
    return sign_in(login, password, address)


def _client(uid=None):
    client = app.test_client()
    if uid is not None:
        user = _get(uid)
        with client.session_transaction() as sess:
            sess["_user_id"] = user.get_id()
            sess["_fresh"] = True
    return client


def _signed_in_as(client):
    with client.session_transaction() as sess:
        return sess.get("_user_id")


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


# --- Settings -----------------------------------------------------------------

def test_group_settings_are_separated_by_semicolons_since_a_dn_has_commas():
    value = f" cn=staff,{GROUPS} ; Speakr Admins;;\n cn=it,{GROUPS}; "
    assert ldap_signin.group_names(value) == (f"cn=staff,{GROUPS}", "Speakr Admins", f"cn=it,{GROUPS}")
    assert ldap_signin.group_names(None) == ()
    assert ldap_signin.group_names("staff, with comma") == ("staff, with comma",)


@pytest.mark.parametrize("member_of, configured, expected", [
    # A full DN, in another letter case and with optional spaces.
    ([f"CN=Staff,OU=Groups,DC=example,DC=test"], [f"cn=staff, ou=groups, dc=example, dc=test"], True),
    # The CN alone.
    ([f"CN=Speakr Users,{GROUPS}"], ["speakr users"], True),
    # A comma inside the CN is part of the name.
    ([f"CN=Doe\\, Team,{GROUPS}"], ["doe, team"], True),
    ([f"CN=Doe\\, Team,{GROUPS}"], [f"cn=Doe\\, Team,{GROUPS}"], True),
    # The same CN in another container is another DN.
    ([f"cn=staff,ou=other,{BASE}"], [f"cn=staff,{GROUPS}"], False),
    # A name that is only the start of a CN.
    ([f"cn=staff-admins,{GROUPS}"], ["staff"], False),
    ([], ["staff"], False),
    ([f"cn=staff,{GROUPS}"], [], False),
])
def test_group_match(member_of, configured, expected):
    assert ldap_signin.in_groups(member_of, configured) is expected


def test_the_binary_object_guid_is_written_as_its_guid_string():
    guid = uuid.UUID("3f2504e0-4f89-11d3-9a0c-0305e82c3301")
    assert ldap_signin.directory_id("objectGUID", [guid.bytes_le]) == str(guid)
    assert ldap_signin.directory_id("ObjectGuid", [guid.bytes_le]) == str(guid)
    # entryUUID is text already.
    assert ldap_signin.directory_id("entryUUID", [b"9c2a7c1e-1111-4222-8333-444455556666"]) == \
        "9c2a7c1e-1111-4222-8333-444455556666"
    # Another binary value is written as hexadecimal digits.
    assert ldap_signin.directory_id("objectSid", [b"\x01\x05\xff\xfe"]) == "0105fffe"
    assert ldap_signin.directory_id("entryUUID", []) is None
    assert ldap_signin.directory_id("uid", [b"x" * 256]) is None


def _cfg(monkeypatch, **values):
    base = {"LDAP_ENABLED": "true", "LDAP_URL": "ldaps://ldap.example.test", "LDAP_BIND_DN": SERVICE_DN,
            "LDAP_BIND_PASSWORD": SERVICE_PASSWORD, "LDAP_USER_BASE": PEOPLE}
    base.update(values)
    for name, value in base.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    return ldap_signin.get_ldap_config()


def test_ldap_is_off_by_default(monkeypatch):
    assert ldap_signin.is_ldap_enabled() is False
    assert ldap_signin.is_ldap_flag_on() is False
    _cfg(monkeypatch, LDAP_ENABLED="false")
    assert ldap_signin.is_ldap_enabled() is False


def test_complete_settings_turn_it_on(monkeypatch):
    cfg = _cfg(monkeypatch)
    assert ldap_signin.config_problems(cfg) == []
    assert ldap_signin.config_warnings(cfg) == []
    assert ldap_signin.is_ldap_enabled() is True
    assert ldap_signin.transport(cfg) == "ldaps"
    assert cfg["tls_verify"] is True and cfg["auto_register"] is True and cfg["link_by_email"] is True
    assert cfg["nested_groups"] is False and cfg["timeout"] == 10.0


@pytest.mark.parametrize("missing", ["LDAP_URL", "LDAP_BIND_DN", "LDAP_BIND_PASSWORD", "LDAP_USER_BASE"])
def test_a_missing_setting_keeps_it_off(monkeypatch, missing):
    cfg = _cfg(monkeypatch, **{missing: None})
    assert any(missing in problem for problem in ldap_signin.config_problems(cfg))
    assert ldap_signin.is_ldap_enabled() is False


def test_plain_ldap_needs_an_explicit_setting(monkeypatch):
    cfg = _cfg(monkeypatch, LDAP_URL="ldap://ldap.example.test")
    assert ldap_signin.transport(cfg) == "plaintext"
    assert any("unencrypted" in problem for problem in ldap_signin.config_problems(cfg))
    assert ldap_signin.is_ldap_enabled() is False

    cfg = _cfg(monkeypatch, LDAP_URL="ldap://ldap.example.test", LDAP_START_TLS="true")
    assert ldap_signin.transport(cfg) == "starttls"
    assert ldap_signin.config_problems(cfg) == [] and ldap_signin.config_warnings(cfg) == []

    cfg = _cfg(monkeypatch, LDAP_URL="ldap://ldap.example.test", LDAP_START_TLS="false",
               LDAP_ALLOW_PLAINTEXT="true")
    assert ldap_signin.config_problems(cfg) == []
    assert any("unencrypted" in warning for warning in ldap_signin.config_warnings(cfg))


@pytest.mark.parametrize("url", ["ldap.example.test", "http://ldap.example.test", "ldaps://",
                                 "ldaps://user:pw@ldap.example.test", "ldaps://ldap.example.test/dc=x",
                                 "ldaps://ldap.example.test:notaport"])
def test_an_unreadable_url_keeps_it_off(monkeypatch, url):
    cfg = _cfg(monkeypatch, LDAP_URL=url)
    assert ldap_signin.transport(cfg) is None
    assert ldap_signin.config_problems(cfg)


def test_a_filter_without_the_placeholder_and_a_bad_attribute_name_keep_it_off(monkeypatch):
    assert any("{login}" in p for p in ldap_signin.config_problems(_cfg(monkeypatch, LDAP_USER_FILTER="(uid=ann)")))
    cfg = _cfg(monkeypatch, LDAP_USER_FILTER=None, LDAP_ID_ATTRIBUTE="entry uuid)(")
    assert any("LDAP_ID_ATTRIBUTE" in p for p in ldap_signin.config_problems(cfg))
    cfg = _cfg(monkeypatch, LDAP_ID_ATTRIBUTE=None, LDAP_CA_CERT_PATH="/nonexistent/ca.pem")
    assert any("LDAP_CA_CERT_PATH" in p for p in ldap_signin.config_problems(cfg))


def test_the_timeout_setting(monkeypatch):
    assert _cfg(monkeypatch, LDAP_TIMEOUT="4")["timeout"] == 4.0
    for bad in ("0", "-3", "abc", "1000"):
        assert _cfg(monkeypatch, LDAP_TIMEOUT=bad)["timeout"] == 10.0


def test_the_bind_password_can_come_from_a_file(monkeypatch, tmp_path):
    secret = tmp_path / "bind"
    secret.write_text("from-a-file-77\n", encoding="utf-8")
    monkeypatch.setenv("LDAP_BIND_PASSWORD_FILE", str(secret))
    assert _cfg(monkeypatch, LDAP_BIND_PASSWORD=None)["bind_password"] == "from-a-file-77"


def test_tls_rules_of_the_server_object(monkeypatch, tmp_path):
    ca = tmp_path / "ca.pem"
    ca.write_text("placeholder", encoding="utf-8")
    server = ldap_signin._server(_cfg(monkeypatch, LDAP_CA_CERT_PATH=str(ca), LDAP_TIMEOUT="7"))
    assert server.ssl is True and server.port == 636 and server.host == "ldap.example.test"
    assert server.tls.validate == ssl.CERT_REQUIRED and server.tls.ca_certs_file == str(ca)
    assert server.connect_timeout == 7.0

    server = ldap_signin._server(_cfg(monkeypatch, LDAP_CA_CERT_PATH=None, LDAP_URL="ldap://ldap.example.test:3389",
                                      LDAP_START_TLS="true"))
    assert server.ssl is False and server.port == 3389
    assert server.tls.validate == ssl.CERT_REQUIRED and server.tls.ca_certs_file is None

    server = ldap_signin._server(_cfg(monkeypatch, LDAP_URL="ldaps://ldap.example.test", LDAP_TLS_VERIFY="false"))
    assert server.tls.validate == ssl.CERT_NONE

    cfg = _cfg(monkeypatch, LDAP_URL="ldap://ldap.example.test", LDAP_START_TLS="false",
               LDAP_ALLOW_PLAINTEXT="true", LDAP_TLS_VERIFY="true")
    assert ldap_signin._server(cfg).tls is None
    connection = ldap_signin._connection(cfg, ldap_signin._server(cfg), "cn=x", "pw")
    assert connection.auto_referrals is False and connection.receive_timeout == 7.0
    assert connection.raise_exceptions is False and connection.read_only is True


def test_startup_line_never_has_the_bind_password(monkeypatch, caplog):
    log = logging.getLogger("ldap-startup-test")
    _cfg(monkeypatch, LDAP_TLS_VERIFY="false")
    with caplog.at_level(logging.DEBUG):
        ldap_signin.log_startup(log)
    text = caplog.text
    assert "LDAP sign-in is on" in text and "ldap.example.test:636 (ldaps)" in text
    assert "LDAP_TLS_VERIFY=false" in text
    assert SERVICE_PASSWORD not in text

    caplog.clear()
    _cfg(monkeypatch, LDAP_URL="ldap://ldap.example.test", LDAP_TLS_VERIFY=None)
    with caplog.at_level(logging.DEBUG):
        ldap_signin.log_startup(log)
    assert "LDAP sign-in is off although LDAP_ENABLED=true" in caplog.text
    assert SERVICE_PASSWORD not in caplog.text

    caplog.clear()
    _cfg(monkeypatch, LDAP_ENABLED="false")
    with caplog.at_level(logging.DEBUG):
        ldap_signin.log_startup(log)
    assert caplog.text == ""


def test_the_typed_login_is_escaped_in_the_filter(monkeypatch):
    cfg = _cfg(monkeypatch, LDAP_USER_FILTER="(&(objectClass=user)(|(sAMAccountName={login})(mail={login})))")
    assert ldap_signin.user_filter(cfg, "a*)(uid=*\\\x00") == \
        "(&(objectClass=user)(|(sAMAccountName=a\\2a\\29\\28uid=\\2a\\5c\\00)(mail=a\\2a\\29\\28uid=\\2a\\5c\\00)))"


def test_ldap3_is_not_imported_until_it_is_used():
    code = ("import sys; import src.app; import src.auth.ldap_signin; "
            "assert 'ldap3' not in sys.modules, 'ldap3 was imported at startup'")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                            env={**os.environ, "LDAP_ENABLED": "true"}, timeout=110)
    assert result.returncode == 0, result.stderr[-2000:]


# --- LDAP off: today's behavior -------------------------------------------------

def test_with_ldap_off_the_directory_is_never_asked(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("the directory was asked with LDAP off")
    monkeypatch.setattr(ldap_signin, "_server", refuse)
    monkeypatch.setattr(ldap_signin, "_connection", refuse)
    monkeypatch.setattr(ldap_signin, "sign_in", refuse)
    uid = _local()
    email = _get(uid).email
    assert _auth(email, LOCAL_PASSWORD) == (uid, None, "password")
    assert _auth(email, "wrong") == (uid, "bad_password", "password")
    assert _auth("nobody@ldap.test", "x") == (None, "unknown_account", "password")
    nopw = _local(password=None)
    assert _auth(_get(nopw).email, "x") == (nopw, "no_local_password", "password")


def test_with_ldap_off_a_linked_account_is_an_account_without_a_password(monkeypatch):
    """Turning LDAP off: the reset link works again, as for any account with no password."""
    uid = _local(password=None, ldap_id=f"tst-{uuid.uuid4()}")
    assert ldap_signin.is_ldap_managed(_get(uid)) is False
    assert _auth(_get(uid).email, "x") == (uid, "no_local_password", "password")
    with patch("src.api.auth.is_smtp_configured", return_value=True), \
            patch("src.api.auth.send_password_reset_email") as send:
        app.test_client().post("/forgot-password", data={"email": _get(uid).email})
    assert send.call_count == 1


def test_with_ldap_off_the_login_form_refuses_a_login_that_is_no_email_address():
    with patch("src.api.auth.authenticate_password_credentials") as check:
        resp = app.test_client().post("/login", data={"email": "ann", "password": "x"})
    assert resp.status_code == 200 and check.call_count == 0


# --- Sign-in --------------------------------------------------------------------

def test_first_sign_in_creates_an_account_without_a_password(directory):
    uid_attr, email, ldap_id = directory.add(cn="Ann Example")
    start = max_id()
    client = app.test_client()
    resp = client.post("/login", data={"email": uid_attr, "password": PASSWORD})
    assert resp.status_code == 302, resp.get_data(as_text=True)[:400]
    user = _by_ldap_id(ldap_id)
    assert user is not None and _signed_in_as(client) == user.get_id()
    assert user.password is None and user.email == email and user.name == "Ann Example"
    assert user.username == uid_attr[:20] and user.is_admin is False
    assert user.sso_subject is None and user.sso_provider is None
    with app.app_context():
        from src.services.storage_quota import default_quota_mb
        assert user.storage_quota_mb == default_quota_mb()
        rows = rows_after(start, event="auth.login.succeeded")
        assert [(r.actor_user_id, r.details) for r in rows] == [(user.id, {"method": "ldap", "remember": False})]
    assert directory.user_binds == [f"uid={uid_attr},{PEOPLE}"]


def test_sign_in_by_email_and_a_second_sign_in_use_the_same_account(directory):
    uid_attr, email, ldap_id = directory.add()
    first = _auth(uid_attr, PASSWORD)
    assert first[1:] == (None, "ldap")
    assert _auth(email.upper(), PASSWORD) == first
    with app.app_context():
        assert User.query.filter_by(ldap_id=ldap_id).count() == 1


def test_a_correct_password_over_72_bytes_reaches_the_directory_bind_untruncated(directory, monkeypatch):
    long_directory_password = "Directory-" + "P" * 70
    assert len(long_directory_password.encode("utf-8")) == 80
    uid_attr, _email, ldap_id = directory.add(password=long_directory_password)
    seen_at_bind = []
    real_connection = directory.connection

    def recording_connection(cfg, server, user, bind_password):
        if user != cfg["bind_dn"]:
            seen_at_bind.append(bind_password)
        return real_connection(cfg, server, user, bind_password)

    monkeypatch.setattr(ldap_signin, "_connection", recording_connection)
    uid, refusal, method = _auth(uid_attr, long_directory_password)
    assert refusal is None and method == "ldap" and uid is not None
    assert seen_at_bind == [long_directory_password]
    assert directory.user_binds == [f"uid={uid_attr},{PEOPLE}"]
    assert _by_ldap_id(ldap_id).id == uid


def test_an_empty_password_is_refused_before_any_connection(directory):
    uid_attr, _email, ldap_id = directory.add()
    with app.test_request_context(environ_base={"REMOTE_ADDR": ADDRESS}):
        for empty in ("", None):
            assert ldap_signin.sign_in(uid_attr, empty) == (None, "bad_password")
    assert _auth(uid_attr, "")[1] is not None
    assert directory.opened == 0 and directory.user_binds == []
    assert _by_ldap_id(ldap_id) is None


def test_a_bind_function_refuses_an_empty_password_itself(directory):
    entry = ldap_signin.DirectoryEntry(dn=f"uid=x,{PEOPLE}", ldap_id="tst-x")
    assert ldap_signin.check_password(ldap_signin.get_ldap_config(), entry, "") is False
    assert directory.opened == 0


@pytest.mark.parametrize("login", ["*", "u*", "*)(uid=*", "x)(|(uid=*", "*)(objectClass=*", "\\2a", "a\x00b",
                                   "(", ")", "\\", "x" * 300, "   "])
def test_filter_characters_in_the_login_match_nobody(directory, login):
    _uid, _email, ldap_id = directory.add()
    uid, refusal, _method = _auth(login, PASSWORD)
    assert uid is None and refusal == "unknown_account"
    assert directory.user_binds == []
    assert _by_ldap_id(ldap_id) is None


def test_a_login_with_filter_characters_in_the_directory_is_found_literally(directory):
    uid_attr, _email, ldap_id = directory.add(uid=f"o(brien)*{uuid.uuid4().hex[:6]}")
    uid, refusal, _method = _auth(uid_attr, PASSWORD)
    assert refusal is None and _by_ldap_id(ldap_id).id == uid


def test_no_entry_is_an_unknown_account_and_sends_no_user_bind(directory):
    directory.add()
    start = max_id()
    assert _auth("nobody-here", PASSWORD, address=_address()) == (None, "unknown_account", "ldap")
    assert directory.user_binds == []
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (None, {"reason": "unknown_account", "method": "ldap"})]


def test_more_than_one_entry_is_refused_and_sends_no_user_bind(directory, monkeypatch, caplog):
    shared = f"team-{uuid.uuid4().hex[:8]}"
    _u1, _e1, id1 = directory.add(description=shared)
    _u2, _e2, id2 = directory.add(description=shared)
    monkeypatch.setenv("LDAP_USER_FILTER", "(|(uid={login})(description={login}))")
    with caplog.at_level(logging.DEBUG):
        assert _auth(shared, PASSWORD) == (None, "ldap_ambiguous", "ldap")
    assert directory.user_binds == []
    assert _by_ldap_id(id1) is None and _by_ldap_id(id2) is None
    assert "more than one entry" in caplog.text and shared not in caplog.text


def test_a_wrong_password_is_refused_and_creates_nothing(directory):
    uid_attr, _email, ldap_id = directory.add()
    assert _auth(uid_attr, "not-the-password") == (None, "bad_password", "ldap")
    assert _by_ldap_id(ldap_id) is None
    assert directory.user_binds == [f"uid={uid_attr},{PEOPLE}"]


def test_an_entry_without_the_id_attribute_is_refused(directory, caplog):
    uid_attr, _email, _id = directory.add(entryUUID=None)
    with caplog.at_level(logging.ERROR):
        assert _auth(uid_attr, PASSWORD) == (None, "ldap_no_id", "ldap")
    assert directory.user_binds == [] and "LDAP_ID_ATTRIBUTE" in caplog.text


def test_binary_object_guid_as_the_id(directory, monkeypatch):
    guid = uuid.uuid4()
    monkeypatch.setenv("LDAP_ID_ATTRIBUTE", "objectGUID")
    monkeypatch.setenv("LDAP_USER_FILTER", "(|(sAMAccountName={login})(mail={login}))")
    monkeypatch.setenv("LDAP_USERNAME_ATTRIBUTE", "sAMAccountName")
    monkeypatch.setenv("LDAP_NAME_ATTRIBUTE", "displayName")
    sam = f"s{uuid.uuid4().hex[:8]}"
    directory.add(objectGUID=guid.bytes_le, sAMAccountName=sam, displayName="Sam Account", entryUUID=None)
    uid, refusal, _method = _auth(sam, PASSWORD)
    assert refusal is None
    user = _get(uid)
    assert user.ldap_id == str(guid) and user.username == sam and user.name == "Sam Account"
    # The same entry is found again by the GUID.
    assert _auth(sam, PASSWORD)[0] == uid


def test_an_entry_without_an_email_gets_a_placeholder_address(directory):
    uid_attr, _email, ldap_id = directory.add(mail=None)
    uid, refusal, _method = _auth(uid_attr, PASSWORD)
    assert refusal is None
    user = _get(uid)
    try:
        assert user.email.startswith("ldap-") and user.email.endswith("@placeholder.local")
        assert user.ldap_id == ldap_id
    finally:
        with app.app_context():
            db.session.delete(db.session.get(User, uid))
            db.session.commit()


def test_email_verification_is_not_asked_of_a_directory_account(directory):
    uid_attr, _email, _id = directory.add()
    with patch("src.api.auth.is_email_verification_required", return_value=True):
        uid, refusal, _method = _auth(uid_attr, PASSWORD)
    assert refusal is None and _get(uid).email_verified is not True


# --- Local accounts stay local --------------------------------------------------

def test_a_local_account_signs_in_while_the_directory_is_down(directory, monkeypatch):
    def down(*_args, **_kwargs):
        raise AssertionError("the directory was asked for a correct local password")
    monkeypatch.setattr(ldap_signin, "sign_in", down)
    uid = _local(is_admin=True)
    assert _auth(_get(uid).email, LOCAL_PASSWORD) == (uid, None, "password")


def test_a_directory_that_cannot_be_reached_refuses_and_logs_no_secret(directory, monkeypatch, caplog):
    def unreachable(cfg, server, user, password):
        raise LDAPSocketOpenError("socket connection error while opening: [Errno 111] Connection refused")
    monkeypatch.setattr(ldap_signin, "_connection", unreachable)
    uid = _local()
    start = max_id()
    with caplog.at_level(logging.DEBUG):
        address = _address()
        assert _auth("someone", PASSWORD, address=address) == (None, "ldap_unavailable", "ldap")
        # A wrong local password stays the failure of the local account.
        assert _auth(_get(uid).email, "Wrong-Local-1!", address=address) == (uid, "bad_password", "password")
    assert "LDAP sign-in could not be checked" in caplog.text and "Connection refused" in caplog.text
    for secret in (PASSWORD, SERVICE_PASSWORD, "Wrong-Local-1!", "someone"):
        assert secret not in caplog.text
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert [(r.target_user_id, r.details) for r in rows] == [
            (None, {"reason": "ldap_unavailable", "method": "ldap"}),
            (uid, {"reason": "bad_password", "method": "password"})]


def test_a_refused_service_bind_is_unavailable(directory, monkeypatch, caplog):
    uid_attr, _email, ldap_id = directory.add()
    monkeypatch.setenv("LDAP_BIND_PASSWORD", "not-the-service-password")
    with caplog.at_level(logging.DEBUG):
        assert _auth(uid_attr, PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert "service bind as LDAP_BIND_DN was refused" in caplog.text
    assert "not-the-service-password" not in caplog.text and PASSWORD not in caplog.text
    assert directory.user_binds == [] and _by_ldap_id(ldap_id) is None


def test_a_wrong_local_password_is_counted_once(directory):
    uid = _local()
    email = _get(uid).email
    directory.add(mail=email)  # the directory knows the address too
    assert _auth(email, "Wrong-1!") == (uid, "bad_password", "ldap")
    with app.app_context():
        rows = LoginFailure.query.filter_by(user_id=uid).all()
        assert [(r.address, r.failed_count) for r in rows] == [(ADDRESS, 1)]


def test_passwords_and_logins_are_never_logged(directory, caplog):
    uid_attr, email, _id = directory.add()
    local = _local()
    typed = ["Typed-Secret-Aa1!", "Typed-Secret-Bb2!", "Typed-Secret-Cc3!"]
    with caplog.at_level(logging.DEBUG):
        assert _auth(uid_attr, typed[0])[1] == "bad_password"
        assert _auth("Typed-Secret-Cc3!", typed[1])[1] == "unknown_account"
        assert _auth(_get(local).email, typed[1])[1] == "bad_password"
        assert _auth(uid_attr, PASSWORD)[1] is None
        assert _auth(email, PASSWORD)[1] is None
    for secret in typed + [PASSWORD, SERVICE_PASSWORD]:
        assert secret not in caplog.text, secret
    for record in caplog.records:
        assert PASSWORD not in repr(record.args) and PASSWORD not in str(record.msg)


# --- The sign-in lock of Speakr -------------------------------------------------

def test_the_lock_stops_binds_for_a_known_account(directory):
    uid_attr, _email, _id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    directory.user_binds.clear()
    for _ in range(5):
        assert _auth(uid_attr, "wrong-guess") == (uid, "bad_password", "ldap")
    assert len(directory.user_binds) == 5
    # Locked: also the right password is refused, and nothing reaches the directory.
    assert _auth(uid_attr, PASSWORD) == (uid, "locked", "ldap")
    assert _auth(uid_attr, "wrong-guess") == (uid, "locked", "ldap")
    assert len(directory.user_binds) == 5
    # Another address is not locked.
    assert _auth(uid_attr, PASSWORD, address="10.20.30.41") == (uid, None, "ldap")


def test_a_successful_sign_in_clears_the_count(directory):
    uid_attr, _email, _id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    for _ in range(4):
        _auth(uid_attr, "wrong-guess")
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    for _ in range(4):
        assert _auth(uid_attr, "wrong-guess")[1] == "bad_password"
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")


def test_the_lock_also_counts_for_an_entry_without_an_account(directory):
    uid_attr, _email, ldap_id = directory.add()
    for _ in range(5):
        assert _auth(uid_attr, "wrong-guess") == (None, "bad_password", "ldap")
    assert _auth(uid_attr, PASSWORD) == (None, "locked", "ldap")
    assert len(directory.user_binds) == 5 and _by_ldap_id(ldap_id) is None
    assert _auth(uid_attr, PASSWORD, address="10.20.30.41")[1] is None


def test_pending_failures_are_shared_through_the_database(directory):
    uid_attr, _email, ldap_id = directory.add()
    key = ldap_signin._pending_key(ldap_id, ADDRESS)
    for _ in range(2):
        assert _auth(uid_attr, "wrong-guess") == (None, "bad_password", "ldap")
    # A second app context has its own session. The failures it adds reach
    # the same threshold, because the count lives in the database and not
    # in the memory of one process.
    with app.app_context():
        for _ in range(3):
            ldap_signin._pending_record(key, 5, 15)
        db.session.expire_all()
        assert ldap_signin._pending_is_locked(key) is True
        row = PendingLoginFailure.query.filter_by(pending_key=key).one()
        assert row.failed_count == 0
        assert row.locked_until is not None and row.locked_until > datetime.utcnow()
        with app.test_request_context(environ_base={"REMOTE_ADDR": ADDRESS}):
            assert ldap_signin.sign_in(uid_attr, PASSWORD) == (None, "locked")
    assert _auth(uid_attr, PASSWORD) == (None, "locked", "ldap")
    assert len(directory.user_binds) == 2 and _by_ldap_id(ldap_id) is None


def test_filling_the_pending_store_does_not_unlock_a_locked_entry(directory, monkeypatch):
    monkeypatch.setattr(ldap_signin, "_PENDING_MAX_KEYS", 3)
    uid_attr, _email, ldap_id = directory.add()
    for _ in range(5):
        assert _auth(uid_attr, "wrong-guess") == (None, "bad_password", "ldap")
    locked_key = ldap_signin._pending_key(ldap_id, ADDRESS)
    old = datetime.utcnow() - timedelta(hours=2)
    filler_keys = []
    with app.app_context():
        # Even an old locked row is not evictable: only the two unlocked
        # filler rows below are.
        PendingLoginFailure.query.filter_by(pending_key=locked_key).one().updated_at = old
        for index in range(2):
            filler_key = ldap_signin._pending_key(f"filler-{ldap_id}-{index}", ADDRESS)
            filler_keys.append(filler_key)
            db.session.add(PendingLoginFailure(pending_key=filler_key, failed_count=1,
                                               locked_until=None,
                                               updated_at=old + timedelta(minutes=index)))
        db.session.commit()

    def present(*keys):
        with app.app_context():
            db.session.expire_all()
            return {row.pending_key for row in PendingLoginFailure.query.filter(
                PendingLoginFailure.pending_key.in_(list(keys))).all()}

    # Room for one new row: the oldest unlocked old row goes, the locked
    # entry stays locked.
    new_key = ldap_signin._pending_key(f"new-{ldap_id}", ADDRESS)
    with app.app_context():
        ldap_signin._pending_record(new_key, 5, 15)
    keys = present(locked_key, new_key, *filler_keys)
    assert locked_key in keys and new_key in keys and filler_keys[1] in keys
    assert filler_keys[0] not in keys
    assert _auth(uid_attr, PASSWORD) == (None, "locked", "ldap")

    # Past capacity again: the last old unlocked row goes first. With no
    # old unlocked row left, a further new failure is not stored at all
    # rather than unlocking the locked entry or clearing the store.
    another_key = ldap_signin._pending_key(f"another-{ldap_id}", ADDRESS)
    blocked_key = ldap_signin._pending_key(f"blocked-{ldap_id}", ADDRESS)
    with app.app_context():
        ldap_signin._pending_record(another_key, 5, 15)
        ldap_signin._pending_record(blocked_key, 5, 15)
        db.session.expire_all()
        assert ldap_signin._pending_is_locked(locked_key) is True
        assert PendingLoginFailure.query.filter_by(pending_key=blocked_key).first() is None
    keys = present(locked_key, new_key, another_key, *filler_keys)
    assert locked_key in keys and another_key in keys
    assert filler_keys[1] not in keys
    assert _auth(uid_attr, PASSWORD) == (None, "locked", "ldap")
    assert _by_ldap_id(ldap_id) is None


def test_a_locked_local_account_does_not_reach_the_directory(directory):
    uid = _local()
    email = _get(uid).email
    directory.add(mail=email)
    for _ in range(5):
        _auth(email, "Wrong-1!")
    binds = len(directory.user_binds)
    assert _auth(email, PASSWORD)[1] == "locked"
    assert len(directory.user_binds) == binds


def test_with_the_lock_off_nothing_is_counted(directory):
    from src.models import SystemSetting
    uid_attr, _email, _id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    with app.app_context():
        previous = SystemSetting.get_setting("login_max_failed_attempts", None)
        SystemSetting.set_setting("login_max_failed_attempts", "0", setting_type="integer")
    try:
        for _ in range(7):
            assert _auth(uid_attr, "wrong-guess")[1] == "bad_password"
        assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    finally:
        with app.app_context():
            SystemSetting.set_setting("login_max_failed_attempts",
                                      str(previous) if previous is not None else "5", setting_type="integer")


# --- Linking an existing account ------------------------------------------------

def test_an_account_with_the_same_email_is_linked(directory):
    uid = _local(name="Old Name")
    email = _get(uid).email
    with app.app_context():
        user = db.session.get(User, uid)
        user.session_version = 3
        user.password_reset_token = "x" * 64
        db.session.add(APIToken(user_id=uid, token_hash=uuid.uuid4().hex * 2, name="before"))
        db.session.commit()
    old_session = _client(uid)
    uid_attr, _email, ldap_id = directory.add(mail=email, cn="New Name")
    start = max_id()

    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    user = _get(uid)
    assert user.ldap_id == ldap_id and user.password is None and user.name == "New Name"
    assert user.session_version == 4 and user.password_reset_token is None
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 0
        assert User.query.filter(User.email == email).count() == 1
        assert [r.target_user_id for r in rows_after(start, event="auth.ldap.linked")] == [uid]
        assert len(rows_after(start, event="token.revoked")) == 1
    # The browser session from before the link has ended.
    assert old_session.get("/account").status_code == 302
    # The local password is gone, and the directory password is the way in.
    assert _auth(email, LOCAL_PASSWORD)[1] == "bad_password"
    assert _auth(email, PASSWORD) == (uid, None, "ldap")


def test_with_linking_off_an_account_with_the_same_email_is_not_touched(directory, monkeypatch, caplog):
    monkeypatch.setenv("LDAP_LINK_BY_EMAIL", "false")
    uid = _local()
    email = _get(uid).email
    uid_attr, _email, ldap_id = directory.add(mail=email)
    with caplog.at_level(logging.WARNING):
        assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_ACCOUNT, "ldap")
    assert "LDAP_LINK_BY_EMAIL is false" in caplog.text
    user = _get(uid)
    assert user.ldap_id is None and user.password is not None and _by_ldap_id(ldap_id) is None
    assert _auth(email, LOCAL_PASSWORD) == (uid, None, "password")


def test_an_account_linked_to_sso_is_not_linked_by_email(directory, caplog):
    uid = _local(password=None, sso_provider="Test", sso_subject=f"sub-{uuid.uuid4().hex}")
    uid_attr, _email, ldap_id = directory.add(mail=_get(uid).email)
    with caplog.at_level(logging.WARNING):
        assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_ACCOUNT, "ldap")
    assert "linked to SSO" in caplog.text
    user = _get(uid)
    assert user.ldap_id is None and user.sso_subject is not None and _by_ldap_id(ldap_id) is None


def test_an_account_of_another_entry_is_not_linked_by_email(directory):
    other_id = f"tst-{uuid.uuid4()}"
    uid = _local(password=None, ldap_id=other_id)
    uid_attr, _email, ldap_id = directory.add(mail=_get(uid).email)
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_ACCOUNT, "ldap")
    assert _get(uid).ldap_id == other_id and _by_ldap_id(ldap_id) is None


def test_a_wrong_password_links_nothing(directory):
    uid = _local()
    email = _get(uid).email
    uid_attr, _email, _id = directory.add(mail=email)
    assert _auth(uid_attr, "wrong-guess") == (uid, "bad_password", "ldap")
    user = _get(uid)
    assert user.ldap_id is None and user.password is not None


def test_auto_registration_off(directory, monkeypatch):
    monkeypatch.setenv("LDAP_AUTO_REGISTER", "false")
    uid_attr, _email, ldap_id = directory.add()
    # No account: refused, and the password is not sent to the directory.
    assert _auth(uid_attr, PASSWORD) == (None, "ldap_registration_closed", "ldap")
    assert directory.user_binds == [] and _by_ldap_id(ldap_id) is None
    # An account that exists is linked and signs in.
    uid = _local()
    uid_attr2, _email2, ldap_id2 = directory.add(mail=_get(uid).email)
    assert _auth(uid_attr2, PASSWORD) == (uid, None, "ldap")
    assert _get(uid).ldap_id == ldap_id2
    assert _auth(uid_attr2, PASSWORD) == (uid, None, "ldap")


# --- Profile ----------------------------------------------------------------------

def test_name_and_email_follow_the_directory(directory):
    uid_attr, _email, ldap_id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    dn = f"uid={uid_attr},{PEOPLE}"
    new_email = f"renamed-{uuid.uuid4().hex[:8]}@ldap.test"
    directory.server.dit[dn]["mail"] = [new_email.encode()]
    directory.server.dit[dn]["cn"] = [b"Renamed Person"]
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    user = _get(uid)
    assert user.email == new_email and user.name == "Renamed Person" and user.ldap_id == ldap_id


def test_an_email_of_another_account_is_not_taken(directory, caplog):
    uid_attr, email, _id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    other = _local()
    directory.server.dit[f"uid={uid_attr},{PEOPLE}"]["mail"] = [_get(other).email.encode()]
    with caplog.at_level(logging.WARNING):
        assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    assert "the stored email was kept" in caplog.text
    assert _get(uid).email == email and _get(other).ldap_id is None and _get(other).password is not None


# --- Deleted accounts ---------------------------------------------------------------

def test_deleting_an_ldap_account_revokes_the_directory_identity(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    admin_group = [f"cn=speakr-admins,{GROUPS}"]
    uid_attr, email, ldap_id = directory.add(groups=admin_group)
    uid = _auth(uid_attr, PASSWORD)[0]
    assert _get(uid).is_admin
    admin = _local(is_admin=True)
    resp = _client(admin).delete(f"/admin/users/{uid}")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _get(uid) is None
    with app.app_context():
        rows = LDAPAccountRevocation.query.filter_by(ldap_id=ldap_id).all()
        assert len(rows) == 1 and rows[0].created_at is not None
    from src.utils.localization import translate
    with app.test_request_context():
        message = translate("server.flash.ldapAccountRevoked")
    # A wrong password does not reveal the revocation.
    wrong = _auth(uid_attr, "wrong-guess", address=_address())
    assert wrong == (None, "bad_password", "ldap")
    # The allowed-group check runs before the revocation.
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "staff")
    assert _auth(uid_attr, PASSWORD, address=_address()) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    monkeypatch.delenv("LDAP_ALLOWED_GROUPS")
    assert audit.flush(timeout=15)
    start = max_id()
    assert _auth(uid_attr, PASSWORD, address=_address()) == (None, ldap_signin.REFUSAL_REVOKED, "ldap")
    assert _by_ldap_id(ldap_id) is None
    with app.app_context():
        assert User.query.filter_by(email=email).count() == 0
        assert User.query.filter_by(ldap_id=ldap_id).count() == 0
        failures = rows_after(start, event="auth.login.failed")
        assert [(r.details, r.actor_kind) for r in failures] == [
            ({"reason": "ldap_account_revoked", "method": "ldap"}, "anonymous")]
    client = app.test_client()
    resp = client.post("/login", data={"email": uid_attr, "password": PASSWORD})
    assert resp.status_code == 200 and message in resp.get_data(as_text=True)
    assert _signed_in_as(client) is None
    resp = client.post("/api/v1/auth/login", json={"username": uid_attr, "password": PASSWORD})
    assert resp.status_code == 403
    assert resp.get_json() == {"error": message, "code": ldap_signin.REFUSAL_REVOKED}
    with app.app_context():
        assert User.query.filter_by(email=email).count() == 0
        assert User.query.filter_by(ldap_id=ldap_id).count() == 0


def test_a_revoked_identity_does_not_change_its_existing_linked_account(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    uid_attr, email, ldap_id = directory.add(cn="Old Name", groups=[f"cn=speakr-admins,{GROUPS}"])
    uid = _auth(uid_attr, PASSWORD)[0]
    dn = f"uid={uid_attr},{PEOPLE}"
    directory.server.dit[dn]["cn"] = [b"New Name"]
    directory.server.dit[dn]["memberOf"] = [f"cn=staff,{GROUPS}".encode()]
    with app.app_context():
        db.session.add(LDAPAccountRevocation(ldap_id=ldap_id))
        db.session.commit()
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_REVOKED, "ldap")
    user = _get(uid)
    assert user.name == "Old Name" and user.email == email and user.is_admin is True


def test_revocation_precedes_linking_by_email(directory):
    uid_attr, email, ldap_id = directory.add(cn="Directory Person")
    with app.app_context():
        db.session.add(LDAPAccountRevocation(ldap_id=ldap_id))
        db.session.commit()
    local = _local(email=email)
    original_name = _get(local).name
    assert _auth(uid_attr, PASSWORD) == (local, ldap_signin.REFUSAL_REVOKED, "ldap")
    user = _get(local)
    assert user.ldap_id is None and user.name == original_name and user.email == email
    assert _auth(email, LOCAL_PASSWORD) == (local, None, "password")


def test_deleting_local_accounts_does_not_revoke_and_revocation_is_idempotent(directory):
    admin = _local(is_admin=True)
    for ldap_id in (None, ""):
        local = _local(ldap_id=ldap_id)
        resp = _client(admin).delete(f"/admin/users/{local}")
        assert resp.status_code == 200, resp.get_data(as_text=True)
    with app.app_context():
        assert LDAPAccountRevocation.query.filter(LDAPAccountRevocation.ldap_id.like("tst-%")).count() == 0
    uid_attr, _email, ldap_id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    with app.app_context():
        db.session.add(LDAPAccountRevocation(ldap_id=ldap_id))
        db.session.commit()
    resp = _client(admin).delete(f"/admin/users/{uid}")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    with app.app_context():
        assert LDAPAccountRevocation.query.filter_by(ldap_id=ldap_id).count() == 1


def test_a_failed_deletion_leaves_no_revocation(directory):
    uid_attr, _email, ldap_id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    admin = _local(is_admin=True)
    client = _client(admin)
    with patch("src.services.retention.keep_as_before", side_effect=RuntimeError("boom")):
        try:
            resp = client.delete(f"/admin/users/{uid}")
        except RuntimeError:
            resp = None
    assert resp is None or resp.status_code >= 500
    assert _get(uid) is not None
    with app.app_context():
        assert LDAPAccountRevocation.query.filter_by(ldap_id=ldap_id).count() == 0


# --- Groups -----------------------------------------------------------------------

def test_allowed_groups(directory, monkeypatch, caplog):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", f"cn=speakr-users,{GROUPS};Recorders")
    by_dn, _e, id_dn = directory.add(groups=[f"CN=Speakr-Users,{GROUPS.upper()}"])
    by_cn, _e, id_cn = directory.add(groups=[f"cn=other,{GROUPS}", f"cn=recorders,ou=teams,{BASE}"])
    outside, _e, id_out = directory.add(groups=[f"cn=guests,{GROUPS}"])
    none, _e, id_none = directory.add()
    assert _auth(by_dn, PASSWORD)[1] is None and _by_ldap_id(id_dn) is not None
    assert _auth(by_cn, PASSWORD)[1] is None and _by_ldap_id(id_cn) is not None
    start = max_id()
    with caplog.at_level(logging.WARNING):
        assert _auth(outside, PASSWORD, address=_address()) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    assert _auth(none, PASSWORD) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    assert _by_ldap_id(id_out) is None and _by_ldap_id(id_none) is None
    assert "LDAP_ALLOWED_GROUPS" in caplog.text
    with app.app_context():
        rows = rows_after(start, event="auth.login.failed")
        assert rows[0].details == {"reason": "ldap_group_not_allowed", "method": "ldap"}


def test_an_account_is_refused_after_removal_from_the_groups(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "staff")
    uid_attr, _email, _id = directory.add(groups=[f"cn=staff,{GROUPS}"])
    uid = _auth(uid_attr, PASSWORD)[0]
    directory.server.dit[f"uid={uid_attr},{PEOPLE}"]["memberOf"] = [f"cn=former,{GROUPS}".encode()]
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_GROUP, "ldap")


# --- Accounts pending administrator approval ------------------------------------

def test_first_sign_in_creates_a_pending_account_and_refuses_it(directory, monkeypatch, approval_required):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    uid_attr, _email, ldap_id = directory.add(groups=[f"cn=speakr-admins,{GROUPS}"])
    uid, refusal, method = _auth(uid_attr, PASSWORD)
    assert (refusal, method) == (ldap_signin.REFUSAL_PENDING, "ldap")
    assert refusal == "pending_approval"
    user = _by_ldap_id(ldap_id)
    assert user is not None and user.id == uid
    assert user.approved is False and user.password is None
    # The admin mapping did not run for the refused sign-in.
    assert user.is_admin is False
    # A second sign-in meets the same account, still pending.
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_PENDING, "ldap")


def test_pending_linked_account_is_refused_without_a_profile_or_admin_change(directory, monkeypatch, approval_required):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    uid_attr, entry_email, ldap_id = directory.add(cn="New Name", groups=[f"cn=speakr-admins,{GROUPS}"])
    uid = _local(name="Old Name", ldap_id=ldap_id, approved=False, password=None)
    old_email = _get(uid).email
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_PENDING, "ldap")
    user = _get(uid)
    assert user.name == "Old Name" and user.email == old_email and user.email != entry_email
    assert user.ldap_id == ldap_id and user.is_admin is False and user.approved is False


def test_pending_email_account_is_refused_without_being_linked(directory, monkeypatch, approval_required):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    uid = _local(name="Old Name", approved=False)
    with app.app_context():
        user = db.session.get(User, uid)
        user.session_version = 3
        db.session.add(APIToken(user_id=uid, token_hash=uuid.uuid4().hex * 2, name="before"))
        db.session.commit()
    old_email = _get(uid).email
    old_password = _get(uid).password
    uid_attr, _email, ldap_id = directory.add(mail=old_email, cn="New Name",
                                              groups=[f"cn=speakr-admins,{GROUPS}"])
    assert _auth(uid_attr, PASSWORD) == (uid, ldap_signin.REFUSAL_PENDING, "ldap")
    user = _get(uid)
    assert user.ldap_id is None and _by_ldap_id(ldap_id) is None
    assert user.password == old_password and user.name == "Old Name"
    assert user.session_version == 3 and user.is_admin is False and user.approved is False
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid).count() == 1


def test_a_wrong_password_does_not_tell_the_group_result(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "staff")
    outside, _e, _id = directory.add(groups=[f"cn=guests,{GROUPS}"])
    assert _auth(outside, "wrong-guess")[1] == "bad_password"


def test_admin_groups_give_and_take_the_right(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"cn=speakr-admins,{GROUPS}")
    _local(is_admin=True)  # another administrator, so the right can be taken
    uid_attr, _email, _id = directory.add(groups=[f"cn=Speakr-Admins,{GROUPS}"])
    start = max_id()
    uid = _auth(uid_attr, PASSWORD)[0]
    assert _get(uid).is_admin is True
    directory.server.dit[f"uid={uid_attr},{PEOPLE}"]["memberOf"] = [f"cn=staff,{GROUPS}".encode()]
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    assert _get(uid).is_admin is False
    with app.app_context():
        rows = rows_after(start, event="admin.user.role_changed", target_user_id=uid)
        assert [r.details for r in rows] == [{"old": False, "new": True, "source": "ldap_groups"},
                                             {"old": True, "new": False, "source": "ldap_groups"}]


def test_the_last_administrator_keeps_the_right(directory, monkeypatch, caplog):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    uid_attr, _email, _id = directory.add(groups=[f"cn=speakr-admins,{GROUPS}"])
    uid = _auth(uid_attr, PASSWORD)[0]
    assert _get(uid).is_admin is True
    directory.server.dit[f"uid={uid_attr},{PEOPLE}"]["memberOf"] = [f"cn=staff,{GROUPS}".encode()]
    with _only_admin(uid), caplog.at_level(logging.WARNING):
        assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
        assert _get(uid).is_admin is True
    assert "LDAP admin mapping" in caplog.text and "LDAP_ADMIN_GROUPS" in caplog.text


def test_without_admin_groups_the_right_is_not_changed(directory):
    uid_attr, _email, _id = directory.add(groups=[f"cn=speakr-admins,{GROUPS}"])
    uid = _auth(uid_attr, PASSWORD)[0]
    assert _get(uid).is_admin is False
    with app.app_context():
        db.session.get(User, uid).is_admin = True
        db.session.commit()
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")
    assert _get(uid).is_admin is True


def test_a_failure_of_the_admin_mapping_ends_the_sign_in(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    uid_attr, _email, _id = directory.add()
    with patch("src.auth.sso_groups.set_admin_from_membership", side_effect=RuntimeError("db")):
        assert _auth(uid_attr, PASSWORD)[1:] == (ldap_signin.REFUSAL_ACCOUNT, "ldap")


class _GroupSearchConnection:
    """Stands in for the service connection of the nested group search."""

    def __init__(self, dns, result=0):
        self.calls = []
        self.response = [{"type": "searchResEntry", "dn": dn} for dn in dns]
        self.response.append({"type": "searchResRef", "uri": ["ldap://other.example.test/"]})
        self.result = {"result": result, "description": "success" if result == 0 else "operationsError",
                       "message": ""}

    def search(self, base, search_filter, **kwargs):
        self.calls.append((base, search_filter, kwargs))
        return True


def test_the_nested_group_search_uses_the_matching_rule_with_the_escaped_dn(monkeypatch):
    cfg = _cfg(monkeypatch, LDAP_GROUP_BASE=f"OU=Groups,{BASE}")
    directory = ldap_signin.Directory(cfg)
    directory.connection = _GroupSearchConnection([f"CN=Inner,{GROUPS}", f"CN=Outer,{GROUPS}"])
    entry = ldap_signin.DirectoryEntry(dn=f"CN=Doe\\, Jane (IT)*,{PEOPLE}", ldap_id="tst-n")
    assert directory.nested_groups(entry) == frozenset({f"CN=Inner,{GROUPS}", f"CN=Outer,{GROUPS}"})
    base, search_filter, _kwargs = directory.connection.calls[0]
    assert base == f"OU=Groups,{BASE}"
    assert search_filter == ("(member:1.2.840.113556.1.4.1941:="
                             f"CN=Doe\\5c, Jane \\28IT\\29\\2a,{PEOPLE})")

    # Without LDAP_GROUP_BASE the user base is searched; a failed search is not an empty answer.
    directory = ldap_signin.Directory(_cfg(monkeypatch, LDAP_GROUP_BASE=None))
    directory.connection = _GroupSearchConnection([], result=1)
    with pytest.raises(ldap_signin.LdapUnavailable):
        directory.nested_groups(entry)
    assert directory.connection.calls[0][0] == PEOPLE


def test_nested_groups_are_asked_only_when_the_setting_is_on(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "speakr-users")
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    _local(is_admin=True)
    uid_attr, _email, ldap_id = directory.add(groups=[f"cn=team-a,{GROUPS}"])
    calls = []

    def nested(self, entry):
        calls.append(entry.dn)
        return frozenset({f"CN=Speakr-Users,{GROUPS}", f"CN=Speakr-Admins,{GROUPS}"})
    monkeypatch.setattr(ldap_signin.Directory, "nested_groups", nested)

    assert _auth(uid_attr, PASSWORD) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    assert calls == []
    monkeypatch.setenv("LDAP_NESTED_GROUPS", "true")
    uid, refusal, _method = _auth(uid_attr, PASSWORD)
    assert refusal is None and calls == [f"uid={uid_attr},{PEOPLE}"]
    assert _get(uid).is_admin is True
    # A wrong password asks for no groups.
    calls.clear()
    assert _auth(uid_attr, "wrong-guess")[1] == "bad_password" and calls == []


def test_a_failed_nested_search_refuses_the_sign_in(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "speakr-users")
    monkeypatch.setenv("LDAP_NESTED_GROUPS", "true")
    uid_attr, _email, ldap_id = directory.add(groups=[f"cn=speakr-users,{GROUPS}"])

    def failing(self, entry):
        raise ldap_signin.LdapUnavailable("the nested group search failed: operationsError")
    monkeypatch.setattr(ldap_signin.Directory, "nested_groups", failing)
    assert _auth(uid_attr, PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert _by_ldap_id(ldap_id) is None


# --- Accounts of the directory have no local password ---------------------------

def _linked(directory, **extra):
    uid_attr, _email, _id = directory.add()
    uid = _auth(uid_attr, PASSWORD)[0]
    if extra:
        with app.app_context():
            user = db.session.get(User, uid)
            for key, value in extra.items():
                setattr(user, key, value)
            db.session.commit()
    return uid, uid_attr


def test_a_local_password_of_a_linked_account_is_not_accepted(directory):
    uid, uid_attr = _linked(directory, password=bcrypt.generate_password_hash(LOCAL_PASSWORD).decode())
    assert _auth(_get(uid).email, LOCAL_PASSWORD) == (uid, "bad_password", "ldap")
    assert _auth(uid_attr, PASSWORD) == (uid, None, "ldap")


def test_change_password_is_refused_for_a_linked_account(directory):
    uid, _uid_attr = _linked(directory, password=bcrypt.generate_password_hash(LOCAL_PASSWORD).decode())
    before = _get(uid).password
    client = _client(uid)
    resp = client.post("/change_password", data={"current_password": LOCAL_PASSWORD,
                                                 "new_password": "Another-Pass-55!",
                                                 "confirm_password": "Another-Pass-55!"})
    assert resp.status_code == 302
    assert _get(uid).password == before
    with client.session_transaction() as sess:
        assert any("directory" in message for _c, message in sess.get("_flashes", []))


def test_no_reset_link_is_sent_for_a_linked_account(directory):
    uid, _uid_attr = _linked(directory)
    other = _local()
    with patch("src.api.auth.is_smtp_configured", return_value=True), \
            patch("src.api.auth.send_password_reset_email") as send:
        linked = app.test_client().post("/forgot-password", data={"email": _get(uid).email})
        local = app.test_client().post("/forgot-password", data={"email": _get(other).email})
    assert [call.args[0].id for call in send.call_args_list] == [other]
    # The answer is the same page for both.
    assert linked.status_code == local.status_code == 200


def test_a_reset_link_from_before_the_link_sets_no_password(directory):
    from src.utils.token_auth import hash_token
    uid, _uid_attr = _linked(directory)
    token = "reset-token-from-before"
    with app.app_context():
        db.session.get(User, uid).password_reset_token = hash_token(token)
        db.session.commit()
    with patch("src.api.auth.verify_reset_token", return_value=uid):
        resp = app.test_client().post(f"/reset-password/{token}", data={
            "password": "Another-Pass-55!", "confirm_password": "Another-Pass-55!"})
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert _get(uid).password is None


def test_an_administrator_cannot_set_a_password_for_a_linked_account(directory):
    uid, _uid_attr = _linked(directory)
    admin = _local(is_admin=True)
    client = _client(admin)
    resp = client.put(f"/admin/users/{uid}", json={"password": "Another-Pass-55!", "name": "x"})
    if resp.status_code == 405:
        resp = client.post(f"/admin/users/{uid}", json={"password": "Another-Pass-55!"})
    assert resp.status_code == 400, resp.get_data(as_text=True)
    assert resp.get_json()["code"] == "password_managed_by_directory"
    assert _get(uid).password is None
    # A local account is not affected.
    local = _local()
    resp = client.put(f"/admin/users/{local}", json={"password": "Another-Pass-55!"})
    assert resp.status_code == 200, resp.get_data(as_text=True)


def test_the_account_page_says_where_the_password_is_managed(directory):
    uid, _uid_attr = _linked(directory)
    page = _client(uid).get("/account").get_data(as_text=True)
    assert 'data-i18n="account.passwordManagedByDirectory"' in page
    assert 'id="changePasswordBtn"' not in page
    local = _local()
    page = _client(local).get("/account").get_data(as_text=True)
    assert 'data-i18n="account.passwordManagedByDirectory"' not in page
    assert 'id="changePasswordBtn"' in page


# --- SSO_DISABLE_PASSWORD_LOGIN -------------------------------------------------

def test_sso_disable_password_login_turns_ldap_sign_in_off(directory, monkeypatch):
    uid_attr, _email, ldap_id = directory.add()
    admin = _local(is_admin=True)
    with patch("src.api.auth.is_sso_enabled", return_value=True), \
            patch("src.api.auth.get_sso_config", return_value={"disable_password_login": True}):
        assert _auth(uid_attr, PASSWORD) == (None, "password_login_disabled", "password")
        # The administrator fallback with a local password is as before.
        assert _auth(_get(admin).email, LOCAL_PASSWORD) == (admin, None, "password")
    assert directory.opened == 0 and _by_ldap_id(ldap_id) is None


# --- The two sign-in routes -----------------------------------------------------

def test_api_sign_in(directory, monkeypatch):
    uid_attr, email, ldap_id = directory.add()
    start = max_id()
    client = app.test_client()
    resp = client.post("/api/v1/auth/login", json={"username": uid_attr, "password": PASSWORD})
    assert resp.status_code == 201, resp.get_data(as_text=True)
    body = resp.get_json()
    user = _by_ldap_id(ldap_id)
    assert body["token"] and body["user"]["id"] == user.id and body["user"]["email"] == email
    with app.app_context():
        rows = rows_after(start, event="auth.login.succeeded")
        assert [(r.actor_user_id, r.details) for r in rows] == [(user.id, {"method": "ldap"})]

    resp = client.post("/api/v1/auth/login", json={"username": uid_attr, "password": "wrong-guess"})
    assert resp.status_code == 401 and resp.get_json()["code"] == "invalid_credentials"
    resp = client.post("/api/v1/auth/login", json={"username": "*", "password": PASSWORD})
    assert resp.status_code == 401 and resp.get_json()["code"] == "invalid_credentials"

    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "staff")
    resp = client.post("/api/v1/auth/login", json={"username": uid_attr, "password": PASSWORD})
    assert resp.status_code == 403 and resp.get_json()["code"] == "ldap_group_not_allowed"


def test_web_sign_in_messages(directory, monkeypatch):
    uid_attr, _email, _id = directory.add()
    client = app.test_client()
    page = client.get("/login").get_data(as_text=True)
    assert "Email or username" in page

    resp = client.post("/login", data={"email": uid_attr, "password": "wrong-guess"})
    assert resp.status_code == 200 and _signed_in_as(client) is None
    wrong = resp.get_data(as_text=True)
    resp = client.post("/login", data={"email": "nobody-here", "password": "wrong-guess"})
    unknown = resp.get_data(as_text=True)
    # The same message for a wrong password and for an unknown login.
    from src.utils.localization import translate
    with app.test_request_context():
        failed = translate("server.flash.loginFailed")
        not_allowed = translate("server.flash.ldapGroupNotAllowed")
    assert failed in wrong and failed in unknown

    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "staff")
    resp = client.post("/login", data={"email": uid_attr, "password": PASSWORD})
    assert not_allowed in resp.get_data(as_text=True) and _signed_in_as(client) is None
    # A wrong password with the group rule on gets the general message.
    resp = client.post("/login", data={"email": uid_attr, "password": "wrong-guess"})
    assert failed in resp.get_data(as_text=True) and not_allowed not in resp.get_data(as_text=True)


def test_pending_approval_web_and_api_sign_in(directory, approval_required):
    uid_attr, _email, ldap_id = directory.add()
    from src.utils.localization import translate
    with app.test_request_context():
        pending = translate("server.flash.loginPendingApproval")
    client = app.test_client()
    resp = client.post("/login", data={"email": uid_attr, "password": PASSWORD})
    assert resp.status_code == 200
    assert pending in resp.get_data(as_text=True)
    assert _signed_in_as(client) is None
    user = _by_ldap_id(ldap_id)
    assert user is not None and user.approved is False
    user_id = user.id
    resp = client.post("/api/v1/auth/login", json={"username": uid_attr, "password": PASSWORD})
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["code"] == "pending_approval"
    assert "token" not in resp.get_json()
    with app.app_context():
        assert APIToken.query.filter_by(user_id=user_id).count() == 0


def test_the_login_page_is_unchanged_with_ldap_off():
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "Email or username" not in page


# --- The example files ------------------------------------------------------------

def test_every_setting_is_in_the_example_files_and_the_guide():
    def read(path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            return f.read()
    example, fragment, guide = read("config/env.example"), read("config/env.ldap.example"), \
        read("docs/admin-guide/ldap-setup.md")
    assert "merge-only" in fragment.lower()
    for name in LDAP_NAMES + ["LDAP_BIND_PASSWORD_FILE"]:
        assert f"# {name}=" in example, name
        assert f"# {name}=" in fragment, name
        assert f"`{name}`" in guide, name
    # Nothing in the fragment is active.
    assert not [line for line in fragment.splitlines() if line.strip() and not line.startswith("#")]
