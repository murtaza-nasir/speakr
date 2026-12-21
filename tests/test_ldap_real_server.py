"""LDAP sign-in against a real OpenLDAP server (osixia/openldap).

Skipped unless LDAP_TEST_URL is set. tests/test_ldap_signin.py runs the same
code against a directory in memory; this file runs what that cannot show:
real sockets, TLS with certificate and host name checks, StartTLS, the
answers of a real server to binds and searches, the operational attributes
entryUUID and memberOf, and scripts/ldap_check.py.

The server is started as the test workflow starts it. The CA inside the
image has expired, so tests/ldap_test_certs.py writes a CA and a certificate
that are copied into the container before its first start:

    python tests/ldap_test_certs.py /tmp/ldap-test-certs ldap.example.org
    docker create --name ldap-server --hostname ldap.example.org -p 389:389 -p 636:636 \\
      -e LDAP_ORGANISATION=Example -e LDAP_DOMAIN=example.org \\
      -e LDAP_ADMIN_PASSWORD=admin-test-pw -e LDAP_READONLY_USER=true \\
      -e LDAP_READONLY_USER_USERNAME=speakr -e LDAP_READONLY_USER_PASSWORD=readonly-test-pw \\
      -e LDAP_TLS_VERIFY_CLIENT=try -e LDAP_TLS_CRT_FILENAME=ldap.crt \\
      -e LDAP_TLS_KEY_FILENAME=ldap.key -e LDAP_TLS_CA_CRT_FILENAME=ca.crt \\
      osixia/openldap:1.5.0
    docker cp /tmp/ldap-test-certs/. ldap-server:/container/service/slapd/assets/certs/
    docker start ldap-server

Settings of the tests:

    LDAP_TEST_URL            ldap://ldap.example.org:389. The host name must be the one
                             in the certificate of the server for the TLS tests.
    LDAP_TEST_CA_FILE        the ca.crt that tests/ldap_test_certs.py wrote. Without it
                             the tests that need a trusted certificate are skipped.
    LDAP_TEST_MISMATCH_URL   another name of the same server that is not in its
                             certificate, for the host name test; optional.
    LDAP_TEST_BASE, LDAP_TEST_ADMIN_DN, LDAP_TEST_ADMIN_PASSWORD, LDAP_TEST_BIND_DN,
    LDAP_TEST_BIND_PASSWORD  default to the values of the command above.

The people and groups of the tests are created under an organizational unit
of their own and removed afterwards.

SHARED-DB: every account of these tests has an address at ldapreal.test and
is removed afterwards.
"""
import logging
import os
import subprocess
import sys
import uuid
from urllib.parse import urlsplit

import pytest

LDAP_TEST_URL = os.environ.get("LDAP_TEST_URL", "").strip()
pytestmark = pytest.mark.skipif(not LDAP_TEST_URL, reason="LDAP_TEST_URL is not set")

from src.api.auth import authenticate_password_credentials, password_sign_in_method  # noqa: E402
from src.app import app, db  # noqa: E402
from src.auth import ldap_signin  # noqa: E402
from src.models import User  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.environ.get("LDAP_TEST_BASE", "dc=example,dc=org")
ADMIN_DN = os.environ.get("LDAP_TEST_ADMIN_DN", f"cn=admin,{BASE}")
ADMIN_PASSWORD = os.environ.get("LDAP_TEST_ADMIN_PASSWORD", "admin-test-pw")
BIND_DN = os.environ.get("LDAP_TEST_BIND_DN", f"cn=speakr,{BASE}")
BIND_PASSWORD = os.environ.get("LDAP_TEST_BIND_PASSWORD", "readonly-test-pw")
CA_FILE = os.environ.get("LDAP_TEST_CA_FILE", "").strip()
MISMATCH_URL = os.environ.get("LDAP_TEST_MISMATCH_URL", "").strip()
HOST = urlsplit(LDAP_TEST_URL).hostname if LDAP_TEST_URL else None
TLS_URL = f"ldaps://{HOST}:636"

ALICE_PASSWORD = "Alice-Directory-Pass-1!"
BOB_PASSWORD = "Bob-Directory-Pass-2!"

needs_ca = pytest.mark.skipif(not CA_FILE, reason="LDAP_TEST_CA_FILE is not set")

