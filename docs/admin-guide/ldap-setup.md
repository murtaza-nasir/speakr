# LDAP and Active Directory Setup

This guide explains how to let people sign in to Speakr with the login and password of an LDAP directory, such as Active Directory or OpenLDAP. The feature is optional and off by default. Local accounts and [SSO](sso-setup.md) keep working beside it.

## Before you choose LDAP

An OIDC identity provider that reads the directory (Keycloak, Authentik, Microsoft Entra ID, AD FS) is the stronger option, and [SSO](sso-setup.md) is the way to connect it. LDAP sign-in is meant for an installation where no such provider is available. The differences:

- **No multi-factor authentication.** A direct bind checks a login and a password only. Multi-factor authentication and conditional access that an identity provider enforces are bypassed.
- **Passwords pass through Speakr.** The password is typed into the Speakr sign-in form and is sent by the Speakr server to the directory. No password is stored and no password is written to a log, but it is held in the memory of the server for the length of the sign-in. With SSO, no password reaches Speakr.
- **Removed users keep their access until the next check.** A person who is removed from the directory or taken out of the allowed groups can no longer sign in. An open browser session and the API tokens of the account are refused after the next [directory check](#directory-check), which runs once an hour by default. The same applies to an account that is disabled in Active Directory or past its expiry date there. Other directories have no common attributes for this, so a disabled account there is turned off only when its entry is removed or taken out of the allowed groups. To end the access of an account at once, delete the account or its tokens in **Admin > Users**. Deleting an LDAP-linked account also leaves a durable local block for its directory identity, so later LDAP sign-ins with that entry are refused also while `LDAP_AUTO_REGISTER=true`.

## How a sign-in works

1. The local password of the account is checked first, as without LDAP. An account with a local password, such as the first Site admin, therefore signs in also when the directory cannot be reached.
2. When the local check did not accept the credentials, the user is searched in the directory with the service account (`LDAP_BIND_DN`) and `LDAP_USER_FILTER`. Exactly one entry must match.
3. A bind is made as that entry with the typed password. An empty password is refused before anything is sent.
4. `LDAP_ALLOWED_GROUPS` and `LDAP_ADMIN_GROUPS` are applied.
5. The Speakr account of the entry is updated, linked or created (see [Accounts](#accounts)).

The same check is behind the sign-in form of the web app and the sign-in of the mobile app and the API (`POST /api/v1/auth/login`). With LDAP on, a login that is not an email address is accepted in the sign-in form.

## Settings

Set the variables in `.env` (see section 21 of the reference, `config/env.example`; `config/env.ldap.example` is a merge-only supplement) and restart Speakr. A line in the log at startup says whether LDAP sign-in is on, and names each setting that keeps it off or that is unsafe.

| Variable | Default | Meaning |
|---|---|---|
| `LDAP_ENABLED` | `false` | Turns LDAP sign-in on. |
| `LDAP_URL` | | `ldaps://host[:port]` (TLS, port 636) or `ldap://host[:port]` (port 389, with `LDAP_START_TLS=true`). One server. |
| `LDAP_START_TLS` | `false` | Upgrades an `ldap://` connection to TLS before anything is sent. |
| `LDAP_TLS_VERIFY` | `true` | Checks the certificate of the server and its host name. `false` is unsafe: any server on the network path can then receive the passwords. |
| `LDAP_CA_CERT_PATH` | | PEM file with the CA certificate of the server, for a private CA. Unset: the CA certificates of the system. |
| `LDAP_ALLOW_PLAINTEXT` | `false` | Accepts `ldap://` without StartTLS. Unsafe: passwords are sent unencrypted. Without it, such an `LDAP_URL` keeps LDAP sign-in off. |
| `LDAP_BIND_DN` | | DN of the service account that searches the user. Read access to the user entries is enough. |
| `LDAP_BIND_PASSWORD` | | Password of the service account. `LDAP_BIND_PASSWORD_FILE` names a file with the password instead (see [Secrets from files](system-settings.md)). |
| `LDAP_USER_BASE` | | DN under which users are searched, with its whole subtree. |
| `LDAP_USER_FILTER` | `(\|(uid={login})(mail={login}))` | Search filter. `{login}` is replaced by the typed login, escaped. The filter must match one entry per login. |
| `LDAP_ID_ATTRIBUTE` | `entryUUID` | Attribute with the stable ID of an entry. Active Directory: `objectGUID`. |
| `LDAP_EMAIL_ATTRIBUTE` | `mail` | Attribute with the email address. |
| `LDAP_NAME_ATTRIBUTE` | `cn` | Attribute with the display name. Active Directory: `displayName`. |
| `LDAP_USERNAME_ATTRIBUTE` | `uid` | Attribute for the username of a new account. Active Directory: `sAMAccountName`. |
| `LDAP_GROUP_ATTRIBUTE` | `memberOf` | Attribute of the user entry that lists the DNs of its groups. |
| `LDAP_ALLOWED_GROUPS` | | Groups that may sign in, separated by semicolons. Unset: every user the filter finds. |
| `LDAP_ADMIN_GROUPS` | | Groups whose members are administrators, separated by semicolons. Unset: the admin right is not changed. |
| `LDAP_NESTED_GROUPS` | `false` | Active Directory only: also counts membership through groups inside groups. |
| `LDAP_GROUP_BASE` | value of `LDAP_USER_BASE` | DN under which groups are searched for `LDAP_NESTED_GROUPS`. |
| `LDAP_AUTO_REGISTER` | `true` | Creates a Speakr account at the first sign-in of a user. |
| `LDAP_LINK_BY_EMAIL` | `true` | Links an existing Speakr account with the same email address at the first sign-in. |
| `LDAP_TIMEOUT` | `10` | Seconds to wait for a connection and for each answer (1 to 120). |
| `LDAP_SYNC_MINUTES` | `60` | Minutes between two [directory checks](#directory-check) of the accounts of the directory. With `0`, the accounts are not checked. |

LDAP sign-in is on when `LDAP_ENABLED=true` and `LDAP_URL`, `LDAP_BIND_DN`, `LDAP_BIND_PASSWORD` and `LDAP_USER_BASE` are set. An anonymous search is not supported.

## Active Directory example

```
LDAP_ENABLED=true
LDAP_URL=ldaps://dc1.corp.example.com
LDAP_CA_CERT_PATH=/config/corp-root-ca.pem
LDAP_BIND_DN=CN=Speakr Service,OU=Service Accounts,DC=corp,DC=example,DC=com
LDAP_BIND_PASSWORD=...
LDAP_USER_BASE=OU=Staff,DC=corp,DC=example,DC=com
LDAP_USER_FILTER=(&(objectClass=user)(|(sAMAccountName={login})(userPrincipalName={login})(mail={login})))
LDAP_ID_ATTRIBUTE=objectGUID
LDAP_NAME_ATTRIBUTE=displayName
LDAP_USERNAME_ATTRIBUTE=sAMAccountName
LDAP_ALLOWED_GROUPS=CN=Speakr Users,OU=Groups,DC=corp,DC=example,DC=com
LDAP_ADMIN_GROUPS=CN=Speakr Admins,OU=Groups,DC=corp,DC=example,DC=com
LDAP_NESTED_GROUPS=true
LDAP_GROUP_BASE=DC=corp,DC=example,DC=com
```

Notes for Active Directory:

- The host name in `LDAP_URL` must be a name in the certificate of the domain controller. An IP address fails the check unless the certificate lists it.
- Domain controllers refuse a simple bind over `ldap://` without TLS when LDAP signing is required, which is the default of current Windows Server versions. Use `ldaps://` or `LDAP_START_TLS=true`.
- The `objectGUID` is stored as its GUID text, for example `3f2504e0-4f89-11d3-9a0c-0305e82c3301`. A renamed or moved user keeps it.
- The primary group of a user (usually Domain Users) is not part of `memberOf` and cannot be used in the group settings.
- To leave out disabled accounts already in the search, add `(!(userAccountControl:1.2.840.113556.1.4.803:=2))` inside the `(&...)` of the filter. A disabled, locked or expired account is refused by the bind in any case.
- Referrals to other domains are not followed. Users of several domains need a global catalog address (`ldaps://dc1.corp.example.com:3269`) and a user base that covers them.

## OpenLDAP example

```
LDAP_ENABLED=true
LDAP_URL=ldap://ldap.example.org
LDAP_START_TLS=true
LDAP_CA_CERT_PATH=/config/ldap-ca.pem
LDAP_BIND_DN=cn=speakr,ou=services,dc=example,dc=org
LDAP_BIND_PASSWORD=...
LDAP_USER_BASE=ou=people,dc=example,dc=org
LDAP_USER_FILTER=(&(objectClass=inetOrgPerson)(|(uid={login})(mail={login})))
LDAP_ALLOWED_GROUPS=cn=speakr-users,ou=groups,dc=example,dc=org
LDAP_ADMIN_GROUPS=cn=speakr-admins,ou=groups,dc=example,dc=org
```

Notes for OpenLDAP and similar servers (389 Directory Server, FreeIPA, lldap):

- Group settings need the `memberOf` attribute on the user entries. On OpenLDAP that is the `memberof` overlay. Groups that list their members only by `memberUid` (`posixGroup`) are not read.
- The service account needs read access to the attributes named in the settings, including the operational attributes `entryUUID` and `memberOf`.
- `LDAP_NESTED_GROUPS` uses a matching rule of Active Directory. Other servers return an empty result for the search, so the setting is without effect there.

The files named in `LDAP_CA_CERT_PATH` and `LDAP_BIND_PASSWORD_FILE` must be readable inside the container, for example in a mounted folder.

## Accounts

The Speakr account of a directory entry is found in this order:

1. **By the stable ID.** The account that was linked to this entry at an earlier sign-in. The login, the DN, the name and the email address of the user can change without effect on the link.
2. **By email address**, when `LDAP_LINK_BY_EMAIL=true`. An existing account with the email address of the entry is linked to the entry. At the link the local password of the account is removed, every browser session of the account ends, its API tokens, push subscriptions and connected calendar are deleted, and its webhooks are turned off. The recordings, settings and shares of the account stay.
3. **A new account**, when `LDAP_AUTO_REGISTER=true`. The account has no local password. Its username comes from `LDAP_USERNAME_ATTRIBUTE` and is made unique; the default quota and the defaults for new users apply. With `REGISTRATION_REQUIRES_APPROVAL=true`, the account is created and this sign-in is refused until an administrator approves the account.

Name and email address of the account are updated from the directory at each LDAP sign-in. An email address that another Speakr account already has is not taken over: the stored address is kept and a warning is logged.

Deleting an account that is linked to the directory leaves a row for its stable directory ID in `ldap_account_revocation`. Later LDAP sign-ins of that entry are refused with a message that the account was deleted, also when `LDAP_AUTO_REGISTER=true` and whether or not another Speakr account has the email address of the entry; no account is created, linked or updated. The block stays until its row is removed from `ldap_account_revocation`.

A sign-in is refused, with the cause in the log, in these cases:

- The directory entry belongs to an account that was deleted in **Admin > Users**. The local block is checked after the directory accepted the password and the group rules passed; see [Accounts](#accounts).
- `LDAP_LINK_BY_EMAIL=false` and an account with the email address of the entry exists. No second account with that address can be created.
- The account with that email address is linked to SSO. An LDAP sign-in would be a second way in that bypasses the identity provider. Unlink SSO on the Account page of that account first if LDAP is the intended sign-in.
- The account with that email address is linked to another directory entry.
- `LDAP_AUTO_REGISTER=false` and no account exists. The password is then not sent to the directory at all.
- The account was turned off by the [directory check](#directory-check) and is found by email address. An account that the check turned off is turned on again only through its own directory entry.
- The account is pending administrator approval while `REGISTRATION_REQUIRES_APPROVAL=true`. The account is not linked or changed, and the admin right from `LDAP_ADMIN_GROUPS` is not updated. After an administrator approves the account in **Admin > Users**, the next LDAP sign-in is accepted. See [Approving New Accounts](user-management.md#approving-new-accounts).

With `LDAP_LINK_BY_EMAIL` the email attribute of the directory is trusted. Use it only when users cannot change their own `mail` attribute; in a directory where they can, a user could enter the address of another person and receive that account. Active Directory does not let users change `mail` by default.

### Accounts of the directory have no local password

An account that is linked to a directory entry signs in with the password of the directory only:

- **Change password** on the Account page is replaced by a note that the password is managed by the directory.
- No password reset email is sent for the account, and a reset link from before the link does not set a password.
- An administrator cannot set a password for the account in **Admin > Users**.

These rules apply while `LDAP_ENABLED=true`. After LDAP is turned off, such an account is an account without a password, and the password reset email sets one.

### The sign-in lock

The [sign-in lock](system-settings.md) of Speakr applies to LDAP sign-ins and is checked before the password is sent to the directory. With the default of five failed attempts from one address, guesses through Speakr are stopped before they reach the lockout threshold of most directories. Keep `login_max_failed_attempts` below the lockout threshold of the directory. Failures of a directory user who has no Speakr account yet are counted in the memory of each Speakr worker process.

## Groups

`LDAP_ALLOWED_GROUPS` and `LDAP_ADMIN_GROUPS` are lists separated by semicolons, because a DN has commas. Each entry is either the full DN of a group or its CN:

```
LDAP_ALLOWED_GROUPS=CN=Speakr Users,OU=Groups,DC=corp,DC=example,DC=com;Recording Team
```

- Letter case is ignored, as in the directory itself. A CN matches a group of that name in any container, so use the full DN when the same group name exists in more than one place.
- With `LDAP_ALLOWED_GROUPS` set, a user in none of the groups is refused, also when the Speakr account already exists. A user whose entry has an empty group list is refused as well.
- With `LDAP_ADMIN_GROUPS` set, the admin right is given or taken away at each LDAP sign-in and at each directory check. The right is never taken from the last administrator, nor from the account of `ADMIN_USERNAME` (the administrator that Speakr creates at the first start). Each change is recorded in the audit log as `admin.user.role_changed` with `source` set to `ldap_groups`. A sign-in with a local password changes nothing.
- `LDAP_NESTED_GROUPS=true` (Active Directory) adds the groups that contain the groups of the user, found with one search under `LDAP_GROUP_BASE`.

## Directory check

Every `LDAP_SYNC_MINUTES` (default 60), the entry of each account that is linked to the directory is looked up with the service account. The check is done by one Speakr process, also when several workers run. For each account:

- Name, email address and groups are read as at a sign-in, and the admin right follows `LDAP_ADMIN_GROUPS`.
- An account is turned off when its entry is gone, when the user is in none of `LDAP_ALLOWED_GROUPS`, or when the entry is disabled in Active Directory (`userAccountControl`) or past its expiry date there (`accountExpires`). The service account must be able to read both attributes. Accounts that are only locked, or whose password has expired, are not turned off. The browser sessions of a turned-off account are ended, its push subscriptions are deleted, and its sign-ins, sessions and API tokens are refused. Meeting bots and webhook events are not sent for the account. The recordings, settings, shares and API tokens of the account are kept. The account is marked **Off (directory)** in **Admin > Users**.
- An account that the check turned off is turned on again when its entry may sign in again, at the next check or at the next LDAP sign-in. Its API tokens are then accepted again. Push notifications have to be turned on again in each browser.

Nothing is changed for these accounts and cases:

- accounts that are not linked to the directory (local accounts, SSO accounts without a directory entry);
- the last administrator who can use Speakr, and the account of `ADMIN_USERNAME`;
- a directory that cannot be reached or that refuses the service account. The next check is done after the usual interval;
- an answer of the directory that would turn off every linked account, also when there is only one: for example after a change of `LDAP_USER_BASE`, a typing error in `LDAP_ALLOWED_GROUPS`, or when the service account cannot read the groups. An error is logged in this case. To remove the access of the last linked account, delete the account in **Admin > Users**; this also blocks its directory identity at later LDAP sign-ins;
- administrators under `LDAP_ADMIN_GROUPS`, when no entry has any group.

The mark of a turned-off account has effect only while LDAP is on. After LDAP is turned off, such an account can sign in again as described under [Moving an existing installation to LDAP](#moving-an-existing-installation-to-ldap). Its API tokens are refused until that sign-in. With `LDAP_SYNC_MINUTES=0`, the accounts are not checked, and the rules of a sign-in still apply at each LDAP sign-in.

## Moving an existing installation to LDAP

1. Keep one administrator account that is not in the directory, with a local password and an email address that no directory entry has. This account signs in when the directory cannot be reached.
2. Compare the email addresses of the Speakr accounts (**Admin > Users**) with the `mail` attribute of the directory. Accounts are linked by email address, so an account with another address is not found, and the user would get a second, empty account. Correct the address in **Admin > Users** before the first LDAP sign-in.
3. Set the variables, with `LDAP_ENABLED` still unset, and run the diagnostic command below for a few users.
4. Set `LDAP_ENABLED=true` and restart.
5. Each user signs in once with the login and password of the directory. The existing account is linked at that sign-in: its local password is removed, the user is signed out of other browsers, and the API tokens of the account are deleted. The mobile app and other API clients sign in again or get a new token. The recordings stay.

A user who keeps signing in with the local password is not linked and continues as a local account. To bring every account over, tell the users to sign in with the directory password once.

To leave LDAP again, remove `LDAP_ENABLED` and restart. The linked accounts keep their recordings and have no password; each user sets one with **Forgot password** (email must be [set up](email-setup.md)), or an administrator sets one in **Admin > Users**.

## LDAP together with SSO

Both can be on. An account can be reached by either when it was created by an LDAP sign-in and is linked to SSO afterwards; the reverse order is refused, as described under [Accounts](#accounts).

`SSO_DISABLE_PASSWORD_LOGIN=true` turns LDAP sign-in off as well. That setting means that every person except an administrator with a local password signs in through the identity provider, and an LDAP sign-in is a password sign-in that would bypass the provider. This is stated in the log at startup.

## Diagnostic command

`scripts/ldap_check.py` runs the steps of a sign-in against the directory and reports each one. The same variables as in Speakr are read, also while `LDAP_ENABLED` is not `true`. Nothing is written, and no password is printed.

```
docker exec -it speakr python scripts/ldap_check.py            # settings, connection, service bind
docker exec -it speakr python scripts/ldap_check.py jdoe       # also the search of one user
```

With a login, the output shows the number of entries the filter found, the DN, the ID, email address, name and username that were read, the groups, whether `LDAP_ALLOWED_GROUPS` lets the user in and whether `LDAP_ADMIN_GROUPS` makes the user an administrator. The password of the user is then asked for at a prompt without echo; an empty answer leaves the user bind out. The exit status is 0 when every step succeeded.

## Audit log

An LDAP sign-in is recorded as `auth.login.succeeded` or `auth.login.failed` with `method` set to `ldap`. The link of an existing account is recorded as `auth.ldap.linked`, and each API token that was deleted at the link as `token.revoked`. An account that is turned off by the directory check is recorded as `auth.ldap.disabled` with the `reason`, an account that is turned on again as `auth.ldap.enabled`, and a change of the admin right as `admin.user.role_changed` with `source` set to `ldap_groups`. See [Audit Log](audit-log.md).

## Troubleshooting

The sign-in form shows the same message for a wrong password and for an unknown login. The cause of a refusal is in the Speakr log, without the login that was typed and without any password.

| Log line or symptom | Cause |
|---|---|
| `LDAP sign-in is off although LDAP_ENABLED=true` | A required variable is missing, `LDAP_URL` is `ldap://` without StartTLS, or a setting cannot be read. The line names it. |
| `connection or service bind failed` with `CERTIFICATE_VERIFY_FAILED` | The CA of the server is not known. Set `LDAP_CA_CERT_PATH`. |
| `connection or service bind failed` with a certificate that `doesn't match` | The host name in `LDAP_URL` is not in the certificate. Use the name the certificate was issued for. |
| `the service bind as LDAP_BIND_DN was refused` | Wrong `LDAP_BIND_DN` or `LDAP_BIND_PASSWORD`. The DN is the full DN of the service account, not its login name. |
| `the user search under LDAP_USER_BASE failed: noSuchObject` | `LDAP_USER_BASE` does not exist. |
| A user gets the general sign-in message, without a line in the log | The filter did not find an entry. Run `scripts/ldap_check.py <login>`; check the filter and that the service account can read the entries. |
| `LDAP_USER_FILTER matched more than one entry` | The filter is too wide, for example it matches by a name that two users share. |
| `the entry has no usable value of ... (LDAP_ID_ATTRIBUTE)` | The service account cannot read the ID attribute, or the attribute name is wrong for this server. |
| `LDAP bind refused for ...` | The directory refused the password. Active Directory adds a code: `data 52e` wrong password, `775` locked, `533` disabled, `532` password expired, `773` password must be changed. |
| `none of its N groups is in LDAP_ALLOWED_GROUPS` | The user is outside the allowed groups. With `0 groups`, `memberOf` is missing on the entry or the service account cannot read it. |
| `user N has the email of the entry and was not linked` | See the cases under [Accounts](#accounts). |
| A user has two accounts | The email address of the old account differs from the directory. Delete the new, empty account, correct the address of the old one, and let the user sign in again. |
