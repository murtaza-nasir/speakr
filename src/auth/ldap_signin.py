"""Sign-in against an LDAP directory or Active Directory.

Off unless ``LDAP_ENABLED=true``. The ``ldap3`` package is imported only
inside the functions that talk to the directory, so an installation without
LDAP never loads it.

The flow of one sign-in (``sign_in``, called by
``src.api.auth.authenticate_password_credentials`` after the local password
check did not accept):

1. An empty password is refused before any network traffic. Many servers
   answer a bind with a DN and an empty password with success (an
   unauthenticated bind, RFC 4513 section 5.1.2).
2. The service account (``LDAP_BIND_DN``) binds and searches the user with
   ``LDAP_USER_FILTER``. The typed login is escaped for the filter. Exactly
   one entry must match.
3. The Speakr account of the entry is looked up (by ``ldap_id``, then by
   email), and the sign-in lock of Speakr (``src.services.login_lock``) is
   applied before the user bind, so that guesses through Speakr are stopped
   before they reach the lockout counter of the directory.
4. A second connection binds as the DN of the entry with the typed password.
5. Group rules, then the account is updated, linked or created. An entry
   whose Speakr account was deleted is refused here (REFUSAL_REVOKED), before
   anything is written or created.

The password is passed to the bind and nowhere else. It is never stored and
never logged, and the typed login is never logged either: a password typed
into the login field by mistake would otherwise reach the log.
"""

import hashlib
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlsplit

from src.utils.secret_env import secret_from_env

logger = logging.getLogger(__name__)

DEFAULT_USER_FILTER = "(|(uid={login})(mail={login}))"
DEFAULT_TIMEOUT = 10
LOGIN_PLACEHOLDER = "{login}"
# Longest login that is sent to the directory.
MAX_LOGIN_LENGTH = 256
# Matching rule of Active Directory for membership through nested groups
# (LDAP_MATCHING_RULE_IN_CHAIN).
MATCHING_RULE_IN_CHAIN = "1.2.840.113556.1.4.1941"

_ATTRIBUTE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9.;-]*$")

# Refusals that are reported to a person who gave the right password.
REFUSAL_GROUP = "ldap_group_not_allowed"
REFUSAL_ACCOUNT = "ldap_account_refused"
REFUSAL_PENDING = "pending_approval"
REFUSAL_REVOKED = "ldap_account_revoked"


class LdapUnavailable(Exception):
    """The directory could not be asked: settings, network, TLS or the
    service bind. The text never holds a password or the typed login."""


class LdapAmbiguous(Exception):
    """The user filter matched more than one entry."""


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() == "true"


def _timeout(value) -> int:
    """Whole seconds: ldap3 passes the receive timeout to the socket as integers."""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_TIMEOUT
    if not 1 <= seconds <= 120:
        return DEFAULT_TIMEOUT
    return seconds


def get_ldap_config() -> dict:
    """The LDAP settings from the environment."""
    return {
        "enabled": _flag("LDAP_ENABLED", False),
        "url": (os.environ.get("LDAP_URL") or "").strip(),
        "start_tls": _flag("LDAP_START_TLS", False),
        "tls_verify": _flag("LDAP_TLS_VERIFY", True),
        "ca_cert_file": (os.environ.get("LDAP_CA_CERT_PATH") or "").strip() or None,
        "allow_plaintext": _flag("LDAP_ALLOW_PLAINTEXT", False),
        "bind_dn": (os.environ.get("LDAP_BIND_DN") or "").strip(),
        "bind_password": secret_from_env("LDAP_BIND_PASSWORD", None),
        "user_base": (os.environ.get("LDAP_USER_BASE") or "").strip(),
        "user_filter": (os.environ.get("LDAP_USER_FILTER") or "").strip() or DEFAULT_USER_FILTER,
        "id_attribute": (os.environ.get("LDAP_ID_ATTRIBUTE") or "").strip() or "entryUUID",
        "email_attribute": (os.environ.get("LDAP_EMAIL_ATTRIBUTE") or "").strip() or "mail",
        "name_attribute": (os.environ.get("LDAP_NAME_ATTRIBUTE") or "").strip() or "cn",
        "username_attribute": (os.environ.get("LDAP_USERNAME_ATTRIBUTE") or "").strip() or "uid",
        "group_attribute": (os.environ.get("LDAP_GROUP_ATTRIBUTE") or "").strip() or "memberOf",
        "group_base": (os.environ.get("LDAP_GROUP_BASE") or "").strip(),
        "allowed_groups": group_names(os.environ.get("LDAP_ALLOWED_GROUPS")),
        "admin_groups": group_names(os.environ.get("LDAP_ADMIN_GROUPS")),
        "nested_groups": _flag("LDAP_NESTED_GROUPS", False),
        "auto_register": _flag("LDAP_AUTO_REGISTER", True),
        "link_by_email": _flag("LDAP_LINK_BY_EMAIL", True),
        "timeout": _timeout(os.environ.get("LDAP_TIMEOUT") or DEFAULT_TIMEOUT),
    }