LDAP_NAMES = [
    "LDAP_ENABLED", "LDAP_URL", "LDAP_START_TLS", "LDAP_TLS_VERIFY", "LDAP_CA_CERT_PATH",
    "LDAP_ALLOW_PLAINTEXT", "LDAP_BIND_DN", "LDAP_BIND_PASSWORD", "LDAP_USER_BASE", "LDAP_USER_FILTER",
    "LDAP_ID_ATTRIBUTE", "LDAP_EMAIL_ATTRIBUTE", "LDAP_NAME_ATTRIBUTE", "LDAP_USERNAME_ATTRIBUTE",
    "LDAP_GROUP_ATTRIBUTE", "LDAP_GROUP_BASE", "LDAP_ALLOWED_GROUPS", "LDAP_ADMIN_GROUPS",
    "LDAP_NESTED_GROUPS", "LDAP_AUTO_REGISTER", "LDAP_LINK_BY_EMAIL", "LDAP_TIMEOUT",
]


class Seed:
    """The people and groups of one run."""

    def __init__(self):
        s = uuid.uuid4().hex[:8]
        self.unit = f"ou=speakr-{s},{BASE}"
        self.people = f"ou=people,{self.unit}"
        self.groups = f"ou=groups,{self.unit}"
        self.alice = f"alice{s}"
        self.bob = f"bob{s}"
        self.alice_dn = f"uid={self.alice},{self.people}"
        self.bob_dn = f"uid={self.bob},{self.people}"
        self.users_group = f"cn=speakr-users-{s},{self.groups}"
        self.admins_group = f"cn=speakr-admins-{s},{self.groups}"
        self.outer_group = f"cn=speakr-outer-{s},{self.groups}"
        self.suffix = s
        self.alice_uuid = None


def _admin():
    from ldap3 import Connection, Server
    connection = Connection(Server(HOST, port=urlsplit(LDAP_TEST_URL).port or 389), user=ADMIN_DN,
                            password=ADMIN_PASSWORD, raise_exceptions=True)
    connection.bind()
    return connection


@pytest.fixture(scope="module")
def seed():
    from ldap3 import BASE as SCOPE_BASE
    data = Seed()
    admin = _admin()
    admin.add(data.unit, ["organizationalUnit"], {"ou": data.unit.split(",")[0][3:]})
    admin.add(data.people, ["organizationalUnit"], {"ou": "people"})
    admin.add(data.groups, ["organizationalUnit"], {"ou": "groups"})
    for uid, dn, password, name in ((data.alice, data.alice_dn, ALICE_PASSWORD, "Alice Example"),
                                    (data.bob, data.bob_dn, BOB_PASSWORD, "Bob Example")):
        admin.add(dn, ["inetOrgPerson"], {"uid": uid, "cn": name, "sn": "Example",
                                          "mail": f"{uid}@ldapreal.test", "userPassword": password})
    admin.add(data.users_group, ["groupOfUniqueNames"], {"cn": data.users_group.split(",")[0][3:],
                                                         "uniqueMember": [data.alice_dn, data.bob_dn]})
    admin.add(data.admins_group, ["groupOfUniqueNames"], {"cn": data.admins_group.split(",")[0][3:],
                                                          "uniqueMember": [data.alice_dn]})
    # A group that has the users group as its member: nested membership.
    admin.add(data.outer_group, ["groupOfUniqueNames"], {"cn": data.outer_group.split(",")[0][3:],
                                                         "uniqueMember": [data.users_group]})
    admin.search(data.alice_dn, "(objectClass=*)", search_scope=SCOPE_BASE, attributes=["entryUUID"])
    data.alice_uuid = admin.response[0]["attributes"]["entryUUID"]
    yield data
    for dn in (data.outer_group, data.admins_group, data.users_group, data.alice_dn, data.bob_dn,
               data.groups, data.people, data.unit):
        admin.delete(dn)
    admin.unbind()


@pytest.fixture(autouse=True)
def _settings(monkeypatch, seed):
    """Plain LDAP to the test server; a test changes what it is about."""
    for name in LDAP_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LDAP_ENABLED", "true")
    monkeypatch.setenv("LDAP_URL", LDAP_TEST_URL)
    monkeypatch.setenv("LDAP_ALLOW_PLAINTEXT", "true")
    monkeypatch.setenv("LDAP_BIND_DN", BIND_DN)
    monkeypatch.setenv("LDAP_BIND_PASSWORD", BIND_PASSWORD)
    monkeypatch.setenv("LDAP_USER_BASE", seed.people)
    monkeypatch.setenv("LDAP_TIMEOUT", "5")
    ldap_signin._pending_failures.clear()
    yield
    ldap_signin._pending_failures.clear()
    with app.app_context():
        db.session.rollback()
        for user in User.query.filter(User.email.like("%@ldapreal.test")).all():
            db.session.delete(user)
        db.session.commit()


