"""LDAP sign-in and the directory check against a real Active Directory.

Skipped unless AD_TEST_URL is set. Any domain of its own for tests works, such
as a Samba domain controller; never use a domain with real people. This file
runs what neither the directory in memory nor OpenLDAP can show: objectGUID,
sAMAccountName, memberOf and nested groups of Active Directory, and accounts
that are disabled, expired, moved or deleted there. The service account of
Speakr is an ordinary user of the domain, so the tests also show that such an
account can read userAccountControl and accountExpires.

Settings of the tests:

    AD_TEST_URL              ldaps://dc1.adtest.test, with the host name in the certificate
    AD_TEST_CA_FILE          the CA of that certificate
    AD_TEST_BASE             DC=adtest,DC=test
    AD_TEST_ADMIN_DN         CN=Administrator,CN=Users,<base>
    AD_TEST_ADMIN_PASSWORD

The people and groups are created under an organizational unit of their own and
removed afterwards.

SHARED-DB: every account of these tests has an address at adreal.test and is
removed afterwards.
"""
import os
import secrets
from datetime import datetime, timedelta

import pytest

AD_TEST_URL = os.environ.get("AD_TEST_URL", "").strip()
pytestmark = pytest.mark.skipif(not AD_TEST_URL, reason="AD_TEST_URL is not set")

from src.app import app, db  # noqa: E402
from src.auth import ldap_signin, ldap_sync  # noqa: E402
from src.models import PendingLoginFailure, User  # noqa: E402
from tests.ldap_support import clear_ldap_env, get_user, remove_accounts, sign_in  # noqa: E402

BASE = os.environ.get("AD_TEST_BASE", "DC=adtest,DC=test")
ADMIN_DN = os.environ.get("AD_TEST_ADMIN_DN", f"CN=Administrator,CN=Users,{BASE}")
ADMIN_PASSWORD = os.environ.get("AD_TEST_ADMIN_PASSWORD", "")
CA_FILE = os.environ.get("AD_TEST_CA_FILE", "").strip()
ADDRESS = "10.50.60.71"
NEVER = 0x7FFFFFFFFFFFFFFF


class Domain:
    """The people and groups of one test, written as the administrator."""

    def __init__(self):
        from ldap3 import Connection, Server, Tls
        import ssl
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=CA_FILE)
        self.admin = Connection(Server(AD_TEST_URL, tls=tls), user=ADMIN_DN, password=ADMIN_PASSWORD,
                                raise_exceptions=True, auto_bind=True)
        self.tag = secrets.token_hex(3)
        self.unit = f"OU=speakr-{self.tag},{BASE}"
        self.password = f"Ad-{secrets.token_urlsafe(12)}-9x!"
        self.admin.add(self.unit, ["organizationalUnit"])
        self.service = self.user("service", mail=False)

    def user(self, name, flags=512, mail=True, unit=None):
        """Returns (DN, sAMAccountName)."""
        login = f"{name}{self.tag}"
        dn = f"CN={name} {self.tag},{unit or self.unit}"
        extra = {"mail": f"{login}@adreal.test"} if mail else {}
        self.admin.add(dn, ["user"], {"sAMAccountName": login, "displayName": f"Person {name}",
                                      "userAccountControl": 514, **extra})
        self.admin.extend.microsoft.modify_password(dn, self.password)
        self.set(dn, userAccountControl=flags)
        return dn, login

    def group(self, name, *members):
        dn = f"CN={name}-{self.tag},{self.unit}"
        self.admin.add(dn, ["group"], {"sAMAccountName": f"{name}-{self.tag}", "member": list(members)})
        return dn

    def set(self, dn, **values):
        from ldap3 import MODIFY_REPLACE
        self.admin.modify(dn, {k: [(MODIFY_REPLACE, v if isinstance(v, list) else [v])] for k, v in values.items()})

    def remove(self):
        from ldap3 import SUBTREE
        self.admin.search(self.unit, "(objectClass=*)", search_scope=SUBTREE, attributes=[])
        for dn in sorted((e["dn"] for e in self.admin.response if e.get("dn")), key=len, reverse=True):
            self.admin.delete(dn)
        self.admin.unbind()