def group_names(value) -> tuple:
    """A group setting as a tuple of names. Semicolons and line breaks
    separate the entries, since a group DN has commas."""
    parts = re.split(r"[;\n]", str(value or ""))
    return tuple(part.strip() for part in parts if part.strip())


def _endpoint(cfg: dict):
    """(host, port, use_ssl) of LDAP_URL, or None when it cannot be read."""
    try:
        parts = urlsplit(cfg["url"])
        scheme = (parts.scheme or "").lower()
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if scheme not in ("ldap", "ldaps") or not host:
        return None
    if parts.path not in ("", "/") or parts.query or parts.username or parts.password:
        return None
    return host, port or (636 if scheme == "ldaps" else 389), scheme == "ldaps"


def transport(cfg: dict) -> Optional[str]:
    """'ldaps', 'starttls' or 'plaintext'; None when LDAP_URL cannot be read."""
    endpoint = _endpoint(cfg)
    if endpoint is None:
        return None
    if endpoint[2]:
        return "ldaps"
    return "starttls" if cfg["start_tls"] else "plaintext"


def config_problems(cfg: dict) -> list:
    """What stops LDAP sign-in with these settings. Empty when usable."""
    problems = []
    for key, name in (("url", "LDAP_URL"), ("bind_dn", "LDAP_BIND_DN"),
                      ("bind_password", "LDAP_BIND_PASSWORD"), ("user_base", "LDAP_USER_BASE")):
        if not cfg[key]:
            problems.append(f"{name} is not set")
    if cfg["url"]:
        kind = transport(cfg)
        if kind is None:
            problems.append("LDAP_URL must have the form ldaps://host[:port] or ldap://host[:port]")
        elif kind == "plaintext" and not cfg["allow_plaintext"]:
            problems.append("LDAP_URL is ldap:// without LDAP_START_TLS=true, so passwords would be sent "
                            "unencrypted; use ldaps://, set LDAP_START_TLS=true, or set "
                            "LDAP_ALLOW_PLAINTEXT=true to accept this")
    if LOGIN_PLACEHOLDER not in cfg["user_filter"]:
        problems.append("LDAP_USER_FILTER has no {login} placeholder")
    for key, name in (("id_attribute", "LDAP_ID_ATTRIBUTE"), ("email_attribute", "LDAP_EMAIL_ATTRIBUTE"),
                      ("name_attribute", "LDAP_NAME_ATTRIBUTE"),
                      ("username_attribute", "LDAP_USERNAME_ATTRIBUTE"),
                      ("group_attribute", "LDAP_GROUP_ATTRIBUTE")):
        if not _ATTRIBUTE_NAME.match(cfg[key]):
            problems.append(f"{name} is not an attribute name")
    if cfg["ca_cert_file"] and not os.path.isfile(cfg["ca_cert_file"]):
        problems.append("the file of LDAP_CA_CERT_PATH does not exist")
    return problems


def config_warnings(cfg: dict) -> list:
    """Settings that work and weaken the protection of passwords."""
    warnings = []
    kind = transport(cfg)
    if kind == "plaintext" and cfg["allow_plaintext"]:
        warnings.append("LDAP_ALLOW_PLAINTEXT=true: passwords are sent to the directory unencrypted")
    if kind in ("ldaps", "starttls") and not cfg["tls_verify"]:
        warnings.append("LDAP_TLS_VERIFY=false: the certificate of the directory server is not checked, "
                        "so another server on the network path can receive the passwords")
    return warnings


def is_ldap_flag_on() -> bool:
    """LDAP_ENABLED=true, whether or not the other settings are usable."""
    return _flag("LDAP_ENABLED", False)


def is_ldap_enabled() -> bool:
    """LDAP_ENABLED=true and settings that can be used."""
    if not is_ldap_flag_on():
        return False
    return not config_problems(get_ldap_config())


def is_ldap_managed(user) -> bool:
    """True for an account whose password is that of the directory: the
    account is linked to an entry and LDAP_ENABLED is true. Such an account
    is never given a local password, and one it still has is not accepted."""
    return bool(user is not None and getattr(user, "ldap_id", None) and is_ldap_flag_on())


