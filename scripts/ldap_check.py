#!/usr/bin/env python3
"""Check the LDAP sign-in settings against the directory, step by step.

    docker exec -it <container> python scripts/ldap_check.py            settings, connection, service bind
    docker exec -it <container> python scripts/ldap_check.py <login>    also the search of one user

The settings are read from the environment, as Speakr reads them. The steps
are those of a sign-in (src/auth/ldap_signin.py): the settings, the
connection with its TLS state, the bind of the service account, the search
of the login with the number of entries, the attributes of the entry, its
groups, and what LDAP_ALLOWED_GROUPS and LDAP_ADMIN_GROUPS give. With a
login, the password of that user is asked for at a prompt without echo;
an empty answer leaves the user bind out.

Nothing is written, in the directory or in the Speakr database, and no
password is printed. The check runs also when LDAP_ENABLED is not true, so
the settings can be tried before LDAP sign-in is turned on.

Exit status 0 when every step that ran succeeded, else 1.
"""

import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _line(label, value):
    print(f"  {label:<26} {value}")


def _settings(cfg, ldap):
    print("1. Settings")
    _line("LDAP_ENABLED", "true" if cfg["enabled"] else "false (the check runs all the same)")
    _line("LDAP_URL", cfg["url"] or "(not set)")
    kind = ldap.transport(cfg)
    _line("Encryption", {"ldaps": "TLS (ldaps://)", "starttls": "StartTLS",
                         "plaintext": "none", None: "(LDAP_URL cannot be read)"}[kind])
    if kind in ("ldaps", "starttls"):
        _line("Certificate check", "on" if cfg["tls_verify"] else "off (LDAP_TLS_VERIFY=false)")
        _line("LDAP_CA_CERT_PATH", cfg["ca_cert_file"] or "(not set; the certificates of the system)")
    _line("LDAP_BIND_DN", cfg["bind_dn"] or "(not set)")
    _line("LDAP_BIND_PASSWORD", "set" if cfg["bind_password"] else "(not set)")
    _line("LDAP_USER_BASE", cfg["user_base"] or "(not set)")
    _line("LDAP_USER_FILTER", cfg["user_filter"])
    _line("Attributes", ", ".join(f"{name} {cfg[key]}" for name, key in (
        ("id", "id_attribute"), ("email", "email_attribute"), ("name", "name_attribute"),
        ("username", "username_attribute"), ("groups", "group_attribute"))))
    _line("LDAP_ALLOWED_GROUPS", "; ".join(cfg["allowed_groups"]) or "(not set; every entry may sign in)")
    _line("LDAP_ADMIN_GROUPS", "; ".join(cfg["admin_groups"]) or "(not set; the admin right is not changed)")
    _line("LDAP_NESTED_GROUPS", "true" if cfg["nested_groups"] else "false")
    if cfg["nested_groups"]:
        _line("LDAP_GROUP_BASE", cfg["group_base"] or f"(not set; {cfg['user_base']})")
    _line("LDAP_AUTO_REGISTER", "true" if cfg["auto_register"] else "false")
    _line("LDAP_LINK_BY_EMAIL", "true" if cfg["link_by_email"] else "false")
    _line("LDAP_TIMEOUT", f"{cfg['timeout']:g} seconds")
    for warning in ldap.config_warnings(cfg):
        print(f"  WARNING: {warning}")
    problems = ldap.config_problems(cfg)
    for problem in problems:
        print(f"  PROBLEM: {problem}")
    return not problems


def _tls_state(connection, cfg, ldap):
    kind = ldap.transport(cfg)
    if kind == "plaintext":
        return "none; passwords are sent unencrypted"
    protocol = ""
    try:
        protocol = connection.socket.version() or ""
    except Exception:
        pass
    checked = "certificate checked" if cfg["tls_verify"] else "certificate NOT checked"
    return f"{'TLS' if kind == 'ldaps' else 'StartTLS'} {protocol}, {checked}".replace("  ", " ")