@pytest.fixture
def domain(monkeypatch):
    clear_ldap_env(monkeypatch)
    for name in ("ADMIN_USERNAME", "ADMIN_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    made = Domain()
    for name, value in {
        "LDAP_ENABLED": "true", "LDAP_URL": AD_TEST_URL, "LDAP_CA_CERT_PATH": CA_FILE,
        "LDAP_BIND_DN": made.service[0], "LDAP_BIND_PASSWORD": made.password, "LDAP_USER_BASE": made.unit,
        "LDAP_USER_FILTER": "(&(objectCategory=person)(objectClass=user)"
                            "(|(sAMAccountName={login})(userPrincipalName={login})(mail={login})))",
        "LDAP_ID_ATTRIBUTE": "objectGUID", "LDAP_NAME_ATTRIBUTE": "displayName",
        "LDAP_USERNAME_ATTRIBUTE": "sAMAccountName",
    }.items():
        monkeypatch.setenv(name, value)
    made.env = monkeypatch
    yield made
    made.remove()
    with app.app_context():
        db.session.rollback()
        PendingLoginFailure.query.delete()
        remove_accounts("%@adreal.test", with_tokens=True)
        db.session.commit()


def _enter(domain, login):
    uid, refusal, _method = sign_in(login, domain.password, ADDRESS)
    return uid, refusal


def _person(domain, name, **kwargs):
    dn, login = domain.user(name, **kwargs)
    uid, refusal = _enter(domain, login)
    assert refusal is None, refusal
    return dn, login, uid


def _run(*uids):
    with app.app_context():
        return ldap_sync.run(user_ids=list(uids))


def _off(uid):
    return get_user(uid).directory_disabled_at is not None


def _filetime(**delta):
    return int((datetime.utcnow() + timedelta(**delta) - datetime(1601, 1, 1)).total_seconds()) * 10 ** 7


def test_sign_in_and_the_object_guid(domain):
    import uuid
    dn, login, uid = _person(domain, "anna")
    user = get_user(uid)
    assert user.name == "Person anna" and user.email == f"{login}@adreal.test"
    assert str(uuid.UUID(user.ldap_id)) == user.ldap_id
    assert sign_in(login, "wrong-password", ADDRESS)[1] == "bad_password"
    with app.app_context():
        with ldap_signin.Directory(ldap_signin.get_ldap_config()) as directory:
            entry = directory.find_id(user.ldap_id)
    assert entry.dn.lower() == dn.lower() and not entry.disabled and not entry.expired


def test_a_disabled_account(domain):
    dn, login, uid = _person(domain, "dora")
    _dn, _login, keep = _person(domain, "keep")
    assert _run(uid, keep)["disabled"] == 0
    domain.set(dn, userAccountControl=514)
    assert _enter(domain, login)[1] == "bad_password"
    assert _run(uid, keep)["disabled"] == 1
    assert _off(uid) and not _off(keep)
    domain.set(dn, userAccountControl=512)
    assert _run(uid, keep)["enabled"] == 1
    assert not _off(uid) and _enter(domain, login) == (uid, None)


def test_an_expired_account(domain):
    dn, login, uid = _person(domain, "emil")
    _dn, _login, keep = _person(domain, "keep")
    for later in (0, NEVER, _filetime(days=2)):
        domain.set(dn, accountExpires=str(later))
        assert _run(uid, keep)["disabled"] == 0
    domain.set(dn, accountExpires=str(_filetime(hours=-1)))
    assert _enter(domain, login)[1] == "bad_password"
    assert _run(uid, keep)["disabled"] == 1
    assert _off(uid) and not _off(keep)
    domain.set(dn, accountExpires=str(_filetime(days=2)))
    assert _enter(domain, login) == (uid, None)
    assert not _off(uid)


def test_a_moved_and_renamed_account_keeps_its_speakr_account(domain):
    dn, login, uid = _person(domain, "mona")
    _dn, _login, keep = _person(domain, "keep")
    inner = f"OU=inner,{domain.unit}"
    domain.admin.add(inner, ["organizationalUnit"])
    domain.admin.modify_dn(dn, f"CN=moved {domain.tag}", new_superior=inner)
    domain.set(f"CN=moved {domain.tag},{inner}", displayName="New Name")
    assert _run(uid, keep)["disabled"] == 0
    assert get_user(uid).name == "New Name"
    assert _enter(domain, login) == (uid, None)


def test_a_deleted_account(domain):
    dn, login, uid = _person(domain, "gina")
    _dn, _login, keep = _person(domain, "keep")
    domain.admin.delete(dn)
    assert _run(uid, keep)["disabled"] == 1
    assert _off(uid)
    # A new person with the same login and address is another entry.
    domain.user("gina")
    assert _enter(domain, login)[1] == ldap_signin.REFUSAL_ACCOUNT
    assert _off(uid)


def test_allowed_nested_and_administrator_groups(domain):
    with app.app_context():
        # Another administrator, since the last one is never turned off
        db.session.add(User(username=f"boss{domain.tag}", email=f"boss{domain.tag}@adreal.test", password="x",
                            is_admin=True, approved=True))
        db.session.commit()
    direct_dn, direct_login = domain.user("dirk")
    nested_dn, nested_login = domain.user("nora")
    _outside_dn, outside_login = domain.user("olaf")
    inner = domain.group("inner", nested_dn)
    allowed = domain.group("allowed", direct_dn, inner)
    admins = domain.group("admins", nested_dn)
    domain.env.setenv("LDAP_ALLOWED_GROUPS", allowed)
    domain.env.setenv("LDAP_ADMIN_GROUPS", f"ADMINS-{domain.tag}")
    direct, refusal = _enter(domain, direct_login)
    assert refusal is None and not get_user(direct).is_admin
    assert _enter(domain, nested_login)[1] == ldap_signin.REFUSAL_GROUP
    domain.env.setenv("LDAP_NESTED_GROUPS", "true")
    nested, refusal = _enter(domain, nested_login)
    assert refusal is None and get_user(nested).is_admin
    assert _enter(domain, outside_login)[1] == ldap_signin.REFUSAL_GROUP

    from ldap3 import MODIFY_DELETE
    domain.admin.modify(allowed, {"member": [(MODIFY_DELETE, [inner])]})
    assert _run(direct, nested)["disabled"] == 1
    assert _off(nested) and not _off(direct)
    domain.admin.modify(admins, {"member": [(MODIFY_DELETE, [nested_dn])]})
    domain.set(allowed, member=[direct_dn, nested_dn])
    stats = _run(direct, nested)
    assert stats["enabled"] == 1 and not _off(nested)
    assert not get_user(nested).is_admin


def test_nothing_changes_with_a_wrong_base_or_password(domain):
    _dn, _login, uid = _person(domain, "wanda")
    domain.env.setenv("LDAP_USER_BASE", f"CN=Computers,{BASE}")
    assert _run(uid) == {"skipped": "none_found"}
    domain.env.setenv("LDAP_USER_BASE", domain.unit)
    domain.env.setenv("LDAP_BIND_PASSWORD", "wrong")
    assert _run(uid) == {"skipped": "unavailable"}
    assert not _off(uid)