def log_startup(log) -> None:
    """One line at startup on the state of LDAP sign-in. The bind password
    is never part of it."""
    if not is_ldap_flag_on():
        return
    cfg = get_ldap_config()
    problems = config_problems(cfg)
    if problems:
        log.error("LDAP sign-in is off although LDAP_ENABLED=true: %s", "; ".join(problems))
        return
    host, port, _ssl = _endpoint(cfg)
    from src.auth.ldap_sync import sync_minutes
    minutes = sync_minutes()
    log.info("LDAP sign-in is on: server %s:%s (%s), user base %s, id attribute %s, "
             "auto-registration %s, linking by email %s, nested groups %s, "
             "%d allowed and %d administrator groups, directory check %s",
             host, port, transport(cfg), cfg["user_base"], cfg["id_attribute"],
             "on" if cfg["auto_register"] else "off", "on" if cfg["link_by_email"] else "off",
             "on" if cfg["nested_groups"] else "off",
             len(cfg["allowed_groups"]), len(cfg["admin_groups"]),
             f"every {minutes} minutes" if minutes else "off")
    for warning in config_warnings(cfg):
        log.warning("LDAP: %s", warning)
    from src.auth.sso import get_sso_config, is_sso_enabled
    if is_sso_enabled() and get_sso_config().get("disable_password_login"):
        log.warning("LDAP: SSO_DISABLE_PASSWORD_LOGIN=true also turns LDAP sign-in off, "
                    "since an LDAP sign-in is a password sign-in")


# --- The directory ------------------------------------------------------------

@dataclass
class DirectoryEntry:
    dn: str
    ldap_id: Optional[str] = None
    email: Optional[str] = None
    name: Optional[str] = None
    username: Optional[str] = None
    groups: frozenset = field(default_factory=frozenset)
    # Active Directory only: the account is disabled, or past its expiry date
    disabled: bool = False
    expired: bool = False


def _server(cfg: dict):
    """The ldap3 Server of the settings, with its TLS rules."""
    import ssl

    from ldap3 import NONE, Server, Tls

    host, port, use_ssl = _endpoint(cfg)
    tls = None
    if use_ssl or cfg["start_tls"]:
        if cfg["tls_verify"]:
            # ldap3 builds the context with ssl.create_default_context and
            # compares the certificate with the host name of LDAP_URL.
            tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=cfg["ca_cert_file"])
        else:
            tls = Tls(validate=ssl.CERT_NONE)
    return Server(host, port=port, use_ssl=use_ssl, tls=tls, get_info=NONE,
                  connect_timeout=cfg["timeout"])


def _connection(cfg: dict, server, user: str, password: str):
    """A connection that is not yet open or bound. Referrals are not followed."""
    from ldap3 import SIMPLE, Connection

    return Connection(server, user=user, password=password, authentication=SIMPLE,
                      auto_bind=False, raise_exceptions=False, read_only=True,
                      auto_referrals=False, receive_timeout=cfg["timeout"])


def _open(cfg: dict, connection) -> None:
    """Open the socket and, for StartTLS, secure it before anything is sent."""
    connection.open()
    if cfg["start_tls"] and not _endpoint(cfg)[2]:
        if not connection.start_tls():
            raise LdapUnavailable("StartTLS was refused by the server")


def _close(connection) -> None:
    try:
        connection.unbind()
    except Exception:
        pass


def _result_text(connection) -> str:
    """Result code and server message of the last operation, shortened.
    Neither holds the password."""
    result = connection.result if isinstance(connection.result, dict) else {}
    message = " ".join(str(result.get("message") or "").split())[:200]
    text = str(result.get("description") or "unknown result")
    return f"{text} ({message})" if message else text


def _values(raw_attributes: dict, name: str) -> list:
    """The raw values of an attribute; attribute names have no case."""
    wanted = name.lower()
    for key, values in (raw_attributes or {}).items():
        if str(key).lower() == wanted:
            return [v for v in (values or []) if v not in (None, b"", "")]
    return []


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    return str(value).strip()


def _first_text(raw_attributes: dict, name: str) -> Optional[str]:
    values = _values(raw_attributes, name)
    return (_text(values[0]) or None) if values else None


# The flags of an account in Active Directory, and the one for "disabled".
# A server without the attribute leaves it out of its answer. The flags for a
# locked account and an expired password are not read: both are temporary.
ACCOUNT_FLAGS_ATTRIBUTE = "userAccountControl"
ACCOUNT_DISABLED_FLAG = 0x2


def _is_disabled(raw_attributes: dict) -> bool:
    try:
        return bool(int(_first_text(raw_attributes, ACCOUNT_FLAGS_ATTRIBUTE) or 0) & ACCOUNT_DISABLED_FLAG)
    except ValueError:
        return False


# The expiry date of an account in Active Directory: 100-nanosecond steps since
# 1601 in UTC. 0 and the largest 64-bit number mean that it never expires.
ACCOUNT_EXPIRES_ATTRIBUTE = "accountExpires"
ACCOUNT_NEVER_EXPIRES = 0x7FFFFFFFFFFFFFFF
_FILETIME_START = datetime(1601, 1, 1)