def _auth(login, password):
    with app.test_request_context(environ_base={"REMOTE_ADDR": "10.50.60.70"}):
        user, refusal = authenticate_password_credentials(login, password, allow_username=True)
        return (user.id if user is not None else None), refusal, password_sign_in_method()


def _get(uid):
    with app.app_context():
        db.session.rollback()
        return db.session.get(User, uid)


def _count():
    with app.app_context():
        db.session.rollback()
        return User.query.filter(User.email.like("%@ldapreal.test")).count()


# --- Bind and search ----------------------------------------------------------

def test_sign_in_creates_the_account_with_the_entry_uuid(seed):
    uid, refusal, method = _auth(seed.alice, ALICE_PASSWORD)
    assert refusal is None and method == "ldap"
    user = _get(uid)
    assert user.ldap_id == seed.alice_uuid and user.password is None
    assert user.email == f"{seed.alice}@ldapreal.test" and user.name == "Alice Example"
    assert user.username == seed.alice[:20]
    # By email, and in another letter case: the same account.
    assert _auth(f"{seed.alice.upper()}@LDAPREAL.TEST", ALICE_PASSWORD) == (uid, None, "ldap")
    assert _count() == 1


def test_wrong_password_unknown_login_and_filter_characters(seed):
    assert _auth(seed.alice, BOB_PASSWORD) == (None, "bad_password", "ldap")
    assert _auth("nobody-here", ALICE_PASSWORD) == (None, "unknown_account", "ldap")
    for login in ("*", f"{seed.alice[:5]}*", "*)(uid=*", f"{seed.alice})(|(uid=*", "\\2a"):
        assert _auth(login, ALICE_PASSWORD) == (None, "unknown_account", "ldap"), login
    assert _count() == 0