def main(argv):
    from src.auth import ldap_signin as ldap

    if len(argv) > 2 or (len(argv) == 2 and argv[1] in ("-h", "--help")):
        print(__doc__)
        return 0 if len(argv) == 2 else 1
    login = argv[1].strip() if len(argv) == 2 else None

    cfg = ldap.get_ldap_config()
    if not _settings(cfg, ldap):
        print("The settings are not usable; nothing was sent to the directory.")
        return 1

    host, port, _use_ssl = ldap._endpoint(cfg)
    print("2. Connection and service bind")
    try:
        directory = ldap.Directory(cfg).__enter__()
    except ldap.LdapUnavailable as e:
        _line(f"{host}:{port}", f"FAILED: {e}")
        return 1
    try:
        _line(f"{host}:{port}", "connected")
        _line("Encryption", _tls_state(directory.connection, cfg, ldap))
        _line("Service bind", f"accepted as {cfg['bind_dn']}")
        if login is None:
            print("No login was given, so no user was searched.")
            return 0
        return _user(ldap, cfg, directory, login)
    finally:
        directory.__exit__(None, None, None)


def _user(ldap, cfg, directory, login):
    print("3. User search")
    _line("Filter", cfg["user_filter"])
    try:
        entry = directory.find_user(login)
    except ldap.LdapAmbiguous:
        _line("Entries", "more than one: FAILED. The filter must match one entry per login.")
        return 1
    except ldap.LdapUnavailable as e:
        _line("Search", f"FAILED: {e}")
        return 1
    if entry is None:
        _line("Entries", f"0: FAILED. No entry under {cfg['user_base']} matches this login.")
        return 1
    _line("Entries", "1")
    ok = True

    print("4. Attributes of the entry")
    _line("DN", entry.dn)
    _line(f"ID ({cfg['id_attribute']})", entry.ldap_id or "MISSING: FAILED. Sign-in needs this attribute.")
    _line(f"Email ({cfg['email_attribute']})", entry.email or "(none; a placeholder address is used)")
    _line(f"Name ({cfg['name_attribute']})", entry.name or "(none)")
    _line(f"Username ({cfg['username_attribute']})", entry.username or "(none; taken from the email)")
    ok = ok and bool(entry.ldap_id)

    print("5. Groups")
    _line(f"{cfg['group_attribute']}", f"{len(entry.groups)} groups")
    for dn in sorted(entry.groups):
        print(f"    {dn}")
    if cfg["nested_groups"] and ldap.group_rules_active(cfg):
        try:
            nested = directory.nested_groups(entry)
        except ldap.LdapUnavailable as e:
            _line("Nested groups", f"FAILED: {e}")
            return 1
        added = sorted(nested - entry.groups)
        _line("Nested groups", f"{len(added)} more through the search under "
                               f"{cfg['group_base'] or cfg['user_base']}")
        for dn in added:
            print(f"    {dn}")
        entry.groups = entry.groups | nested
    elif cfg["nested_groups"]:
        _line("Nested groups", "not searched: no group setting is in use")
    if cfg["allowed_groups"]:
        allowed = ldap.is_allowed(cfg, entry)
        _line("Allowed to sign in", "yes" if allowed else "NO: in none of LDAP_ALLOWED_GROUPS")
        ok = ok and allowed
    else:
        _line("Allowed to sign in", "yes (LDAP_ALLOWED_GROUPS is not set)")
    if cfg["admin_groups"]:
        _line("Administrator", "yes" if ldap.in_groups(entry.groups, cfg["admin_groups"]) else "no")
    else:
        _line("Administrator", "not changed (LDAP_ADMIN_GROUPS is not set)")

    print("6. User bind")
    if not sys.stdin.isatty():
        _line("Bind", "left out: no terminal to ask for the password")
        return 0 if ok else 1
    password = getpass.getpass(f"  Password of {entry.dn} (empty to leave the bind out): ")
    if not password:
        _line("Bind", "left out")
        return 0 if ok else 1
    try:
        accepted = ldap.check_password(cfg, entry, password)
    except ldap.LdapUnavailable as e:
        _line("Bind", f"FAILED: {e}")
        return 1
    finally:
        del password
    _line("Bind", "accepted" if accepted else "REFUSED by the directory (wrong password, or the account "
                                              "is locked, disabled or expired)")
    return 0 if ok and accepted else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