def _is_expired(raw_attributes: dict) -> bool:
    try:
        value = int(_first_text(raw_attributes, ACCOUNT_EXPIRES_ATTRIBUTE) or 0)
    except ValueError:
        return False
    if value <= 0 or value >= ACCOUNT_NEVER_EXPIRES:
        return False
    return value <= (datetime.utcnow() - _FILETIME_START) // timedelta(microseconds=1) * 10


def directory_id(attribute: str, values: list) -> Optional[str]:
    """The stable ID of an entry as text.

    ``objectGUID`` of Active Directory is 16 bytes and is written as its
    GUID string. Another value is taken as UTF-8 text when it is printable,
    else as hexadecimal digits."""
    if not values:
        return None
    value = values[0]
    if isinstance(value, str):
        value = value.encode("utf-8")
    if attribute.lower() == "objectguid" and len(value) == 16:
        return str(uuid.UUID(bytes_le=bytes(value)))
    try:
        text = bytes(value).decode("utf-8").strip()
    except UnicodeDecodeError:
        text = ""
    if not text or not text.isprintable():
        text = bytes(value).hex()
    return text if len(text) <= 255 else None


def _entry(cfg: dict, item: dict) -> DirectoryEntry:
    raw = item.get("raw_attributes") or {}
    email = _first_text(raw, cfg["email_attribute"])
    if email:
        email = email.lower()
        if "@" not in email or len(email) > 120 or "\x00" in email:
            logger.warning("LDAP entry %s: the value of %s is not usable as an email address and was ignored",
                           item.get("dn"), cfg["email_attribute"])
            email = None
    # PostgreSQL stores no NUL character.
    name = (_first_text(raw, cfg["name_attribute"]) or "").replace("\x00", "").strip()
    return DirectoryEntry(
        dn=item["dn"],
        ldap_id=directory_id(cfg["id_attribute"], _values(raw, cfg["id_attribute"])),
        email=email,
        name=name[:100] if name else None,
        username=_first_text(raw, cfg["username_attribute"]),
        groups=frozenset(_text(v) for v in _values(raw, cfg["group_attribute"]) if _text(v)),
        disabled=_is_disabled(raw),
        expired=_is_expired(raw),
    )


def _entries(connection) -> list:
    """The entries of the last search, without the referrals a server adds."""
    return [item for item in (connection.response or []) if item.get("type") == "searchResEntry"]


def user_filter(cfg: dict, login: str) -> str:
    """LDAP_USER_FILTER with the login in place, escaped (RFC 4515)."""
    from ldap3.utils.conv import escape_filter_chars

    return cfg["user_filter"].replace(LOGIN_PLACEHOLDER, escape_filter_chars(login))