def test_an_empty_password_is_never_sent(seed, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a connection was opened for an empty password")
    monkeypatch.setattr(ldap_signin, "_connection", refuse)
    with app.test_request_context():
        assert ldap_signin.sign_in(seed.alice, "") == (None, "bad_password")
    entry = ldap_signin.DirectoryEntry(dn=seed.alice_dn, ldap_id="x")
    assert ldap_signin.check_password(ldap_signin.get_ldap_config(), entry, "") is False


def test_a_filter_that_matches_two_entries_is_refused(seed, monkeypatch):
    monkeypatch.setenv("LDAP_USER_FILTER", "(|(uid={login})(sn={login}))")
    assert _auth("Example", ALICE_PASSWORD) == (None, "ldap_ambiguous", "ldap")
    assert _auth(seed.alice, ALICE_PASSWORD)[1] is None


def test_a_wrong_service_password_and_a_closed_port_are_unavailable(seed, monkeypatch, caplog):
    monkeypatch.setenv("LDAP_BIND_PASSWORD", "not-the-service-password")
    with caplog.at_level(logging.DEBUG):
        assert _auth(seed.alice, ALICE_PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert "service bind as LDAP_BIND_DN was refused: invalidCredentials" in caplog.text
    monkeypatch.setenv("LDAP_BIND_PASSWORD", BIND_PASSWORD)
    monkeypatch.setenv("LDAP_URL", f"ldap://{HOST}:1")
    with caplog.at_level(logging.DEBUG):
        assert _auth(seed.alice, ALICE_PASSWORD) == (None, "ldap_unavailable", "ldap")
    for secret in (ALICE_PASSWORD, BIND_PASSWORD, "not-the-service-password"):
        assert secret not in caplog.text
    assert _count() == 0


def test_a_user_base_that_does_not_exist_is_unavailable(seed, monkeypatch, caplog):
    monkeypatch.setenv("LDAP_USER_BASE", f"ou=missing,{seed.unit}")
    with caplog.at_level(logging.ERROR):
        assert _auth(seed.alice, ALICE_PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert "noSuchObject" in caplog.text


# --- Transport ----------------------------------------------------------------

def test_plain_ldap_is_refused_without_the_explicit_setting(seed, monkeypatch):
    monkeypatch.delenv("LDAP_ALLOW_PLAINTEXT")
    assert ldap_signin.is_ldap_enabled() is False
    # LDAP is off, so this is the local sign-in: no account, nothing sent.
    assert _auth(seed.alice, ALICE_PASSWORD) == (None, "unknown_account", "password")


@needs_ca
@pytest.mark.parametrize("kind", ["ldaps", "starttls"])
def test_tls_with_the_ca_of_the_server(seed, monkeypatch, kind):
    monkeypatch.delenv("LDAP_ALLOW_PLAINTEXT")
    monkeypatch.setenv("LDAP_CA_CERT_PATH", CA_FILE)
    if kind == "ldaps":
        monkeypatch.setenv("LDAP_URL", TLS_URL)
    else:
        monkeypatch.setenv("LDAP_START_TLS", "true")
    cfg = ldap_signin.get_ldap_config()
    assert ldap_signin.transport(cfg) == kind and ldap_signin.config_problems(cfg) == []
    with ldap_signin.Directory(cfg) as directory:
        assert directory.connection.socket.version().startswith("TLS")
        assert directory.connection.socket.getpeercert()
    uid, refusal, method = _auth(seed.alice, ALICE_PASSWORD)
    assert refusal is None and method == "ldap" and _get(uid).ldap_id == seed.alice_uuid
    assert _auth(seed.alice, BOB_PASSWORD) == (uid, "bad_password", "ldap")


@pytest.mark.parametrize("kind", ["ldaps", "starttls"])
def test_a_certificate_of_an_unknown_ca_is_refused(seed, monkeypatch, caplog, kind):
    """Without LDAP_CA_CERT_PATH the certificates of the system are used, and
    the CA of the test server is not one of them."""
    monkeypatch.delenv("LDAP_ALLOW_PLAINTEXT")
    if kind == "ldaps":
        monkeypatch.setenv("LDAP_URL", TLS_URL)
    else:
        monkeypatch.setenv("LDAP_START_TLS", "true")
    with caplog.at_level(logging.DEBUG):
        assert _auth(seed.alice, ALICE_PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert "CERTIFICATE_VERIFY_FAILED" in caplog.text or "certificate verify failed" in caplog.text
    assert ALICE_PASSWORD not in caplog.text and BIND_PASSWORD not in caplog.text
    assert _count() == 0


@needs_ca
@pytest.mark.skipif(not MISMATCH_URL, reason="LDAP_TEST_MISMATCH_URL is not set")
@pytest.mark.parametrize("kind", ["ldaps", "starttls"])
def test_a_certificate_for_another_host_name_is_refused(seed, monkeypatch, kind):
    other = urlsplit(MISMATCH_URL).hostname
    monkeypatch.delenv("LDAP_ALLOW_PLAINTEXT")
    monkeypatch.setenv("LDAP_CA_CERT_PATH", CA_FILE)
    if kind == "ldaps":
        monkeypatch.setenv("LDAP_URL", f"ldaps://{other}:636")
    else:
        monkeypatch.setenv("LDAP_URL", f"ldap://{other}:389")
        monkeypatch.setenv("LDAP_START_TLS", "true")
    assert _auth(seed.alice, ALICE_PASSWORD) == (None, "ldap_unavailable", "ldap")
    assert _count() == 0
    # The name itself reaches the server: without the check the sign-in works.
    monkeypatch.setenv("LDAP_TLS_VERIFY", "false")
    assert _auth(seed.alice, ALICE_PASSWORD)[1] is None


@pytest.mark.parametrize("kind", ["ldaps", "starttls"])
def test_with_verification_off_any_certificate_is_accepted(seed, monkeypatch, kind):
    monkeypatch.delenv("LDAP_ALLOW_PLAINTEXT")
    monkeypatch.setenv("LDAP_TLS_VERIFY", "false")
    if kind == "ldaps":
        monkeypatch.setenv("LDAP_URL", TLS_URL)
    else:
        monkeypatch.setenv("LDAP_START_TLS", "true")
    cfg = ldap_signin.get_ldap_config()
    assert any("LDAP_TLS_VERIFY=false" in warning for warning in ldap_signin.config_warnings(cfg))
    assert _auth(seed.alice, ALICE_PASSWORD)[1] is None


# --- Groups -------------------------------------------------------------------

def test_member_of_gives_the_groups(seed):
    with ldap_signin.Directory(ldap_signin.get_ldap_config()) as directory:
        alice = directory.find_user(seed.alice)
        bob = directory.find_user(seed.bob)
    assert {g.lower() for g in alice.groups} == {seed.users_group, seed.admins_group}
    assert {g.lower() for g in bob.groups} == {seed.users_group}
    assert alice.ldap_id == seed.alice_uuid and alice.dn.lower() == seed.alice_dn


def test_allowed_and_admin_groups(seed, monkeypatch):
    # The admin group by its DN in another letter case, the allowed group by its CN.
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", f"another-group; SPEAKR-ADMINS-{seed.suffix}")
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", seed.admins_group.upper())
    uid, refusal, _method = _auth(seed.alice, ALICE_PASSWORD)
    assert refusal is None and _get(uid).is_admin is True
    assert _auth(seed.bob, BOB_PASSWORD) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    assert _count() == 1

    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", seed.users_group)
    uid_bob, refusal, _method = _auth(seed.bob, BOB_PASSWORD)
    assert refusal is None and _get(uid_bob).is_admin is False


def test_the_nested_search_lets_nobody_in_on_a_server_without_the_rule(seed, monkeypatch):
    """OpenLDAP has no matching rule 1.2.840.113556.1.4.1941 and answers the
    search with no entry. Membership through a group in a group is then not
    seen, and the direct groups still count."""
    monkeypatch.setenv("LDAP_NESTED_GROUPS", "true")
    monkeypatch.setenv("LDAP_GROUP_BASE", seed.groups)
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", seed.outer_group)
    assert _auth(seed.alice, ALICE_PASSWORD) == (None, ldap_signin.REFUSAL_GROUP, "ldap")
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", seed.users_group)
    assert _auth(seed.alice, ALICE_PASSWORD)[1] is None


# --- The diagnostic command -----------------------------------------------------

def _check(*args, **env):
    full = {**os.environ, **env}
    return subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "ldap_check.py"), *args],
                          cwd=ROOT, env=full, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


def test_the_diagnostic_command(seed, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", seed.users_group)
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", f"speakr-admins-{seed.suffix}")
    result = _check(seed.alice)
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    for expected in ("1. Settings", "Service bind", f"accepted as {BIND_DN}", "Entries", seed.alice_uuid,
                     f"{seed.alice}@ldapreal.test", "2 groups", "Allowed to sign in         yes",
                     "Administrator              yes", "left out: no terminal"):
        assert expected in out, (expected, out)
    assert "passwords are sent unencrypted" in out
    assert BIND_PASSWORD not in out + result.stderr and "LDAP_BIND_PASSWORD         set" in out

    # Bob is allowed and no administrator; an unknown login fails.
    result = _check(seed.bob)
    assert result.returncode == 0 and "Administrator              no" in result.stdout
    result = _check("nobody-here")
    assert result.returncode == 1 and "0: FAILED" in result.stdout and "nobody-here" not in result.stdout

    # Without a login: settings, connection and service bind.
    result = _check()
    assert result.returncode == 0 and "No login was given" in result.stdout

    # A wrong service password and unusable settings.
    result = _check(seed.alice, LDAP_BIND_PASSWORD="not-the-service-password")
    assert result.returncode == 1 and "FAILED" in result.stdout
    assert "not-the-service-password" not in result.stdout + result.stderr
    result = _check(seed.alice, LDAP_ALLOW_PLAINTEXT="false")
    assert result.returncode == 1 and "PROBLEM" in result.stdout and "nothing was sent" in result.stdout


def test_the_diagnostic_command_binds_the_user_with_a_prompted_password(seed, monkeypatch, capsys):
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    try:
        import ldap_check
    finally:
        sys.path.pop(0)
    monkeypatch.setattr(ldap_check.sys.stdin, "isatty", lambda: True, raising=False)
    for password, status, text in ((ALICE_PASSWORD, 0, "accepted"), ("not-her-password", 1, "REFUSED"),
                                   ("", 0, "left out")):
        monkeypatch.setattr(ldap_check.getpass, "getpass", lambda prompt, _p=password: _p)
        assert ldap_check.main(["ldap_check.py", seed.alice]) == status
        out = capsys.readouterr().out
        assert text in out and "6. User bind" in out
        assert not password or password not in out