class Directory:
    """One service connection, for the search of a user and of nested groups."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.server = None
        self.connection = None

    def __enter__(self):
        from ldap3.core.exceptions import LDAPException

        problems = config_problems(self.cfg)
        if problems:
            raise LdapUnavailable("; ".join(problems))
        try:
            self.server = _server(self.cfg)
            self.connection = _connection(self.cfg, self.server, self.cfg["bind_dn"],
                                          self.cfg["bind_password"])
            _open(self.cfg, self.connection)
            bound = self.connection.bind()
        except LdapUnavailable:
            self.__exit__(None, None, None)
            raise
        except (LDAPException, OSError) as e:
            self.__exit__(None, None, None)
            raise LdapUnavailable(f"connection or service bind failed: {type(e).__name__}: {e}") from None
        except Exception as e:
            # Anything else ends the sign-in as well; nobody is let in on an error.
            self.__exit__(None, None, None)
            raise LdapUnavailable(f"connection or service bind failed: {type(e).__name__}") from None
        if not bound:
            text = _result_text(self.connection)
            self.__exit__(None, None, None)
            raise LdapUnavailable(f"the service bind as LDAP_BIND_DN was refused: {text}")
        return self

    def __exit__(self, *_exc):
        if self.connection is not None:
            _close(self.connection)
            self.connection = None
        return False

    def _attributes(self) -> list:
        attributes = []
        for key in ("id_attribute", "email_attribute", "name_attribute", "username_attribute",
                    "group_attribute"):
            if self.cfg[key].lower() not in (a.lower() for a in attributes):
                attributes.append(self.cfg[key])
        for name in (ACCOUNT_FLAGS_ATTRIBUTE, ACCOUNT_EXPIRES_ATTRIBUTE):
            if name.lower() not in (a.lower() for a in attributes):
                attributes.append(name)
        return attributes

    def find_id(self, ldap_id: str) -> Optional[DirectoryEntry]:
        """The entry with this stable ID under LDAP_USER_BASE, for the
        directory check (src/auth/ldap_sync.py); None when it is gone.

        objectGUID is searched by its bytes. An answer that is not a result
        or noSuchObject raises LdapUnavailable, so that a failing search is
        never read as an entry that is gone."""
        from ldap3 import SUBTREE
        from ldap3.utils.conv import escape_filter_chars

        cfg = self.cfg
        attribute = cfg["id_attribute"]
        if attribute.lower() == "objectguid":
            try:
                value = "".join(f"\\{b:02x}" for b in uuid.UUID(ldap_id).bytes_le)
            except ValueError:
                return None
        else:
            value = escape_filter_chars(ldap_id)
        try:
            self.connection.search(cfg["user_base"], f"({attribute}={value})", search_scope=SUBTREE,
                                   attributes=self._attributes(), size_limit=2,
                                   time_limit=int(cfg["timeout"]))
        except Exception as e:
            raise LdapUnavailable(f"the entry search failed: {type(e).__name__}") from None
        code = (self.connection.result or {}).get("result")
        # 4 is sizeLimitExceeded, 32 noSuchObject.
        if code not in (0, 4, 32):
            raise LdapUnavailable(f"the entry search under LDAP_USER_BASE failed: {_result_text(self.connection)}")
        found = [entry for entry in (_entry(cfg, item) for item in _entries(self.connection))
                 if entry.ldap_id == ldap_id]
        return found[0] if len(found) == 1 else None

    def find_user(self, login: str) -> Optional[DirectoryEntry]:
        """The entry of a login; None when no entry matches."""
        from ldap3 import SUBTREE

        cfg = self.cfg
        attributes = self._attributes()
        try:
            self.connection.search(cfg["user_base"], user_filter(cfg, login), search_scope=SUBTREE,
                                   attributes=attributes, size_limit=2, time_limit=int(cfg["timeout"]))
        except Exception as e:
            # The text of the exception can quote the filter, so only its type is kept.
            raise LdapUnavailable(f"the user search failed: {type(e).__name__}") from None
        found = _entries(self.connection)
        code = (self.connection.result or {}).get("result")
        # 4 is sizeLimitExceeded, the answer to size_limit=2 when more entries match.
        if code not in (0, 4):
            raise LdapUnavailable(f"the user search under LDAP_USER_BASE failed: {_result_text(self.connection)}")
        if len(found) > 1 or code == 4:
            raise LdapAmbiguous()
        if not found:
            return None
        return _entry(cfg, found[0])

    def nested_groups(self, entry: DirectoryEntry) -> frozenset:
        """The DNs of every group the entry is in, directly or through other
        groups, from one search with the matching rule of Active Directory."""
        from ldap3 import NO_ATTRIBUTES, SUBTREE
        from ldap3.utils.conv import escape_filter_chars

        cfg = self.cfg
        base = cfg["group_base"] or cfg["user_base"]
        search_filter = f"(member:{MATCHING_RULE_IN_CHAIN}:={escape_filter_chars(entry.dn)})"
        try:
            self.connection.search(base, search_filter, search_scope=SUBTREE, attributes=NO_ATTRIBUTES,
                                   time_limit=int(cfg["timeout"]))
        except Exception as e:
            raise LdapUnavailable(f"the nested group search failed: {type(e).__name__}") from None
        if (self.connection.result or {}).get("result") != 0:
            raise LdapUnavailable(f"the nested group search failed: {_result_text(self.connection)}")
        return frozenset(item["dn"] for item in _entries(self.connection) if item.get("dn"))


def check_password(cfg: dict, entry: DirectoryEntry, password: str) -> bool:
    """Bind as the entry with the password, on a connection of its own.

    True only for a successful bind with a password that is not empty."""
    if not password or not entry.dn:
        return False
    connection = None
    try:
        connection = _connection(cfg, _server(cfg), entry.dn, password)
        _open(cfg, connection)
        accepted = connection.bind()
    except LdapUnavailable:
        raise
    except Exception as e:
        # The text of the exception is left out: only its type is logged.
        raise LdapUnavailable(f"the user bind could not be sent: {type(e).__name__}") from None
    else:
        if not accepted:
            # Active Directory names the cause in the message (data 52e wrong
            # password, 775 locked, 533 disabled, 532 password expired).
            logger.info("LDAP bind refused for %s: %s", entry.dn, _result_text(connection))
        return bool(accepted)
    finally:
        if connection is not None:
            _close(connection)


# --- Groups -------------------------------------------------------------------

def _dn_parts(value: str) -> tuple:
    """A DN as a tuple of (type, value) pairs that can be compared: lower
    case, escapes resolved, no optional spaces. Empty when the text is not a DN.

    The pairs are separated at each comma that is not escaped; ``\\,`` and
    ``\\2C`` are a comma inside a value."""
    parts, current, equals, i = [], bytearray(), None, 0
    text = str(value or "").strip()

    def close():
        if equals is None:
            return False
        kind = current[:equals].decode("utf-8", errors="replace").strip().lower()
        text_value = current[equals + 1:].decode("utf-8", errors="replace").strip().lower()
        parts.append((kind, text_value))
        return bool(kind)

    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text):
            pair = text[i + 1:i + 3]
            if len(pair) == 2 and all(c in "0123456789abcdefABCDEF" for c in pair):
                current += bytes.fromhex(pair)
                i += 3
            else:
                current += text[i + 1].encode("utf-8")
                i += 2
            continue
        if char == ",":
            if not close():
                return ()
            current, equals = bytearray(), None
        else:
            if char == "=" and equals is None:
                equals = len(current)
            current += char.encode("utf-8")
        i += 1
    if not close():
        return ()
    return tuple(parts)


def _dn_key(value: str):
    """What two spellings of one DN have in common."""
    return _dn_parts(value) or str(value or "").strip().lower()


def _first_rdn_value(value: str) -> Optional[str]:
    """The value of the first part of a DN: the CN of a group."""
    parts = _dn_parts(value)
    return parts[0][1] if parts else None


def in_groups(member_of, configured) -> bool:
    """Whether one of the group DNs in ``member_of`` is named in
    ``configured``. A configured entry is a full DN (it has an ``=``) or the
    CN of the group. Letter case is ignored."""
    dns = {_dn_key(dn) for dn in member_of}
    names = {name for name in (_first_rdn_value(dn) for dn in member_of) if name}
    for wanted in configured:
        if "=" in wanted:
            if _dn_key(wanted) in dns:
                return True
        elif wanted.strip().lower() in names:
            return True
    return False


def group_rules_active(cfg: dict) -> bool:
    return bool(cfg["allowed_groups"] or cfg["admin_groups"])


def is_allowed(cfg: dict, entry: DirectoryEntry) -> bool:
    """Whether LDAP_ALLOWED_GROUPS lets the entry in."""
    if not cfg["allowed_groups"]:
        return True
    return in_groups(entry.groups, cfg["allowed_groups"])


def sync_admin(cfg: dict, user, entry: DirectoryEntry) -> bool:
    """Set the admin right from LDAP_ADMIN_GROUPS and commit. Nothing
    changes when the setting is unset; the last administrator keeps the right."""
    if not cfg["admin_groups"]:
        return False
    from src.auth.sso_groups import set_admin_from_membership

    return set_admin_from_membership(user, in_groups(entry.groups, cfg["admin_groups"]),
                                     source="ldap_groups", label="LDAP", setting="LDAP_ADMIN_GROUPS")


# --- Lock for entries that have no account yet --------------------------------
# The sign-in lock of Speakr counts per account. A directory entry with no
# Speakr account has no row to count on, so its failures are counted in the
# database, keyed by the hash of _pending_key, with the same limits. Every
# worker sees the same rows, so the attempt budget is not multiplied by the
# number of workers. locked_until is wall-clock time, so that it can be
# compared across processes that share the database.

_PENDING_MAX_KEYS = 10000
# A row that is not locked and has seen no failure for this long can be
# evicted when the store is full.
_PENDING_STALE_AFTER = timedelta(hours=1)


def _pending_key(ldap_id: str, address: str) -> str:
    return hashlib.sha256(f"{ldap_id}|{address}".encode("utf-8")).hexdigest()


def _pending_is_locked(key: str) -> bool:
    from src.database import db
    from src.models import PendingLoginFailure

    now = datetime.utcnow()
    return db.session.query(PendingLoginFailure.id).filter(
        PendingLoginFailure.pending_key == key,
        PendingLoginFailure.locked_until.isnot(None),
        PendingLoginFailure.locked_until > now,
    ).first() is not None


def _pending_increment(key: str, now) -> int:
    from src.database import db
    from src.models import PendingLoginFailure

    return db.session.query(PendingLoginFailure).filter_by(pending_key=key).update(
        {PendingLoginFailure.failed_count: PendingLoginFailure.failed_count + 1,
         PendingLoginFailure.updated_at: now},
        synchronize_session=False)


def _pending_make_room(now) -> bool:
    """Make room for one new row. True when a new row fits under the cap.

    Only rows that are not locked and have been idle past
    _PENDING_STALE_AFTER are evicted, oldest first, and only as many as the
    new row needs. A locked row is never evicted, and the store is never
    cleared. When no such row exists the new failure is not stored rather
    than evicting a locked or recent row."""
    from src.database import db
    from src.models import PendingLoginFailure

    total = db.session.query(PendingLoginFailure).count()
    if total < _PENDING_MAX_KEYS:
        return True
    excess = total - _PENDING_MAX_KEYS + 1
    stale = db.session.query(PendingLoginFailure.id).filter(
        db.or_(PendingLoginFailure.locked_until.is_(None),
               PendingLoginFailure.locked_until <= now),
        PendingLoginFailure.updated_at < now - _PENDING_STALE_AFTER,
    ).order_by(PendingLoginFailure.updated_at.asc(), PendingLoginFailure.id.asc()).limit(excess).all()
    if stale:
        db.session.query(PendingLoginFailure).filter(
            PendingLoginFailure.id.in_([row[0] for row in stale])).delete(synchronize_session=False)
        db.session.commit()
    return total - len(stale) < _PENDING_MAX_KEYS


def _pending_record(key: str, max_attempts: int, minutes: int) -> None:
    from sqlalchemy.exc import IntegrityError

    from src.database import db
    from src.models import PendingLoginFailure

    now = datetime.utcnow()
    if not _pending_increment(key, now):
        if not _pending_make_room(now):
            return
        db.session.add(PendingLoginFailure(pending_key=key, failed_count=1,
                                           locked_until=None, updated_at=now))
        try:
            db.session.commit()
        except IntegrityError:
            # Another worker inserted the row first; count on that row, as
            # src.services.login_lock does for an account.
            db.session.rollback()
            _pending_increment(key, now)
    db.session.commit()

    db.session.query(PendingLoginFailure).filter(
        PendingLoginFailure.pending_key == key,
        PendingLoginFailure.failed_count >= max_attempts,
    ).update({PendingLoginFailure.locked_until: now + timedelta(minutes=minutes),
              PendingLoginFailure.failed_count: 0}, synchronize_session=False)
    db.session.commit()


def _pending_clear(key: str) -> None:
    from src.database import db
    from src.models import PendingLoginFailure

    db.session.query(PendingLoginFailure).filter_by(pending_key=key).delete(synchronize_session=False)
    db.session.commit()


# --- Accounts -----------------------------------------------------------------

def _account_for(entry: DirectoryEntry):
    """(user, how): the account of an entry before anything is written.

    how is 'linked' (the account has this ldap_id), 'email' (an account with
    the email of the entry, not linked to this entry) or 'none'."""
    from src.models import User

    user = User.query.filter_by(ldap_id=entry.ldap_id).first()
    if user is not None:
        return user, "linked"
    if entry.email:
        user = User.find_by_email(entry.email)
        if user is not None:
            return user, "email"
    return None, "none"


def _link_refusal(cfg: dict, user) -> Optional[str]:
    """Why an account found by email is not linked; None when it can be."""
    if not cfg["link_by_email"]:
        return "LDAP_LINK_BY_EMAIL is false"
    if user.ldap_id:
        return "the account is linked to another directory entry"
    if user.sso_subject:
        return ("the account is linked to SSO; an LDAP sign-in would be a second way in that "
                "bypasses the identity provider. Unlink SSO from the account first")
    return None


def _update_profile(user, entry: DirectoryEntry) -> None:
    """Name and email of the account from the entry. An email that another
    account has is not taken."""
    from src.models import User

    if entry.name:
        user.name = entry.name
    if entry.email and entry.email != User.normalize_email(user.email):
        other = User.find_by_email(entry.email)
        if other is not None and other.id != user.id:
            logger.warning("LDAP sign-in of user %s: the email of the directory entry belongs to "
                           "user %s; the stored email was kept", user.id, other.id)
        else:
            user.email = entry.email


def _link(user, entry: DirectoryEntry) -> None:
    """Link an existing account to the entry. All access from before the link
    ends (src/services/account_access.py), since its holder may not be the
    person of the directory entry."""
    from src.services import audit
    from src.services.account_access import end_access_before_link

    user.ldap_id = entry.ldap_id
    end_access_before_link(user)
    audit.record_in_tx('auth.ldap.linked', actor_kind="system", target_user_id=user.id)
    _update_profile(user, entry)
    logger.info("LDAP: user %s was linked to the directory entry %s; the local password and the "
                "API tokens of the account were removed", user.id, entry.dn)


def _create(entry: DirectoryEntry):
    from src.auth.sso import new_external_user
    from src.database import db

    digest = hashlib.sha256(entry.ldap_id.encode("utf-8")).hexdigest()[:32]
    user = new_external_user(
        preferred_username=entry.username or (entry.email.split("@")[0] if entry.email else None),
        email=entry.email or f"ldap-{digest}@placeholder.local",
        name=entry.name,
        ldap_id=entry.ldap_id,
    )
    db.session.add(user)
    return user


# --- One sign-in --------------------------------------------------------------

def sign_in(login: str, password: str, *, counted_user_id=None):
    """Check a login and password against the directory.

    Returns ``(user, None)`` when the directory accepted the password and the
    account may sign in, else ``(user_or_None, reason)``. ``counted_user_id``
    is the account for which the caller already counted this attempt as a
    failure of the local password, so that one attempt is counted once.

    The reasons REFUSAL_GROUP, REFUSAL_ACCOUNT and REFUSAL_REVOKED are given
    only after the directory accepted the password."""
    from flask import request

    from src.database import db
    from src.services import login_lock
    from src.services.account_approval import approval_pending

    cfg = get_ldap_config()
    login = (login or "").strip()
    if not password:
        return None, "bad_password"
    if not login or len(login) > MAX_LOGIN_LENGTH:
        return None, "unknown_account"

    try:
        with Directory(cfg) as directory:
            try:
                entry = directory.find_user(login)
            except LdapAmbiguous:
                logger.warning("LDAP sign-in refused: LDAP_USER_FILTER matched more than one entry "
                               "for the typed login; the filter must match one entry per login")
                return None, "ldap_ambiguous"
            if entry is None:
                return None, "unknown_account"
            if not entry.ldap_id:
                logger.error("LDAP sign-in refused for %s: the entry has no usable value of %s "
                             "(LDAP_ID_ATTRIBUTE)", entry.dn, cfg["id_attribute"])
                return None, "ldap_no_id"

            user, how = _account_for(entry)
            if user is None and not cfg["auto_register"]:
                # Nothing to sign in to, so the password is not sent at all.
                logger.info("LDAP sign-in refused for %s: no Speakr account and "
                            "LDAP_AUTO_REGISTER is false", entry.dn)
                return None, "ldap_registration_closed"

            # The lock of Speakr, before the bind.
            max_attempts, minutes = login_lock.lock_settings()
            address = login_lock.client_key(request.remote_addr)
            pending = _pending_key(entry.ldap_id, address)
            if max_attempts:
                if user is not None and login_lock.is_locked(user.id, address):
                    return user, "locked"
                if user is None and _pending_is_locked(pending):
                    return None, "locked"

            if not check_password(cfg, entry, password):
                if max_attempts:
                    if user is None:
                        _pending_record(pending, max_attempts, minutes)
                    elif user.id != counted_user_id:
                        login_lock.record_failure(user.id, address, max_attempts, minutes)
                return user, "bad_password"

            if max_attempts:
                _pending_clear(pending)
                if user is not None:
                    login_lock.clear_failures(user.id, address)
                    db.session.commit()

            if group_rules_active(cfg) and cfg["nested_groups"]:
                entry.groups = entry.groups | directory.nested_groups(entry)
    except LdapUnavailable as e:
        logger.error("LDAP sign-in could not be checked: %s", e)
        return None, "ldap_unavailable"

    # From here the directory has accepted the password.
    if not is_allowed(cfg, entry):
        logger.warning("LDAP sign-in refused for %s: none of its %d groups is in LDAP_ALLOWED_GROUPS",
                       entry.dn, len(entry.groups))
        return user, REFUSAL_GROUP
    from src.models import LDAPAccountRevocation
    if LDAPAccountRevocation.query.filter_by(ldap_id=entry.ldap_id).first() is not None:
        logger.warning("LDAP sign-in refused for %s: its Speakr account was deleted", entry.dn)
        return user, REFUSAL_REVOKED
    if user is not None and approval_pending(user):
        logger.warning("LDAP sign-in refused for %s: account %s is pending administrator approval",
                       entry.dn, user.id)
        return user, REFUSAL_PENDING
    if user is not None and how != "linked" and user.directory_disabled:
        # Turned off for another entry; this entry does not turn it on.
        logger.warning("LDAP sign-in refused for %s: user %s has the email of the entry and was "
                       "turned off by the directory check", entry.dn, user.id)
        return user, REFUSAL_ACCOUNT

    try:
        if how == "linked":
            if user.directory_disabled_at is not None:
                # Turned off by the directory check, and let in by the
                # directory again: on again (src/auth/ldap_sync.py).
                from src.auth.ldap_sync import enable_again
                enable_again(user)
            _update_profile(user, entry)
        elif how == "email":
            reason = _link_refusal(cfg, user)
            if reason:
                logger.warning("LDAP sign-in refused for %s: user %s has the email of the entry "
                               "and was not linked: %s", entry.dn, user.id, reason)
                return user, REFUSAL_ACCOUNT
            _link(user, entry)
        else:
            user = _create(entry)
        db.session.commit()
        if approval_pending(user):
            return user, REFUSAL_PENDING
        sync_admin(cfg, user, entry)
    except Exception as e:
        # For example a second sign-in of the same new entry at the same
        # time. A failure of the admin mapping ends the sign-in too, so that
        # an account that should lose the right is not signed in with it.
        db.session.rollback()
        logger.error("LDAP sign-in of %s failed while the account was written: %s",
                     entry.dn, type(e).__name__)
        return None, REFUSAL_ACCOUNT
    return user, None
